import logging
import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.views import redirect_to_login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import hadith, quran
from . import audiofx, jobs
from .forms import (EditForm, GoalForm, HadithForm, LibraryFilterForm, NarratorForm, ProcessForm, UploadForm)
from .models import (COUNTED_STATUSES, AudioVersion, Goal, Hadith, Narrator, ProcessingJob, Recording,
                     RecordingEvent, VideoProject)
from .services import Coverage, activity, goal_progress, log_event, stats

AUDIO_SALT = "tracker.audio.v1"


# --- login with simple lockout --------------------------------------------
log = logging.getLogger("tracker.security")

def _client_key(request, username):
    ip = request.META.get("REMOTE_ADDR", "")
    return f"login-fail:{ip}:{(username or '').lower()[:80]}"


class ThrottledLoginView(auth_views.LoginView):
    template_name = "tracker/login.html"
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        key = _client_key(request, request.POST.get("username"))
        if cache.get(key, 0) >= settings.LOGIN_MAX_FAILURES:
            form = self.get_form()
            log.warning("Login blocked after repeated failures from %s", request.META.get("REMOTE_ADDR", ""))
            form.add_error(None, "محاولات كثيرة. حاول مرة أخرى بعد قليل.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        key = _client_key(self.request, self.request.POST.get("username"))
        cache.set(key, cache.get(key, 0) + 1, settings.LOGIN_LOCKOUT_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(_client_key(self.request, self.request.POST.get("username")))
        return super().form_valid(form)


def admin_login(request):
    """The admin has no attempt limit of its own, so it signs in through the site's throttled login."""
    if request.user.is_authenticated:
        if request.user.is_staff:
            return redirect("admin:index")
        raise PermissionDenied
    return redirect_to_login(reverse("admin:index"), reverse("login"))


# --- helpers ----------------------------------------------------------------
def _rows(cov, surah_list):
    return [{"s": s, "p": cov.surah(s.number), "n": cov.counts.get(s.number, 0)} for s in surah_list]


def _signed_audio_url(rec, user, version=None):
    token = signing.dumps({"r": rec.pk, "u": user.pk, "v": version or "active"}, salt=AUDIO_SALT)
    return reverse("audio", args=[token])


# --- pages --------------------------------------------------------------------
@login_required
def dashboard(request):
    cov = Coverage(request.user)
    juz = [{"n": n, "p": cov.unit("juz", n)} for n in range(1, 31)]
    started = [r for r in _rows(cov, quran.surahs()) if 0 < r["p"].done < r["p"].total]
    goals = []
    for g in Goal.objects.filter(owner=request.user)[:3]:
        goals.append({"g": g, **goal_progress(g, request.user)})
    for stale in [*ProcessingJob.objects.filter(owner=request.user, status__in=ProcessingJob.ACTIVE),
                  *VideoProject.objects.filter(owner=request.user, status__in=VideoProject.ACTIVE)]:
        jobs.expire_if_stale(stale)
    return render(request, "tracker/dashboard.html", {
        "act": activity(request.user),
        "juz": juz, "started": started[:6], "st": stats(request.user, cov), "goals": goals,
        "events": RecordingEvent.objects.filter(owner=request.user)[:6],
        "counted_labels": "تمت المراجعة أو منشور",
    })


@login_required
def surah_list(request):
    cov = Coverage(request.user)
    status = request.GET.get("status", "all")
    rows = _rows(cov, quran.surahs())
    if status == "started":
        rows = [r for r in rows if 0 < r["p"].done < r["p"].total]
    elif status == "complete":
        rows = [r for r in rows if r["p"].complete]
    elif status == "none":
        rows = [r for r in rows if r["p"].done == 0]
    else:
        status = "all"
    return render(request, "tracker/surah_list.html", {"rows": rows, "status": status})


@login_required
def surah_detail(request, number):
    if not 1 <= number <= 114:
        raise Http404
    s = quran.get_surah(number)
    cov = Coverage(request.user)
    recs = list(Recording.objects.filter(owner=request.user, surah=number))
    for r in recs:
        r.audio_url = _signed_audio_url(r, request.user)
    bits = cov.surah_bits(number)
    cells = [{"n": i, "on": bool(b)} for i, b in enumerate(bits, 1)]
    return render(request, "tracker/surah_detail.html", {
        "s": s, "p": cov.surah(number), "cells": cells, "gaps": cov.gaps(number), "recs": recs,
    })


@login_required
def units(request, kind):
    if kind not in ("juz", "hizb"):
        raise Http404
    cov = Coverage(request.user)
    items = [{"n": n, "p": cov.unit(kind, n)} for n in range(1, quran.unit_count(kind) + 1)]
    return render(request, "tracker/units.html", {"kind": kind, "items": items,
                                                  "title": "الأجزاء" if kind == "juz" else "الأحزاب"})


@login_required
def unit_detail(request, kind, number):
    if kind not in ("juz", "hizb") or not 1 <= number <= quran.unit_count(kind):
        raise Http404
    cov = Coverage(request.user)
    parts = []
    for surah, a, b in quran.unit_slices(kind, number):
        bits = cov.surah_bits(surah)[a - 1 : b]
        parts.append({"s": quran.get_surah(surah), "a": a, "b": b,
                      "cells": [{"n": a + i, "on": bool(x)} for i, x in enumerate(bits)],
                      "p": (sum(bits), len(bits))})
    return render(request, "tracker/unit_detail.html", {
        "kind": kind, "number": number, "p": cov.unit(kind, number), "parts": parts,
        "label": "الجزء" if kind == "juz" else "الحزب", "list_url": f"units_{kind}",
    })


@login_required
@require_http_methods(["GET", "POST"])
def upload(request):
    initial = {}
    if request.GET.get("surah", "").isdigit() and 1 <= int(request.GET["surah"]) <= 114:
        initial["surah"] = int(request.GET["surah"])
        if request.GET.get("from", "").isdigit():
            initial["start_ayah"] = int(request.GET["from"])
        if request.GET.get("to", "").isdigit():
            initial["end_ayah"] = int(request.GET["to"])
    form = UploadForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        rec = form.save(owner=request.user)
        log_event(request.user, rec, "uploaded", rec.get_status_display())
        messages.success(request, "تم حفظ التسجيل.")
        return redirect("surah_detail", number=rec.surah)
    return render(request, "tracker/upload.html", {"form": form, "surah_counts": {s.number: s.count for s in quran.surahs()}})


@login_required
@require_http_methods(["GET", "POST"])
def recording_edit(request, pk):
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    old_status = rec.status
    form = EditForm(request.POST or None, instance=rec)
    if request.method == "POST" and form.is_valid():
        form.save()
        if rec.status != old_status:
            log_event(request.user, rec, "status", f"{dict(Recording._meta.get_field('status').choices)[old_status]} ← {rec.get_status_display()}")
        else:
            log_event(request.user, rec, "edited")
        messages.success(request, "تم تحديث التسجيل.")
        return redirect("surah_detail", number=rec.surah)
    return render(request, "tracker/edit.html", {"form": form, "rec": rec, "audio_url": _signed_audio_url(rec, request.user),
                                                "surah_counts": {s.number: s.count for s in quran.surahs()}})


@login_required
@require_http_methods(["GET", "POST"])
def recording_delete(request, pk):
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    if request.method == "POST":
        number = rec.surah
        log_event(request.user, rec, "deleted")
        rec.delete()
        messages.success(request, "تم حذف التسجيل.")
        return redirect("surah_detail", number=number)
    return render(request, "tracker/delete.html", {"rec": rec})


_RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


def _read_slice(path, start, length):
    with open(path, "rb") as fh:
        fh.seek(start)
        while length > 0:
            chunk = fh.read(min(length, 256 * 1024))
            if not chunk:
                return
            length -= len(chunk)
            yield chunk


def _serve_file(request, fieldfile, content_type="audio/mpeg"):
    """Stream one stored file with Range support (needed for seeking on phones)."""
    if settings.PRIVATE_AUDIO_BACKEND == "r2":
        return HttpResponseRedirect(fieldfile.storage.url(fieldfile.name))

    path = fieldfile.path
    size = fieldfile.size
    headers = {"Accept-Ranges": "bytes", "Content-Type": content_type, "Content-Disposition": "inline"}
    m = _RANGE.match(request.headers.get("Range", ""))
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
        else:  # suffix range
            start = max(size - int(m.group(2)), 0)
            end = size - 1
        end = min(end, size - 1)
        if start > end or start >= size:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{size}"
            return resp
        length = end - start + 1
        resp = StreamingHttpResponse(_read_slice(path, start, length), status=206)  # videos are large
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
        resp["Content-Length"] = str(length)
    else:
        resp = FileResponse(open(path, "rb"))
        resp["Content-Length"] = str(size)
    for k, v in headers.items():
        resp[k] = v
    return resp


@login_required
@require_GET
def stream_audio(request, token):
    """Serve one recording: needs login, a fresh signed token issued to this user, and ownership."""
    try:
        data = signing.loads(token, salt=AUDIO_SALT, max_age=settings.AUDIO_URL_TTL_SECONDS)
    except signing.BadSignature:
        raise Http404
    if data.get("u") != request.user.pk:
        raise Http404
    rec = get_object_or_404(Recording, pk=data["r"], owner=request.user)
    version = str(data.get("v", "active"))
    if version == "original":
        f = rec.audio
    elif version.startswith("j") and version[1:].isdigit():
        f = get_object_or_404(ProcessingJob, pk=int(version[1:]), recording=rec, owner=request.user).output
    elif version.startswith("v") and version[1:].isdigit():
        f = get_object_or_404(AudioVersion, pk=int(version[1:]), recording=rec).audio
    else:
        f = rec.active_audio
    if not f:
        raise Http404
    resp = _serve_file(request, f)
    resp["Cache-Control"] = "private, no-store"
    return resp


# --- enhancement studio ---------------------------------------------------------
def _job_payload(job, user):
    data = {"id": job.pk, "kind": job.kind, "status": job.status, "progress": job.progress,
            "label": job.get_status_display(), "error": job.error}
    if job.kind == "preview" and job.status == "done" and job.output:
        data["audio_url"] = _signed_audio_url(job.recording, user, f"j{job.pk}")
        data["offset"] = job.excerpt_start or 0
    return data


def _enhance_context(request, rec, form):
    versions = list(rec.versions.all())
    for v in versions:
        v.url = _signed_audio_url(rec, request.user, f"v{v.pk}")
    job = rec.jobs.filter(owner=request.user).first()
    if job:
        jobs.expire_if_stale(job)
    preview = job if job and job.kind == "preview" and job.status == "done" and job.output else None
    compare = next((v for v in versions if v.pk == rec.active_version_id), versions[0] if versions else None)
    if preview:
        compare_url, compare_offset, compare_label = _job_payload(preview, request.user)["audio_url"], preview.excerpt_start or 0, "المعاينة"
    elif compare:
        compare_url, compare_offset, compare_label = compare.url, compare.offset, compare.preset_label
    else:
        compare_url, compare_offset, compare_label = "", 0, "لا توجد بعد"
    return {"form": form, "eq_fields": [form["bass"], form["mid"], form["treble"]], "rec": rec,
            "ffmpeg": audiofx.available(), "versions": versions, "job": job,
            "orig_url": _signed_audio_url(rec, request.user, "original"), "compare_url": compare_url,
            "compare_offset": compare_offset, "compare_label": compare_label}


def _studio_initial(rec, source):
    """Defaults, or the settings of an earlier version so they can be adjusted and reapplied."""
    initial = {k: v for k, v in audiofx.DEFAULTS.items() if v not in (None, 0.0) or k in audiofx.EQ_BANDS}
    if source.isdigit():
        v = rec.versions.filter(pk=int(source)).first()
        if v and v.settings:
            initial.update({k: val for k, val in v.settings.items()
                            if k in audiofx.DEFAULTS and val is not None and (val != 0.0 or k in audiofx.EQ_BANDS)})
    return initial


@login_required
@require_http_methods(["GET", "POST"])
def recording_enhance(request, pk):
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    wants_json = "application/json" in request.headers.get("Accept", "")
    if request.method == "GET":
        form = ProcessForm(initial=_studio_initial(rec, request.GET.get("from", "")))
        return render(request, "tracker/enhance.html", _enhance_context(request, rec, form))

    form = ProcessForm(request.POST)
    error, status = "", 400
    if not form.is_valid():
        error = " ".join(e for errors in form.errors.values() for e in errors)
    elif not audiofx.available():
        error = "ffmpeg غير مثبّت على الخادم."
    else:
        try:
            job = jobs.start(rec, request.user, form.cleaned_data["action"], form.options(),
                             excerpt_start=form.cleaned_data.get("preview_start") or 0)
        except jobs.Busy:
            error, status = "هناك معالجة جارية. انتظرها أو ألغها أولاً.", 409
        else:
            if wants_json:
                job.refresh_from_db()
                return JsonResponse({"job": _job_payload(job, request.user)}, status=202)
            return redirect("recording_enhance", pk=rec.pk)
    if wants_json:
        return JsonResponse({"error": error}, status=status)
    return render(request, "tracker/enhance.html", _enhance_context(request, rec, form))


@login_required
@require_GET
def recording_job(request, pk, job_id):
    job = get_object_or_404(ProcessingJob.objects.select_related("recording"), pk=job_id, recording_id=pk, owner=request.user)
    return JsonResponse({"job": _job_payload(jobs.expire_if_stale(job), request.user)})


@login_required
@require_POST
def recording_job_cancel(request, pk, job_id):
    job = get_object_or_404(ProcessingJob, pk=job_id, recording_id=pk, owner=request.user)
    jobs.cancel(job)
    if "application/json" in request.headers.get("Accept", ""):
        job.refresh_from_db()
        return JsonResponse({"job": _job_payload(job, request.user)})
    return redirect("recording_enhance", pk=pk)


@login_required
@require_GET
def recording_download(request, pk, version_id=None):
    """Export: the untouched original or one processed version, as an MP3 attachment."""
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    if version_id is None:
        f, suffix = rec.audio, "original"
    else:
        f, suffix = get_object_or_404(AudioVersion, pk=version_id, recording=rec).audio, f"v{version_id}"
    if not f:
        raise Http404
    ayahs = f"_{rec.start_ayah}-{rec.end_ayah}" if rec.has_range else ""
    filename = f"surah-{rec.surah:03d}{ayahs}_{suffix}.mp3"
    disposition = f'attachment; filename="{filename}"'
    if settings.PRIVATE_AUDIO_BACKEND == "r2":
        return HttpResponseRedirect(f.storage.url(f.name, parameters={"ResponseContentDisposition": disposition}))
    resp = FileResponse(f.open("rb"), content_type="audio/mpeg")
    resp["Content-Disposition"] = disposition
    return resp


@login_required
@require_POST
def recording_version(request, pk):
    """action=use_original, or use_version / delete_version together with a version id."""
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    action = request.POST.get("action")
    if action == "use_original":
        rec.active_version = None
        rec.save(update_fields=["active_version", "updated_at"])
        log_event(request.user, rec, "version_activated", "الأصلية")
    elif action in ("use_version", "delete_version"):
        vid = request.POST.get("version", "")
        v = get_object_or_404(AudioVersion, pk=int(vid) if vid.isdigit() else 0, recording=rec)
        if action == "use_version":
            rec.active_version = v
            rec.save(update_fields=["active_version", "updated_at"])
            log_event(request.user, rec, "version_activated", v.preset_label)
        else:
            label = v.preset_label
            v.delete()  # the file is removed by the post_delete handler; active_version falls back to null
            log_event(request.user, rec, "version_deleted", label)
    else:
        raise Http404
    messages.success(request, "تم الحفظ.")
    return redirect("recording_enhance", pk=rec.pk)


@login_required
@require_POST
def recording_status(request, pk):
    """Explicitly move a recording between draft, reviewed and published."""
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    new = request.POST.get("status")
    if new not in dict(Recording._meta.get_field("status").choices):
        raise Http404
    if new != rec.status:
        old = rec.get_status_display()
        rec.status = new
        rec.save(update_fields=["status", "updated_at"])
        log_event(request.user, rec, "status", f"{old} ← {rec.get_status_display()}")
        messages.success(request, "تم تغيير الحالة.")
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        target = "library"
    return redirect(target)


# --- public listening (no login; only recordings the owner chose to publish) ----------
def listen_home(request):
    public = Recording.objects.filter(status="published")
    counts = {}
    for surah, n in public.order_by().values_list("surah", "id"):
        counts[surah] = counts.get(surah, 0) + 1
    rows = [{"s": s, "n": counts[s.number]} for s in quran.surahs() if s.number in counts]
    return render(request, "tracker/listen_home.html", {"rows": rows, "total": sum(counts.values()),
                                                        "reciter": settings.RECITER_NAME})


def listen_surah(request, number):
    if not 1 <= number <= 114:
        raise Http404
    s = quran.get_surah(number)
    recs = list(Recording.objects.filter(status="published", surah=number).order_by(F("start_ayah").asc(nulls_last=True), "created_at"))
    if not recs:
        raise Http404
    bits = bytearray(s.count)
    for r in recs:
        if r.has_range:
            bits[r.start_ayah - 1 : r.end_ayah] = b"\x01" * r.ayah_total
    cells = [{"n": i, "on": bool(b)} for i, b in enumerate(bits, 1)]
    return render(request, "tracker/listen_surah.html", {"s": s, "recs": recs, "cells": cells,
                                                         "done": sum(bits), "reciter": settings.RECITER_NAME})


@require_GET
def listen_audio(request, pk):
    rec = get_object_or_404(Recording, pk=pk, status="published")
    f = rec.active_audio
    if not f:
        raise Http404
    resp = _serve_file(request, f)
    resp["Cache-Control"] = "public, max-age=300"
    return resp


# --- library, history, goals ---------------------------------------------------------
LIBRARY_PAGE_SIZE = 12


@login_required
def library(request):
    form = LibraryFilterForm(request.GET or None)
    qs = Recording.objects.filter(owner=request.user).annotate(n_versions=Count("versions"))
    total_all = qs.count()
    cd = form.cleaned_data if form.is_valid() else {}
    q = (cd.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(notes__icontains=q) | Q(surah__in=quran.search_surahs(q)))
    if cd.get("surah"):
        qs = qs.filter(surah=int(cd["surah"]))
    if cd.get("status"):
        qs = qs.filter(status=cd["status"])
    if cd.get("versions") == "with":
        qs = qs.filter(n_versions__gt=0)
    elif cd.get("versions") == "without":
        qs = qs.filter(n_versions=0)
    if cd.get("range") == "with":
        qs = qs.filter(start_ayah__isnull=False)
    elif cd.get("range") == "without":
        qs = qs.filter(start_ayah__isnull=True)
    if cd.get("date_from"):
        d = cd["date_from"]
        qs = qs.filter(Q(recorded_on__gte=d) | Q(recorded_on__isnull=True, created_at__date__gte=d))
    if cd.get("date_to"):
        d = cd["date_to"]
        qs = qs.filter(Q(recorded_on__lte=d) | Q(recorded_on__isnull=True, created_at__date__lte=d))
    order = {"old": ["created_at"], "surah": ["surah", F("start_ayah").asc(nulls_last=True)],
             "long": [F("duration_seconds").desc(nulls_last=True)]}.get(cd.get("sort"), ["-created_at"])
    page = Paginator(qs.order_by(*order, "-id"), LIBRARY_PAGE_SIZE).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "tracker/library.html", {
        "form": form, "page": page, "total_all": total_all, "filtered": bool(params),
        "qs_params": params.urlencode(), "counted": COUNTED_STATUSES,
    })


@login_required
def history(request):
    page = Paginator(RecordingEvent.objects.filter(owner=request.user), 25).get_page(request.GET.get("page"))
    return render(request, "tracker/history.html", {"page": page})


@login_required
def goals(request):
    items = [{"g": g, "surah": quran.get_surah(g.surah) if g.surah else None, **goal_progress(g, request.user)}
             for g in Goal.objects.filter(owner=request.user)]
    return render(request, "tracker/goals.html", {"items": items})


@login_required
@require_http_methods(["GET", "POST"])
def goal_edit(request, pk=None):
    goal = get_object_or_404(Goal, pk=pk, owner=request.user) if pk else None
    form = GoalForm(request.POST or None, instance=goal)
    if request.method == "POST" and form.is_valid():
        g = form.save(commit=False)
        g.owner = request.user
        g.save()
        messages.success(request, "تم حفظ الهدف.")
        return redirect("goals")
    return render(request, "tracker/studio_form.html", {
        "form": form, "title": "تعديل هدف" if goal else "هدف جديد", "back": "goals", "back_label": "الأهداف",
        "delete_url": reverse("goal_delete", args=[goal.pk]) if goal else None})


@login_required
@require_http_methods(["GET", "POST"])
def goal_delete(request, pk):
    goal = get_object_or_404(Goal, pk=pk, owner=request.user)
    if request.method == "POST":
        goal.delete()
        messages.success(request, "تم حذف الهدف.")
        return redirect("goals")
    return render(request, "tracker/studio_delete.html", {"obj": goal, "label": "الهدف", "back": "goals"})


# --- hadith (public pages show published entries only) ------------------------------
def _siblings(h):
    qs = hadith.published(h.kind)
    prev = qs.filter(number__lt=h.number).order_by("-number").first()
    nxt = qs.filter(number__gt=h.number).order_by("number").first()
    return prev, nxt


def hadith_today(request):
    h = hadith.of_the_day(timezone.localdate())
    if h is None:
        return render(request, "tracker/hadith_empty.html")
    prev, nxt = _siblings(h)
    return render(request, "tracker/hadith_detail.html", {"h": h, "prev": prev, "next": nxt, "is_today": True})


def hadith_list(request, kind):
    if kind not in hadith.KINDS:
        raise Http404
    return render(request, "tracker/hadith_list.html",
                  {"kind": kind, "kind_ar": hadith.KINDS[kind], "items": hadith.published(kind).order_by("number")})


def hadith_detail(request, kind, number):
    if kind not in hadith.KINDS:
        raise Http404
    h = get_object_or_404(hadith.published(kind), number=number)
    prev, nxt = _siblings(h)
    return render(request, "tracker/hadith_detail.html", {"h": h, "prev": prev, "next": nxt})


def _visible_narrator():
    """Public once the owner publishes the biography, or once a published hadith cites the narrator."""
    return Q(is_published=True) | Q(hadiths__is_published=True)


def narrator_list(request):
    rows = Narrator.objects.filter(_visible_narrator()).distinct()
    return render(request, "tracker/narrator_list.html", {"rows": rows})


def narrator_detail(request, pk):
    n = get_object_or_404(Narrator.objects.filter(_visible_narrator()).distinct(), pk=pk)
    return render(request, "tracker/narrator_detail.html",
                  {"n": n, "items": n.hadiths.filter(is_published=True).order_by("kind", "number")})


# --- hadith writing screens (staff only) -----------------------------------------------
def _staff(view):
    return login_required(user_passes_test(lambda u: u.is_staff, login_url="login")(view))


@_staff
def studio_hadith_list(request):
    qs = Hadith.objects.select_related("narrator").order_by("kind", "number")
    return render(request, "tracker/studio_hadith_list.html", {"items": qs, "narrators": Narrator.objects.all()})


def _studio_form(request, form_class, instance, title, back, delete_url=None):
    form = form_class(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "تم الحفظ.")
        return redirect(back)
    return render(request, "tracker/studio_form.html", {"form": form, "title": title, "back": back,
                                                        "delete_url": delete_url})


@_staff
@require_http_methods(["GET", "POST"])
def studio_hadith_edit(request, pk=None):
    h = get_object_or_404(Hadith, pk=pk) if pk else None
    return _studio_form(request, HadithForm, h, "تعديل حديث" if h else "حديث جديد", "studio_hadith_list",
                        reverse("studio_hadith_delete", args=[h.pk]) if h else None)


@_staff
@require_http_methods(["GET", "POST"])
def studio_narrator_edit(request, pk=None):
    n = get_object_or_404(Narrator, pk=pk) if pk else None
    return _studio_form(request, NarratorForm, n, "تعديل راوٍ" if n else "راوٍ جديد", "studio_hadith_list",
                        reverse("studio_narrator_delete", args=[n.pk]) if n else None)


def _studio_delete(request, model, pk, label, back):
    obj = get_object_or_404(model, pk=pk)
    if request.method == "POST":
        obj.delete()
        messages.success(request, "تم الحذف.")
        return redirect(back)
    return render(request, "tracker/studio_delete.html", {"obj": obj, "label": label, "back": back})


@_staff
@require_http_methods(["GET", "POST"])
def studio_hadith_delete(request, pk):
    return _studio_delete(request, Hadith, pk, "الحديث", "studio_hadith_list")


@_staff
@require_http_methods(["GET", "POST"])
def studio_narrator_delete(request, pk):
    return _studio_delete(request, Narrator, pk, "الراوي", "studio_hadith_list")
