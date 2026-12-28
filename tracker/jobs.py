"""Runs audio processing and video export in a background thread, recording progress on the database row.

No queue server is needed, which suits free hosting. The trade-off: a server restart kills a running
job, so a job whose heartbeat stops is reported as failed (`expire_if_stale`). One job per user at a time.
"""
import io
import logging
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.utils import timezone

from . import audiofx
from .models import AudioVersion, ProcessingJob, VideoProject
from .services import log_event
from .video import project as video_project
from .video import render, text

log = logging.getLogger(__name__)
STALE_AFTER = timedelta(minutes=3)


class Busy(Exception):
    pass


def expire_if_stale(job):
    """Works for ProcessingJob and VideoProject, which share the status/heartbeat fields."""
    if job.active and job.updated_at < timezone.now() - STALE_AFTER:
        job.status, job.error = "failed", "انقطعت المعالجة (ربما أعيد تشغيل الخادم). أعد المحاولة."
        job.save(update_fields=["status", "error", "updated_at"])
    return job


def ensure_free(user):
    for model in (ProcessingJob, VideoProject):
        for job in model.objects.filter(owner=user, status__in=model.ACTIVE):
            if expire_if_stale(job).active:
                raise Busy


_start_lock = threading.Lock()


@contextmanager
def _one_at_a_time(user):
    """Check-and-create as one step. The lock covers this process; the row lock covers others on PostgreSQL."""
    with _start_lock, transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        ensure_free(user)
        yield


def _launch(function, pk):
    if settings.AUDIO_JOBS_INLINE:
        function(pk)
    else:
        def work():
            try:
                function(pk)
            finally:
                connection.close()  # each thread has its own database connection

        transaction.on_commit(lambda: threading.Thread(target=work, daemon=True).start())


def start(recording, user, kind, options, excerpt_start=None):
    """Create an audio job and run it. Older finished audio jobs are removed."""
    with _one_at_a_time(user):
        ProcessingJob.objects.filter(owner=user).exclude(status__in=ProcessingJob.ACTIVE).delete()
        job = ProcessingJob.objects.create(owner=user, recording=recording, kind=kind, settings=options,
                                           excerpt_start=excerpt_start if kind == "preview" else None)
    _launch(run, job.pk)
    return job


def start_video(project):
    """Queue (or retry) the export of a saved project."""
    with _one_at_a_time(project.owner):
        project.status, project.progress, project.error, project.cancel_requested = "queued", 0, "", False
        project.save(update_fields=["status", "progress", "error", "cancel_requested", "updated_at"])
    _launch(run_video, project.pk)
    return project


def cancel(job):
    type(job).objects.filter(pk=job.pk, status__in=job.ACTIVE).update(cancel_requested=True, updated_at=timezone.now())


class _Monitor:
    """Progress and cancel callbacks for one running row."""

    def __init__(self, model, pk):
        self.rows = model.objects.filter(pk=pk)
        self.seen, self.checked, self.cancel = 0, 0.0, False

    def claim(self):
        """Move queued -> running, unless it was cancelled first."""
        if self.rows.filter(status="queued", cancel_requested=False).update(status="running", updated_at=timezone.now()):
            return True
        self.rows.filter(status="queued").update(status="cancelled", updated_at=timezone.now())
        return False

    def progress(self, value):
        if value >= self.seen + 2:
            self.seen = value
            self.rows.update(progress=value, updated_at=timezone.now())

    def should_cancel(self, force=False):
        now = time.monotonic()
        if force or now - self.checked >= 0.5:
            self.checked = now
            # A missing row means it was deleted while we were working.
            flag = self.rows.values_list("cancel_requested", flat=True).first()
            self.cancel = flag is None or flag
            if not self.cancel:
                self.rows.update(updated_at=timezone.now())
        return self.cancel

    def guard(self, work, label):
        try:
            work()
        except audiofx.Cancelled:
            self.rows.update(status="cancelled", updated_at=timezone.now())
        except (audiofx.AudioFxError, text.TextError) as exc:
            self.rows.update(status="failed", error=str(exc)[:200], updated_at=timezone.now())
        except Exception:  # thread boundary: record the failure instead of leaving the row "running" forever
            log.exception("%s failed", label)
            self.rows.update(status="failed", error="حدث خطأ غير متوقع أثناء المعالجة.", updated_at=timezone.now())


def run(pk):
    monitor = _Monitor(ProcessingJob, pk)
    if not monitor.claim():
        return
    job = ProcessingJob.objects.select_related("recording", "owner").get(pk=pk)

    def work():
        with job.recording.audio.open("rb") as src:
            data, info = audiofx.render(src, job.settings, excerpt_start=job.excerpt_start,
                                        on_progress=monitor.progress, should_cancel=monitor.should_cancel)
        if monitor.should_cancel(force=True):
            raise audiofx.Cancelled
        _finish(job, data, info)

    monitor.guard(work, f"audio job {pk}")


def _finish(job, data, info):
    if job.kind == "preview":
        job.output.save("p.mp3", ContentFile(data), save=False)
        job.excerpt_start = info["start"]
    else:
        opts = audiofx.normalise(job.settings)
        opts["peak_db"] = info["peak_db"]
        version = AudioVersion(
            recording=job.recording, preset="custom", settings=opts, size_bytes=len(data),
            trim_start=opts["trim_start"], trim_end=opts["trim_end"], fade_in=opts["fade_in"],
            fade_out=opts["fade_out"], duration_seconds=audiofx.duration_of(io.BytesIO(data)))
        version.audio.save("x.mp3", ContentFile(data), save=False)  # the owner listens first, then chooses
        version.save()
        job.version = version
        log_event(job.owner, job.recording, "version_created", " · ".join(version.summary)[:200])
    job.status, job.progress = "done", 100
    job.save(update_fields=["status", "progress", "output", "excerpt_start", "version", "updated_at"])


def run_video(pk):
    monitor = _Monitor(VideoProject, pk)
    if not monitor.claim():
        return
    project = VideoProject.objects.select_related("recording", "background").get(pk=pk)

    def work():
        with tempfile.TemporaryDirectory() as tmp:
            audio = video_project.copy_local(video_project.audio_file(project), Path(tmp, "audio.mp3"))
            style = video_project.style_of(project, Path(tmp))
            segments = video_project.segments_of(project, style)
            out = Path(tmp, "video.mp4")
            duration = audiofx.duration_of_path(audio)
            if abs(duration - project.duration_seconds) > 0.5:
                raise audiofx.AudioFxError("تغيّر الصوت بعد ضبط التوقيت. أعد التوقيت ثم صدّر.")
            render.export(style, project.recording.surah, project.start_ayah, project.end_ayah, segments,
                          project.timings, audio, out, duration,
                          on_progress=monitor.progress, should_cancel=monitor.should_cancel)
            if monitor.should_cancel(force=True):
                raise audiofx.Cancelled
            old = project.output.name
            with open(out, "rb") as fh:
                project.output.save("v.mp4", File(fh), save=False)
            project.status, project.progress, project.stale = "done", 100, False
            project.exported_at, project.published_at = timezone.now(), None
            project.save(update_fields=["output", "status", "progress", "stale", "exported_at", "published_at",
                                        "updated_at"])
            if old:  # replaced only after the new file is safely stored
                project.output.storage.delete(old)

    monitor.guard(work, f"video export {pk}")
