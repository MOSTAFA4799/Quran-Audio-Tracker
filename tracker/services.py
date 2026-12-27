"""Progress maths. The completion rule is defined once, in models.COUNTED_STATUSES.

Rule: an ayah counts as recorded only when a recording of the same surah has an explicit ayah range
that includes it AND the recording's status is "reviewed" or "published". Drafts and recordings
without a range never count. Nothing is ever marked complete by any other path.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Count, Sum
from django.utils import timezone

from . import quran
from .models import COUNTED_STATUSES, Goal, ProcessingJob, Recording, RecordingEvent, VideoProject


@dataclass
class Progress:
    done: int
    total: int

    @property
    def percent(self):
        return round(100 * self.done / self.total) if self.total else 0

    @property
    def complete(self):
        return self.total > 0 and self.done == self.total


def counted_recordings(user):
    return Recording.objects.filter(owner=user, status__in=COUNTED_STATUSES, start_ayah__isnull=False,
                                    end_ayah__isnull=False)


class Coverage:
    """Union of the user's counted ranges as a bitmap over the 6236 ayahs."""

    def __init__(self, user, rows=None):
        self.bits = bytearray(quran.TOTAL_AYAHS)
        self.counts = {}  # recordings per surah, any status (for display)
        for surah, n in Recording.objects.filter(owner=user).order_by().values_list("surah").annotate(n=Count("id")):
            self.counts[surah] = n
        rows = rows if rows is not None else counted_recordings(user).values_list("surah", "start_ayah", "end_ayah")
        for surah, start, end in rows:
            lo, hi = quran.global_range(surah, start, end)
            self.bits[lo:hi] = b"\x01" * (hi - lo)

    def surah_bits(self, surah_number):
        s = quran.get_surah(surah_number)
        return self.bits[s.first : s.first + s.count]

    def surah(self, surah_number):
        bits = self.surah_bits(surah_number)
        return Progress(sum(bits), len(bits))

    def overall(self):
        return Progress(sum(self.bits), quran.TOTAL_AYAHS)

    def unit(self, kind, number):
        done = total = 0
        for surah, a, b in quran.unit_slices(kind, number):
            bits = self.surah_bits(surah)[a - 1 : b]
            done += sum(bits)
            total += len(bits)
        return Progress(done, total)

    def gaps(self, surah_number):
        """Ayah ranges of a surah not yet counted, as [(from, to), ...] (1-based)."""
        out, start = [], None
        bits = self.surah_bits(surah_number)
        for i, bit in enumerate(bits, 1):
            if not bit and start is None:
                start = i
            if bit and start is not None:
                out.append((start, i - 1))
                start = None
        if start is not None:
            out.append((start, len(bits)))
        return out


def recording_day(rec):
    return rec.recorded_on or timezone_date(rec.created_at)


def timezone_date(dt):
    from django.utils import timezone

    return timezone.localtime(dt).date()


def goal_progress(goal, user):
    """Return (done, target, achieved, expired) for a goal using explicit rules.

    surah:      ayahs of the surah counted so far; achieved when all of them are counted.
    ayahs:      distinct ayahs counted from recordings dated inside [start_date, deadline].
    recordings: counted recordings dated inside [start_date, deadline].
    A recording is dated by recorded_on, or by its upload date when recorded_on is empty.
    """
    today = date.today()
    if goal.kind == "surah":
        p = Coverage(user).surah(goal.surah)
        done, target = p.done, p.total
    else:
        rows = [r for r in counted_recordings(user)
                if recording_day(r) >= goal.start_date and (goal.deadline is None or recording_day(r) <= goal.deadline)]
        target = goal.target
        if goal.kind == "recordings":
            done = len(rows)
        else:
            done = sum(Coverage(user, [(r.surah, r.start_ayah, r.end_ayah) for r in rows]).bits)
    achieved = target > 0 and done >= target
    expired = bool(goal.deadline and goal.deadline < today and not achieved)
    return {"done": min(done, target) if target else done, "target": target, "achieved": achieved, "expired": expired,
            "percent": min(100, round(100 * done / target)) if target else 0}


def stats(user, cov=None):
    cov = cov or Coverage(user)
    by_status = dict(Recording.objects.filter(owner=user).order_by().values_list("status").annotate(n=Count("id")))
    total_seconds = Recording.objects.filter(owner=user).aggregate(t=Sum("duration_seconds"))["t"] or 0
    return {
        "by_status": {k: by_status.get(k, 0) for k, _ in [("draft", ""), ("reviewed", ""), ("published", "")]},
        "total": sum(by_status.values()),
        "hours": round(total_seconds / 3600, 1),
        "minutes": round(total_seconds / 60),
        "has_duration": total_seconds > 0,
        "overall": cov.overall(),
        "surahs_complete": sum(1 for s in quran.surahs() if cov.surah(s.number).complete),
        "juz_complete": sum(1 for n in range(1, 31) if cov.unit("juz", n).complete),
        "uncounted": Recording.objects.filter(owner=user).exclude(status__in=COUNTED_STATUSES).count()
        + Recording.objects.filter(owner=user, status__in=COUNTED_STATUSES, start_ayah__isnull=True).count(),
    }


def week_start(today):
    """The week runs Saturday to Friday."""
    return today - timedelta(days=(today.weekday() - 5) % 7)


def activity(user):
    """Dashboard numbers beyond coverage: recent work, videos and background jobs."""
    today = timezone.localdate()
    recordings = Recording.objects.filter(owner=user)
    videos = VideoProject.objects.filter(owner=user)
    jobs = [{"what": f"صوت · {j.get_kind_display()}", "job": j}
            for j in ProcessingJob.objects.filter(owner=user).select_related("recording").order_by("-created_at")[:5]]
    jobs += [{"what": "تصدير فيديو", "job": v}
             for v in videos.exclude(status="draft").select_related("recording").order_by("-updated_at")[:5]]
    jobs.sort(key=lambda row: row["job"].updated_at, reverse=True)
    return {
        "week": recordings.filter(created_at__date__gte=week_start(today)).count(),
        "month": recordings.filter(created_at__date__gte=today.replace(day=1)).count(),
        "no_duration": recordings.filter(duration_seconds__isnull=True).count(),
        "videos_published": videos.filter(published_at__isnull=False).count(),
        "videos_exported": videos.exclude(output="").count(),
        "jobs": jobs[:6],
    }


def log_event(user, rec, kind, detail=""):
    label = f"{rec.surah_obj.name_ar} {rec.range_label}"[:160]
    RecordingEvent.objects.create(owner=user, recording=rec if rec.pk else None, label=label, kind=kind, detail=detail[:200])
