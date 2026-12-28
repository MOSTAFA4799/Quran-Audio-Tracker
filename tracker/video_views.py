"""Video creator pages. Every object is looked up by owner; nothing here publishes anywhere."""
import io

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import audiofx, jobs
from .forms import BackgroundForm, VideoForm
from .models import Background, Recording, VideoProject
from .video import project as video_project
from .video import render as video_render
from .video import text, timing, translation
from .views import _serve_file, _signed_audio_url

TIMING_FIELDS = ("audio_source", "start_ayah", "end_ayah", "basmala")
TRANSLATION_FIELDS = ("translation_key", "start_ayah", "end_ayah", "basmala")


def _project(request, pk):
    return get_object_or_404(VideoProject.objects.select_related("recording", "background"), pk=pk, owner=request.user)


def _retime(project):
    """Fresh estimate for the current audio and ayahs. Raises AudioFxError if the audio cannot be read."""
    if not audiofx.available():
        raise audiofx.AudioFxError("ffmpeg غير مثبّت على الخادم.")
    with video_project.audio_file(project).open("rb") as fh:
        duration = audiofx.duration_of(fh)
    if not duration:
        raise audiofx.AudioFxError("تعذّر قراءة مدة الصوت.")
    project.duration_seconds = duration
    segments = video_project.segments_of(project, video_project.style_for(project))
    project.timings = video_project.approximate_timings(project, segments)
    project.timing_mode = "approximate"


@login_required
@require_GET
def video_list(request):
    projects = list(VideoProject.objects.filter(owner=request.user).select_related("recording"))
    for p in projects:
        jobs.expire_if_stale(p)
    eligible = Recording.objects.filter(owner=request.user, start_ayah__isnull=False).order_by("-created_at")
    return render(request, "tracker/video_list.html", {"projects": projects, "eligible": eligible,
                                                       "ffmpeg": audiofx.available()})


@login_required
@require_POST
def video_new(request):
    rid = request.POST.get("recording", "")
    rec = get_object_or_404(Recording, pk=int(rid) if rid.isdigit() else 0, owner=request.user)
    if not rec.has_range:
        messages.error(request, "حدّد آيات هذا التسجيل أولاً (من صفحة تعديل التسجيل).")
        return redirect("recording_edit", pk=rec.pk)
    _, color, scrim = video_render.THEMES["dawn"]
    project = VideoProject(
        owner=request.user, recording=rec, start_ayah=rec.start_ayah, end_ayah=rec.end_ayah,
        basmala=rec.start_ayah == 1 and rec.surah not in (1, 9), color=color, scrim=scrim,
        audio_source=f"v{rec.active_version_id}" if rec.active_version_id else "original")
    try:
        _retime(project)
    except audiofx.AudioFxError as exc:
        messages.error(request, str(exc))
        return redirect("video_list")
    project.save()
    return redirect("video_edit", pk=project.pk)


@login_required
@require_http_methods(["GET", "POST"])
def video_edit(request, pk):
    project = _project(request, pk)
    jobs.expire_if_stale(project)
    before = {f: getattr(project, f) for f in TIMING_FIELDS + TRANSLATION_FIELDS}
    form = VideoForm(request.POST or None, instance=project)
    if request.method == "POST":
        if project.active:
            messages.error(request, "انتظر انتهاء التصدير أو ألغه قبل التعديل.")
            return redirect("video_edit", pk=pk)
        if form.is_valid():
            saved = form.save(commit=False)
            try:
                if not saved.translation_key:
                    saved.translation = {}
                elif (any(getattr(saved, f) != before[f] for f in TRANSLATION_FIELDS)
                      or saved.translation.get("surah") != saved.recording.surah):
                    saved.translation = translation.fetch(saved.translation_key, saved.recording.surah,
                                                          saved.start_ayah, saved.end_ayah, saved.basmala)
                if any(getattr(saved, f) != before[f] for f in TIMING_FIELDS):
                    _retime(saved)
                    messages.info(request, "تغيّر الصوت أو الآيات، فأُعيد التوقيت التقريبي.")
            except (audiofx.AudioFxError, translation.TranslationError) as exc:
                messages.error(request, str(exc))
                return redirect("video_edit", pk=pk)
            saved.stale = bool(saved.output)
            saved.save()
            messages.success(request, "تم الحفظ.")
            return redirect("video_edit", pk=pk)
        project.refresh_from_db()  # show the stored state beside the errors

    error, cues, rows = "", [], []
    try:
        style = video_project.style_for(project)
        segments = video_project.segments_of(project, style)
        if not timing.problem(project.timings, len(segments), project.duration_seconds):
            stamp = int(project.updated_at.timestamp())
            for begin, end, seg, card in timing.schedule(project.timings, project.duration_seconds,
                                                         [s.weights for s in segments]):
                key = -1 if seg is None else seg
                cues.append([round(begin, 2), round(end, 2),
                             reverse("video_frame", args=[pk, key + 1, card]) + f"?v={stamp}"])
        starts = project.timings if len(project.timings) == len(segments) else [""] * len(segments)
        rows = [{"label": f"الآية {s.ayah}" if s.ayah else "البسملة", "value": "" if v == "" else f"{v:.2f}"}
                for s, v in zip(segments, starts)]
    except text.TextError as exc:
        error = str(exc)
    token_url = None
    if project.audio_source == "original":
        token_url = _signed_audio_url(project.recording, request.user, "original")
    elif project.recording.versions.filter(pk=int(project.audio_source[1:])).exists():
        token_url = _signed_audio_url(project.recording, request.user, project.audio_source)
    else:
        error = "النسخة الصوتية المختارة حُذفت. اختر الصوت من جديد واحفظ."
    first_frame = cues[0][2] if cues else ""
    themes = [{"key": k, "color": v[1], "scrim": v[2]} for k, v in video_render.THEMES.items()]
    return render(request, "tracker/video_edit.html", {
        "p": project, "form": form, "rows": rows, "cues": cues, "first_frame": first_frame, "audio_url": token_url,
        "error": error, "themes": themes, "ffmpeg": audiofx.available()})


@login_required
@require_GET
def video_frame(request, pk, segment, card):
    """segment 0 is the title card, 1.. are the basmala/ayah segments."""
    project = _project(request, pk)
    try:
        style = video_project.style_for(project)
        if project.background_id:
            with project.background.image.open("rb") as fh:
                style = video_render.replace_background(style, io.BytesIO(fh.read()))
        segments = video_project.segments_of(project, style)
        index = None if segment == 0 else segment - 1
        if index is not None and (index >= len(segments) or card >= len(segments[index].cards)):
            raise Http404
        image = video_render.preview_frame(style, project.recording.surah, project.start_ayah, project.end_ayah,
                                           segments, index, card)
    except text.TextError as exc:
        return HttpResponse(str(exc), status=500, content_type="text/plain; charset=utf-8")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return HttpResponse(out.getvalue(), content_type="image/jpeg")


@login_required
@require_POST
def video_timing(request, pk):
    project = _project(request, pk)
    if project.active:
        messages.error(request, "انتظر انتهاء التصدير أو ألغه قبل تعديل التوقيت.")
        return redirect("video_edit", pk=pk)
    if request.POST.get("action") == "approximate":
        try:
            _retime(project)
        except audiofx.AudioFxError as exc:
            messages.error(request, str(exc))
            return redirect("video_edit", pk=pk)
    else:
        try:
            starts = [round(float(v), 2) for v in request.POST.getlist("t")]
        except ValueError:
            messages.error(request, "اكتب وقتاً بالثواني لكل آية.")
            return redirect("video_edit", pk=pk)
        wrong = timing.problem(starts, project.segment_count, project.duration_seconds)
        if wrong:
            messages.error(request, wrong)
            return redirect("video_edit", pk=pk)
        project.timings, project.timing_mode = starts, "manual"
    project.stale = bool(project.output)
    project.save()
    messages.success(request, "تم حفظ التوقيت.")
    return redirect("video_edit", pk=pk)


def _wants_json(request):
    return "application/json" in request.headers.get("Accept", "")


def _state(project):
    return {"status": project.status, "progress": project.progress, "label": project.get_status_display(),
            "error": project.error, "active": project.active}


@login_required
@require_POST
def video_export(request, pk):
    """Start or retry an export of the saved settings."""
    project = _project(request, pk)
    error, code = "", 400
    if not audiofx.available():
        error = "ffmpeg غير مثبّت على الخادم."
    elif wrong := timing.problem(project.timings, project.segment_count, project.duration_seconds):
        error = wrong
    else:
        try:
            jobs.start_video(project)
        except jobs.Busy:
            error, code = "هناك معالجة جارية. انتظرها أو ألغها أولاً.", 409
    project.refresh_from_db()
    if _wants_json(request):
        return JsonResponse({"error": error} if error else {"job": _state(project)}, status=code if error else 202)
    if error:
        messages.error(request, error)
    return redirect("video_edit", pk=pk)


@login_required
@require_GET
def video_status(request, pk):
    return JsonResponse({"job": _state(jobs.expire_if_stale(_project(request, pk)))})


@login_required
@require_POST
def video_cancel(request, pk):
    project = _project(request, pk)
    jobs.cancel(project)
    if _wants_json(request):
        project.refresh_from_db()
        return JsonResponse({"job": _state(project)})
    return redirect("video_edit", pk=pk)


@login_required
@require_GET
def video_file(request, pk):
    project = _project(request, pk)
    if not project.output:
        raise Http404
    rec = project.recording
    name = f"surah-{rec.surah:03d}_{project.start_ayah}-{project.end_ayah}_{project.orientation}.mp4"
    if request.GET.get("download"):
        disposition = f'attachment; filename="{name}"'
        if settings.PRIVATE_AUDIO_BACKEND == "r2":
            return HttpResponseRedirect(project.output.storage.url(
                project.output.name, parameters={"ResponseContentDisposition": disposition}))
        response = _serve_file(request, project.output, "video/mp4")
        response["Content-Disposition"] = disposition
        return response
    return _serve_file(request, project.output, "video/mp4")


@login_required
@require_POST
def video_published(request, pk):
    """Record (or clear) that the owner published this video somewhere. The app uploads nothing."""
    project = _project(request, pk)
    if not project.output:
        raise Http404
    project.published_at = None if project.published_at else timezone.now()
    project.save(update_fields=["published_at", "updated_at"])
    return redirect("video_edit", pk=pk)


@login_required
@require_http_methods(["GET", "POST"])
def video_delete(request, pk):
    project = _project(request, pk)
    if request.method == "POST":
        project.delete()
        messages.success(request, "حُذف الفيديو.")
        return redirect("video_list")
    return render(request, "tracker/confirm_delete.html", {
        "what": "مشروع الفيديو وملفه المصدَّر", "back": reverse("video_edit", args=[pk])})


@login_required
@require_http_methods(["GET", "POST"])
def backgrounds(request):
    form = BackgroundForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        item = Background(owner=request.user, name=form.cleaned_data["name"], credit=form.cleaned_data["credit"])
        item.image.save("b.jpg", ContentFile(form.cleaned_data["image"]), save=False)
        item.save()
        messages.success(request, "أُضيفت الصورة.")
        return redirect("backgrounds")
    return render(request, "tracker/backgrounds.html", {"form": form, "items": Background.objects.filter(owner=request.user)})


@login_required
@require_GET
def background_image(request, pk):
    item = get_object_or_404(Background, pk=pk, owner=request.user)
    # Streamed through the app even with R2: the content security policy allows images from this site only.
    return FileResponse(item.image.open("rb"), content_type="image/jpeg")


@login_required
@require_POST
def background_delete(request, pk):
    get_object_or_404(Background, pk=pk, owner=request.user).delete()
    messages.success(request, "حُذفت الصورة.")
    return redirect("backgrounds")
