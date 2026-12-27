import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import hadith, quran
from . import audiofx
from .forms import EditForm, ProcessForm, UploadForm
from .models import HadithExplanation, Recording
from .services import Coverage

AUDIO_SALT = "tracker.audio.v1"


# --- login with simple lockout --------------------------------------------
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
    recent = Recording.objects.filter(owner=request.user).order_by("-created_at")[:5]
    complete_surahs = sum(1 for s in quran.surahs() if cov.surah(s.number).complete)
    return render(request, "tracker/dashboard.html", {
        "overall": cov.overall(), "juz": juz, "started": started[:6], "recent": recent,
        "complete_surahs": complete_surahs, "total_recordings": sum(cov.counts.values()),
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
    initial = {"start_ayah": 1}
    if request.GET.get("surah", "").isdigit() and 1 <= int(request.GET["surah"]) <= 114:
        initial["surah"] = int(request.GET["surah"])
        if request.GET.get("from", "").isdigit():
            initial["start_ayah"] = int(request.GET["from"])
        if request.GET.get("to", "").isdigit():
            initial["end_ayah"] = int(request.GET["to"])
    form = UploadForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        rec = form.save(owner=request.user)
        messages.success(request, "تم حفظ التسجيل.")
        return redirect("surah_detail", number=rec.surah)
    return render(request, "tracker/upload.html", {"form": form, "surah_counts": {s.number: s.count for s in quran.surahs()}})


@login_required
@require_http_methods(["GET", "POST"])
def recording_edit(request, pk):
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    form = EditForm(request.POST or None, instance=rec)
    if request.method == "POST" and form.is_valid():
        form.save()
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
        rec.delete_files()
        rec.delete()
        messages.success(request, "تم حذف التسجيل.")
        return redirect("surah_detail", number=number)
    return render(request, "tracker/delete.html", {"rec": rec})


_RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


def _serve_file(request, fieldfile):
    """Stream one stored audio file with Range support (needed for seeking on phones)."""
    if settings.PRIVATE_AUDIO_BACKEND == "r2":
        return HttpResponseRedirect(fieldfile.storage.url(fieldfile.name))

    path = fieldfile.path
    size = fieldfile.size
    headers = {"Accept-Ranges": "bytes", "Content-Type": "audio/mpeg", "Content-Disposition": "inline"}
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
        with open(path, "rb") as fh:
            fh.seek(start)
            body = fh.read(end - start + 1)
        resp = HttpResponse(body, status=206)
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
        resp["Content-Length"] = str(len(body))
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
    version = data.get("v", "active")
    f = {"original": rec.audio, "processed": rec.processed_audio}.get(version, rec.active_audio)
    if not f:
        raise Http404
    resp = _serve_file(request, f)
    resp["Cache-Control"] = "private, no-store"
    return resp


# --- enhancement ----------------------------------------------------------------
@login_required
@require_http_methods(["GET", "POST"])
def recording_enhance(request, pk):
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    form = ProcessForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        preset = form.cleaned_data["preset"]
        try:
            with rec.audio.open("rb") as src:
                data = audiofx.process(
                    src, preset,
                    trim_start=form.cleaned_data.get("trim_start"), trim_end=form.cleaned_data.get("trim_end"),
                    fade_in=form.cleaned_data.get("fade_in"), fade_out=form.cleaned_data.get("fade_out"),
                )
        except audiofx.AudioFxError as exc:
            messages.error(request, str(exc))
        else:
            if rec.processed_audio:
                rec.processed_audio.delete(save=False)
            rec.processed_audio.save("x.mp3", ContentFile(data), save=False)
            rec.processing_preset = preset
            rec.play_processed = False  # the owner listens first, then chooses
            rec.save()
            messages.success(request, "تم إنشاء النسخة المحرَّرة. اسمعها وقارنها بالأصلية ثم اختر.")
            return redirect("recording_enhance", pk=rec.pk)
    ctx = {"form": form, "rec": rec, "ffmpeg": audiofx.available(),
           "orig_url": _signed_audio_url(rec, request.user, "original")}
    if rec.processed_audio:
        ctx["proc_url"] = _signed_audio_url(rec, request.user, "processed")
    return render(request, "tracker/enhance.html", ctx)


@login_required
@require_POST
def recording_version(request, pk):
    """Choose which version is played: action=use_processed, use_original or drop_processed."""
    rec = get_object_or_404(Recording, pk=pk, owner=request.user)
    action = request.POST.get("action")
    if action == "use_processed" and rec.processed_audio:
        rec.play_processed = True
    elif action == "use_original":
        rec.play_processed = False
    elif action == "drop_processed":
        if rec.processed_audio:
            rec.processed_audio.delete(save=False)
        rec.processed_audio = ""
        rec.processing_preset = ""
        rec.play_processed = False
    else:
        raise Http404
    rec.save()
    messages.success(request, "تم الحفظ.")
    return redirect("recording_enhance", pk=rec.pk)


# --- public listening (no login; only recordings the owner chose to publish) ----------
def listen_home(request):
    public = Recording.objects.filter(is_public=True)
    counts = {}
    for surah, n in public.values_list("surah", "id"):
        counts[surah] = counts.get(surah, 0) + 1
    rows = [{"s": s, "n": counts[s.number]} for s in quran.surahs() if s.number in counts]
    return render(request, "tracker/listen_home.html", {"rows": rows, "total": sum(counts.values()),
                                                        "reciter": settings.RECITER_NAME})


def listen_surah(request, number):
    if not 1 <= number <= 114:
        raise Http404
    s = quran.get_surah(number)
    recs = list(Recording.objects.filter(is_public=True, surah=number).order_by("start_ayah", "created_at"))
    if not recs:
        raise Http404
    bits = bytearray(s.count)
    for r in recs:
        bits[r.start_ayah - 1 : r.end_ayah] = b"\x01" * r.ayah_total
    cells = [{"n": i, "on": bool(b)} for i, b in enumerate(bits, 1)]
    return render(request, "tracker/listen_surah.html", {"s": s, "recs": recs, "cells": cells,
                                                         "done": sum(bits), "reciter": settings.RECITER_NAME})


@require_GET
def listen_audio(request, pk):
    rec = get_object_or_404(Recording, pk=pk, is_public=True)
    f = rec.active_audio
    if not f:
        raise Http404
    resp = _serve_file(request, f)
    resp["Cache-Control"] = "public, max-age=300"
    return resp


# --- hadith (public) ---------------------------------------------------------------
def _hadith_ctx(item):
    note = HadithExplanation.objects.filter(kind=item["kind"], number=item["n"]).first()
    prev_n = item["n"] - 1 if item["n"] > 1 else None
    next_n = item["n"] + 1 if item["n"] < item["total"] else None
    return {"h": item, "note": note, "prev_n": prev_n, "next_n": next_n}


def hadith_today(request):
    item = hadith.of_the_day(timezone.localdate())
    ctx = _hadith_ctx(item)
    ctx["is_today"] = True
    ctx["kinds"] = [(k, hadith.collection(k)["title"]) for k in hadith.KINDS]
    return render(request, "tracker/hadith_detail.html", ctx)


def hadith_list(request, kind):
    if kind not in hadith.KINDS:
        raise Http404
    c = hadith.collection(kind)
    return render(request, "tracker/hadith_list.html", {"kind": kind, "kind_ar": hadith.KINDS[kind], "c": c,
                                                        "numbers": [i["n"] for i in c["items"]]})


def hadith_detail(request, kind, number):
    try:
        item = hadith.get(kind, number)
    except KeyError:
        raise Http404
    return render(request, "tracker/hadith_detail.html", _hadith_ctx(item))
