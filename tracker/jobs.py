"""Runs audio processing in a background thread and records progress on a ProcessingJob row.

No queue server is needed, which suits free hosting. The trade-off: a server restart kills a running
job, so a job whose heartbeat stops is reported as failed (`expire_if_stale`).
"""
import io
import logging
import threading
import time
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.utils import timezone

from . import audiofx
from .models import AudioVersion, ProcessingJob
from .services import log_event

log = logging.getLogger(__name__)
STALE_AFTER = timedelta(minutes=3)


class Busy(Exception):
    pass


def start(recording, user, kind, options, excerpt_start=None):
    """Create a job and run it. One job at a time per user; older finished jobs are removed."""
    for job in ProcessingJob.objects.filter(owner=user, status__in=ProcessingJob.ACTIVE):
        if expire_if_stale(job).active:
            raise Busy
    ProcessingJob.objects.filter(owner=user).exclude(status__in=ProcessingJob.ACTIVE).delete()
    job = ProcessingJob.objects.create(owner=user, recording=recording, kind=kind, settings=options,
                                       excerpt_start=excerpt_start if kind == "preview" else None)
    if settings.AUDIO_JOBS_INLINE:
        run(job.pk)
    else:
        transaction.on_commit(lambda: threading.Thread(target=_in_thread, args=(job.pk,), daemon=True).start())
    return job


def cancel(job):
    ProcessingJob.objects.filter(pk=job.pk, status__in=ProcessingJob.ACTIVE).update(
        cancel_requested=True, updated_at=timezone.now())


def expire_if_stale(job):
    if job.active and job.updated_at < timezone.now() - STALE_AFTER:
        job.status, job.error = "failed", "انقطعت المعالجة (ربما أعيد تشغيل الخادم). أعد المحاولة."
        job.save(update_fields=["status", "error", "updated_at"])
    return job


def _in_thread(pk):
    try:
        run(pk)
    finally:
        connection.close()  # each thread has its own database connection


def run(pk):
    mine = ProcessingJob.objects.filter(pk=pk)
    if not mine.filter(status="queued", cancel_requested=False).update(status="running", updated_at=timezone.now()):
        mine.filter(status="queued").update(status="cancelled", updated_at=timezone.now())
        return
    job = ProcessingJob.objects.select_related("recording", "owner").get(pk=pk)
    seen = {"progress": 0, "checked": 0.0, "cancel": False}

    def on_progress(value):
        if value >= seen["progress"] + 2:
            seen["progress"] = value
            mine.update(progress=value, updated_at=timezone.now())

    def should_cancel():
        now = time.monotonic()
        if now - seen["checked"] >= 0.5:
            seen["checked"] = now
            # A missing row means the recording was deleted while we were working.
            flag = mine.values_list("cancel_requested", flat=True).first()
            seen["cancel"] = flag is None or flag
            if not seen["cancel"]:
                mine.update(updated_at=timezone.now())
        return seen["cancel"]

    try:
        with job.recording.audio.open("rb") as src:
            data, info = audiofx.render(src, job.settings, excerpt_start=job.excerpt_start,
                                        on_progress=on_progress, should_cancel=should_cancel)
        seen["checked"] = 0.0
        if should_cancel():
            raise audiofx.Cancelled
        _finish(job, data, info)
    except audiofx.Cancelled:
        mine.update(status="cancelled", updated_at=timezone.now())
    except audiofx.AudioFxError as exc:
        mine.update(status="failed", error=str(exc), updated_at=timezone.now())
    except Exception:  # thread boundary: record the failure instead of leaving the job "running" forever
        log.exception("audio job %s failed", pk)
        mine.update(status="failed", error="حدث خطأ غير متوقع أثناء المعالجة.", updated_at=timezone.now())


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
