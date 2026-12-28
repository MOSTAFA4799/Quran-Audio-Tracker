import array
import io
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.management import call_command
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import audiofx, jobs, quran
from .models import ProcessingJob, Recording, RecordingEvent
from .services import Coverage
from .views import AUDIO_SALT

User = get_user_model()
TMP = tempfile.mkdtemp()


def _sample_mp3():
    """A short real MP3, so uploads pass the ffprobe check; header-only bytes where ffmpeg is missing."""
    if not shutil.which("ffmpeg"):
        return b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 300
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=1",
                           "-c:a", "libmp3lame", "-f", "mp3", "-"], capture_output=True, check=True).stdout


MP3 = _sample_mp3()


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


class QuranDataTests(TestCase):
    def test_totals(self):
        self.assertEqual(sum(s.count for s in quran.surahs()), quran.TOTAL_AYAHS)
        self.assertEqual(quran.get_surah(2).count, 286)
        self.assertEqual(quran.unit_count("juz"), 30)
        self.assertEqual(quran.unit_count("hizb"), 60)

    def test_units_partition_every_ayah(self):
        for kind in ("juz", "hizb"):
            total = sum(b - a + 1 for n in range(1, quran.unit_count(kind) + 1) for _, a, b in quran.unit_slices(kind, n))
            self.assertEqual(total, quran.TOTAL_AYAHS)


@override_settings(PRIVATE_AUDIO_ROOT=Path(TMP))
class BaseCase(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user("alice", password="correct-horse-battery")
        self.bob = User.objects.create_user("bob", password="correct-horse-battery")

    def make(self, owner, surah=1, start=1, end=3, status="reviewed", **kw):
        return Recording.objects.create(
            owner=owner, surah=surah, start_ayah=start, end_ayah=end, status=status,
            audio=SimpleUploadedFile("x.mp3", MP3), size_bytes=len(MP3), **kw,
        )

    def token(self, rec, user):
        return signing.dumps({"r": rec.pk, "u": user.pk}, salt=AUDIO_SALT)


class CoverageTests(BaseCase):
    def test_union_and_gaps(self):
        self.make(self.alice, 1, 1, 3)
        self.make(self.alice, 1, 2, 5)  # overlaps; must not double count
        cov = Coverage(self.alice)
        self.assertEqual(cov.surah(1).done, 5)
        self.assertEqual(cov.gaps(1), [(6, 7)])
        self.assertEqual(cov.overall().done, 5)
        self.assertEqual(cov.unit("juz", 1).done, 5)

    def test_other_users_recordings_do_not_count(self):
        self.make(self.bob, 1, 1, 7)
        self.assertEqual(Coverage(self.alice).overall().done, 0)


class AccessTests(BaseCase):
    def test_pages_require_login(self):
        for name, args in [("dashboard", []), ("surah_list", []), ("upload", []), ("surah_detail", [1]),
                           ("units_juz", []), ("unit_hizb", [1])]:
            r = self.client.get(reverse(name, args=args))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn("/login/", r["Location"])

    def test_pages_render_for_user(self):
        self.client.force_login(self.alice)
        self.make(self.alice)
        for name, args in [("dashboard", []), ("surah_list", []), ("upload", []), ("surah_detail", [1]),
                           ("units_juz", []), ("units_hizb", []), ("unit_juz", [1]), ("unit_hizb", [60])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)

    def test_cannot_edit_or_delete_others_recording(self):
        rec = self.make(self.bob)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("recording_edit", args=[rec.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("recording_delete", args=[rec.pk])).status_code, 404)
        self.assertTrue(Recording.objects.filter(pk=rec.pk).exists())

    def test_delete_removes_file(self):
        rec = self.make(self.alice)
        path = Path(rec.audio.path)
        self.assertTrue(path.exists())
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_delete", args=[rec.pk]))
        self.assertFalse(path.exists())
        self.assertFalse(Recording.objects.filter(pk=rec.pk).exists())


class AudioStreamTests(BaseCase):
    def url(self, rec, user):
        return reverse("audio", args=[self.token(rec, user)])

    def test_anonymous_redirected(self):
        rec = self.make(self.alice)
        self.assertEqual(self.client.get(self.url(rec, self.alice)).status_code, 302)

    def test_owner_streams_with_range(self):
        rec = self.make(self.alice)
        self.client.force_login(self.alice)
        r = self.client.get(self.url(rec, self.alice))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "audio/mpeg")
        self.assertEqual(r["Accept-Ranges"], "bytes")
        r = self.client.get(self.url(rec, self.alice), HTTP_RANGE="bytes=0-9")
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r["Content-Range"], f"bytes 0-9/{len(MP3)}")
        self.assertEqual(b"".join(r.streaming_content), MP3[:10])
        r = self.client.get(self.url(rec, self.alice), HTTP_RANGE="bytes=99999-")
        self.assertEqual(r.status_code, 416)

    def test_other_user_cannot_use_token_or_guess(self):
        rec = self.make(self.alice)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(self.url(rec, self.alice)).status_code, 404)  # alice's token
        self.assertEqual(self.client.get(self.url(rec, self.bob)).status_code, 404)  # forged for bob, not owner

    def test_tampered_and_expired_tokens(self):
        rec = self.make(self.alice)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("audio", args=["garbage"])).status_code, 404)
        with override_settings(AUDIO_URL_TTL_SECONDS=-1):
            self.assertEqual(self.client.get(self.url(rec, self.alice)).status_code, 404)


@override_settings(PRIVATE_AUDIO_ROOT=Path(TMP))
class UploadTests(BaseCase):
    def post(self, audio, **over):
        data = {"audio": audio, "surah": 2, "start_ayah": 1, "end_ayah": 50, **over}
        self.client.force_login(self.alice)
        return self.client.post(reverse("upload"), data)

    def test_valid_upload(self):
        r = self.post(SimpleUploadedFile("a.mp3", MP3))
        self.assertEqual(r.status_code, 302)
        rec = Recording.objects.get()
        self.assertEqual((rec.owner, rec.surah, rec.start_ayah, rec.end_ayah), (self.alice, 2, 1, 50))
        self.assertEqual(len(rec.sha256), 64)
        self.assertNotEqual(Path(rec.audio.name).name, "a.mp3")  # random name, not the upload name
        self.assertTrue(rec.audio.name)
        self.assertEqual(Path(rec.audio.path).read_bytes(), MP3)
        self.client.get(reverse("surah_detail", args=[2]))  # renders the player without error

    def test_rejects_non_mp3(self):
        self.assertEqual(self.post(SimpleUploadedFile("a.mp3", b"<html>not audio</html>")).status_code, 200)
        self.assertEqual(self.post(SimpleUploadedFile("a.exe", MP3)).status_code, 200)
        self.assertEqual(Recording.objects.count(), 0)

    def test_rejects_bad_ranges(self):
        for over in ({"end_ayah": 287}, {"start_ayah": 10, "end_ayah": 5}, {"surah": 115}, {"start_ayah": 0}):
            r = self.post(SimpleUploadedFile("a.mp3", MP3), **over)
            self.assertEqual(r.status_code, 200, over)
        self.assertEqual(Recording.objects.count(), 0)

    @override_settings(MAX_AUDIO_MB=0)
    def test_rejects_oversize(self):
        self.assertEqual(self.post(SimpleUploadedFile("a.mp3", MP3)).status_code, 200)
        self.assertEqual(Recording.objects.count(), 0)


class LoginTests(BaseCase):
    def test_lockout_after_failures(self):
        for _ in range(5):
            self.client.post(reverse("login"), {"username": "alice", "password": "wrong"})
        r = self.client.post(reverse("login"), {"username": "alice", "password": "correct-horse-battery"})
        self.assertEqual(r.status_code, 429)

    def test_login_works(self):
        r = self.client.post(reverse("login"), {"username": "alice", "password": "correct-horse-battery"})
        self.assertEqual(r.status_code, 302)

    def test_security_headers(self):
        r = self.client.get(reverse("login"))
        self.assertIn("default-src 'self'", r["Content-Security-Policy"])
        self.assertEqual(r["X-Frame-Options"], "DENY")


import hashlib
import subprocess
import unittest

from . import audiofx


def make_real_mp3(seconds=2):
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
         "-c:a", "libmp3lame", "-f", "mp3", "-"], capture_output=True, check=True)
    return out.stdout


class PublicListeningTests(BaseCase):
    def test_only_published_recordings_are_visible(self):
        pub = self.make(self.alice, 1, 1, 3, status="published")
        priv = self.make(self.alice, 2, 1, 5, status="reviewed")  # reviewed is still private
        r = self.client.get(reverse("listen_home"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "الفَاتِحة")
        self.assertNotContains(r, "البَقَرَة")
        self.assertEqual(self.client.get(reverse("listen_surah", args=[1])).status_code, 200)
        self.assertEqual(self.client.get(reverse("listen_surah", args=[2])).status_code, 404)
        self.assertEqual(self.client.get(reverse("listen_audio", args=[pub.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("listen_audio", args=[priv.pk])).status_code, 404)

    def test_public_page_exposes_no_private_fields(self):
        rec = self.make(self.alice, 1, 1, 3, status="published", notes="ملاحظة", original_name="secret-name.mp3")
        body = self.client.get(reverse("listen_surah", args=[1])).content.decode()
        self.assertNotIn("secret-name", body)
        self.assertNotIn("alice", body)
        self.assertNotIn(rec.sha256 or "zzz", body)

    def test_publish_flag_is_opt_in_on_upload(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 1,
                                                 "start_ayah": 1, "end_ayah": 7})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Recording.objects.get().status, "draft")


def decode(data):
    """Mono 16-bit samples of an audio file."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", "8000", "-"],
                         input=data, capture_output=True, check=True)
    return array.array("h", out.stdout)


def peak(samples, start, end):
    part = samples[int(start * 8000):int(end * 8000)]
    return max(abs(v) for v in part) if part else 0


def probe_duration(data):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", "-"],
                         input=data, capture_output=True, check=True)
    try:
        return float(out.stdout)
    except ValueError:  # piped MP3 has no duration header for ffprobe
        return len(decode(data)) / 8000


ALL_EFFECTS = {"noise": "medium", "highpass": True, "bass": 6, "mid": 6, "treble": 6, "compression": "gentle",
               "reverb": "light", "loudness": "-16"}


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class EngineTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.data = make_real_mp3(8)

    def render(self, options, **kw):
        return audiofx.render(io.BytesIO(self.data), options, **kw)

    def test_trim_with_fades_keeps_audio(self):
        # Regression: fades used to be timed on the untrimmed file, which saved a silent version.
        out, info = self.render({"loudness": "off", "trim_start": 3, "trim_end": 7, "fade_in": 1, "fade_out": 1})
        x = decode(out)
        self.assertAlmostEqual(len(x) / 8000, 4.0, delta=0.15)
        middle = peak(x, 1.5, 2.5)
        self.assertGreater(middle, 1000)
        self.assertLess(peak(x, 0, 0.15), middle * 0.4)  # faded in
        self.assertLess(peak(x, len(x) / 8000 - 0.15, len(x) / 8000), middle * 0.4)  # faded out
        self.assertEqual(info["start"], 3)

    def test_every_effect_together_keeps_length_and_does_not_clip(self):
        out, info = self.render(ALL_EFFECTS)
        self.assertAlmostEqual(len(decode(out)) / 8000, 8.0, delta=0.2)  # no time stretching
        self.assertLessEqual(info["peak_db"], -0.3)

    def test_preview_is_a_short_excerpt_within_the_kept_part(self):
        data = make_real_mp3(50)
        out, info = audiofx.render(io.BytesIO(data), {"trim_start": 5}, excerpt_start=10)
        self.assertAlmostEqual(len(decode(out)) / 8000, audiofx.PREVIEW_SECONDS, delta=0.2)
        self.assertEqual(info["start"], 10)
        _, info = audiofx.render(io.BytesIO(data), {"trim_start": 5, "trim_end": 20}, excerpt_start=0)
        self.assertEqual(info["start"], 5)

    def test_progress_is_reported_and_cancel_stops(self):
        seen = []
        self.render({}, on_progress=seen.append)
        self.assertEqual(seen, sorted(seen))
        self.assertGreaterEqual(seen[-1], 95)
        with self.assertRaises(audiofx.Cancelled):
            self.render({}, should_cancel=lambda: True)

    def test_invalid_input(self):
        for bad in ({"trim_start": 5, "trim_end": 2}, {"fade_in": 9}, {"bass": 20}, {"reverb": "cathedral"}, {"pitch": 2}):
            with self.assertRaises(audiofx.AudioFxError, msg=str(bad)):
                self.render(bad)
        with self.assertRaises(audiofx.AudioFxError):
            audiofx.render(io.BytesIO(b"not audio"), {})

    def test_silence_does_not_break_loudness_levelling(self):
        silent = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=d=2", "-f", "mp3", "-"],
                                capture_output=True, check=True).stdout
        out, _ = audiofx.render(io.BytesIO(silent), {"loudness": "-16"})
        self.assertTrue(out)


class SettingsSafetyTests(TestCase):
    def test_defaults_are_conservative(self):
        self.assertEqual(audiofx.describe({}), ["ضبط المستوى -16 LUFS"])
        self.assertEqual(audiofx.describe({"loudness": "off"}), [])
        self.assertEqual(audiofx.tone_filters(audiofx.normalise({})), [])

    def test_no_filter_changes_pitch_or_speed(self):
        chain = ",".join(audiofx.tone_filters(audiofx.normalise(ALL_EFFECTS)))
        for name in ("atempo", "asetrate", "rubberband", "afftfilt", "vibrato"):
            self.assertNotIn(name, chain)

    def test_reverb_delays_are_short(self):
        # delays under 80 ms keep the effect a room tone, not a repeated syllable
        for value in filter(None, audiofx.REVERB.values()):
            delays = re.search(r"aecho=[\d.]+:[\d.]+:([\d|]+):", value).group(1).split("|")
            self.assertTrue(all(int(d) < 80 for d in delays))


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
@override_settings(AUDIO_JOBS_INLINE=True)
class StudioViewTests(BaseCase):
    def real(self, owner, seconds=4, **kw):
        data = make_real_mp3(seconds)
        return Recording.objects.create(owner=owner, surah=1, start_ayah=1, end_ayah=7,
                                        audio=SimpleUploadedFile("x.mp3", data), size_bytes=len(data), **kw), data

    def run_job(self, rec, action="save", **fields):
        return self.client.post(reverse("recording_enhance", args=[rec.pk]), {"action": action, **fields},
                                HTTP_ACCEPT="application/json")

    def test_save_creates_a_version_and_keeps_the_original(self):
        rec, data = self.real(self.alice)
        self.client.force_login(self.alice)
        r = self.run_job(rec, noise="light", bass="2", loudness="-18")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json()["job"]["status"], "done")
        v = rec.versions.get()
        rec.refresh_from_db()
        self.assertIsNone(rec.active_version_id)  # owner chooses after listening
        self.assertEqual(Path(rec.audio.path).read_bytes(), data)
        self.assertEqual((v.settings["noise"], v.settings["bass"], v.settings["loudness"]), ("light", 2, "-18"))
        self.assertIn("إزالة ضوضاء خفيفة", v.summary)
        self.assertIsNotNone(v.peak_db)
        self.assertEqual(RecordingEvent.objects.filter(kind="version_created").count(), 1)
        self.assertContains(self.client.get(reverse("recording_enhance", args=[rec.pk])), "إزالة ضوضاء خفيفة")

    def test_preview_is_playable_private_and_not_a_version(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        job = self.run_job(rec, "preview", reverb="light").json()["job"]  # preview needs no confirmation
        self.assertEqual((job["status"], rec.versions.count()), ("done", 0))
        self.assertEqual(self.client.get(job["audio_url"]).status_code, 200)
        preview_file = Path(ProcessingJob.objects.get().output.path)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(job["audio_url"]).status_code, 404)
        self.client.force_login(self.alice)
        self.run_job(rec, "preview")  # a new run removes the old preview
        self.assertFalse(preview_file.exists())
        self.assertEqual(ProcessingJob.objects.count(), 1)

    def test_saving_reverb_needs_confirmation(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        r = self.run_job(rec, reverb="very_light")
        self.assertEqual(r.status_code, 400)
        self.assertIn("الصدى", r.json()["error"])
        self.assertEqual(self.run_job(rec, reverb="very_light", confirm_reverb="on").status_code, 202)
        self.assertEqual(rec.versions.get().preset_label, "نسخة بصدى خفيف")

    def test_saving_with_nothing_selected_is_refused(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        self.assertEqual(self.run_job(rec, loudness="off").status_code, 400)
        self.assertEqual(rec.versions.count(), 0)

    def test_form_post_without_javascript_redirects(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"action": "save", "loudness": "-16"})
        self.assertRedirects(r, reverse("recording_enhance", args=[rec.pk]))
        self.assertEqual(rec.versions.count(), 1)

    def test_failure_is_recorded(self):
        rec = self.make(self.alice)
        Path(rec.audio.path).write_bytes(b"ID3 damaged, not real audio" * 20)
        self.client.force_login(self.alice)
        job = self.run_job(rec, loudness="-16").json()["job"]
        self.assertEqual(job["status"], "failed")
        self.assertTrue(job["error"])

    def test_one_job_at_a_time_cancel_and_stale(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        running = ProcessingJob.objects.create(owner=self.alice, recording=rec, kind="save", status="running")
        self.assertEqual(self.run_job(rec, loudness="-16").status_code, 409)
        r = self.client.post(reverse("recording_job_cancel", args=[rec.pk, running.pk]), HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 200)
        running.refresh_from_db()
        self.assertTrue(running.cancel_requested)
        ProcessingJob.objects.filter(pk=running.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        r = self.client.get(reverse("recording_job", args=[rec.pk, running.pk]))
        self.assertEqual(r.json()["job"]["status"], "failed")
        self.assertEqual(self.run_job(rec, loudness="-16").status_code, 202)

    def test_cancelled_before_start_produces_nothing(self):
        rec, _ = self.real(self.alice)
        job = ProcessingJob.objects.create(owner=self.alice, recording=rec, kind="save", cancel_requested=True)
        jobs.run(job.pk)
        job.refresh_from_db()
        self.assertEqual((job.status, rec.versions.count()), ("cancelled", 0))

    def test_load_settings_of_a_version(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        self.run_job(rec, mid="3", loudness="off")
        r = self.client.get(reverse("recording_enhance", args=[rec.pk]), {"from": rec.versions.get().pk})
        self.assertEqual(r.context["form"].initial["mid"], 3)
        self.assertEqual(r.context["form"].initial["loudness"], "off")

    def test_version_switch_and_public_serves_selected(self):
        rec, data = self.real(self.alice, status="published")
        self.client.force_login(self.alice)
        self.run_job(rec, loudness="-16")
        v = rec.versions.get()
        self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_version", "version": v.pk})
        self.client.logout()
        body = b"".join(self.client.get(reverse("listen_audio", args=[rec.pk])).streaming_content)
        self.assertEqual(body, Path(v.audio.path).read_bytes())
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_original"})
        self.client.logout()
        body = b"".join(self.client.get(reverse("listen_audio", args=[rec.pk])).streaming_content)
        self.assertEqual(body, data)

    def test_export_downloads_original_and_version(self):
        rec, data = self.real(self.alice)
        self.client.force_login(self.alice)
        self.run_job(rec, loudness="-16")
        v = rec.versions.get()
        r = self.client.get(reverse("recording_download", args=[rec.pk]))
        self.assertEqual(r["Content-Disposition"], 'attachment; filename="surah-001_1-7_original.mp3"')
        self.assertEqual(b"".join(r.streaming_content), data)
        r = self.client.get(reverse("version_download", args=[rec.pk, v.pk]))
        self.assertIn(f"_v{v.pk}.mp3", r["Content-Disposition"])
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse("recording_download", args=[rec.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("version_download", args=[rec.pk, v.pk])).status_code, 404)

    def test_cannot_touch_others_recording(self):
        rec, _ = self.real(self.bob)
        job = ProcessingJob.objects.create(owner=self.bob, recording=rec, kind="save")
        self.client.force_login(self.alice)
        self.assertEqual(self.run_job(rec).status_code, 404)
        self.assertEqual(self.client.get(reverse("recording_job", args=[rec.pk, job.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("recording_job_cancel", args=[rec.pk, job.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_original"}).status_code, 404)

    def test_delete_removes_every_file(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        self.run_job(rec, loudness="-16")
        self.run_job(rec, "preview")
        rec.refresh_from_db()
        files = [Path(rec.audio.path), Path(rec.versions.get().audio.path), Path(ProcessingJob.objects.get().output.path)]
        self.client.post(reverse("recording_delete", args=[rec.pk]))
        self.assertFalse(any(f.exists() for f in files))


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class BackgroundJobTests(TransactionTestCase):
    """The real threaded path (the other tests run jobs inline)."""

    def test_job_runs_in_the_background(self):
        user = User.objects.create_user("carol", password="correct-horse-battery")
        data = make_real_mp3(3)
        rec = Recording.objects.create(owner=user, surah=1, audio=SimpleUploadedFile("x.mp3", data), size_bytes=len(data))
        job = jobs.start(rec, user, "save", {"loudness": "-16"})
        for _ in range(200):
            job.refresh_from_db()
            if not job.active:
                break
            time.sleep(0.1)
        self.assertEqual((job.status, job.progress, rec.versions.count()), ("done", 100, 1))
        rec.delete()


from datetime import date

from . import hadith
from .models import Hadith, Narrator


class HadithDatabaseTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("staff", password="correct-horse-battery", is_staff=True)
        self.narr = Narrator.objects.create(name="أبو هريرة", bio="تعريف تجريبي", bio_source="مصدر تجريبي")

    def mk(self, kind="nabawi", matn="نص تجريبي", published=True, **kw):
        return Hadith.objects.create(kind=kind, matn=matn, is_published=published, **kw)

    def test_numbers_are_assigned_per_kind_and_unique(self):
        a, b, q = self.mk(), self.mk(), self.mk("qudsi")
        self.assertEqual((a.number, b.number, q.number), (1, 2, 1))
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            Hadith.objects.create(kind="nabawi", number=1, matn="x")

    def test_drafts_are_hidden_from_public(self):
        d = self.mk(published=False, matn="مسودة سرية")
        self.assertEqual(self.client.get(reverse("hadith_detail", args=["nabawi", d.number])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("hadith_list", args=["nabawi"])), "مسودة سرية")
        self.assertContains(self.client.get(reverse("hadith_today")), "لا توجد أحاديث منشورة")

    def test_detail_shows_every_field(self):
        h = self.mk(matn="المتن هنا", isnad="الإسناد هنا", narrator=self.narr, takhrij="رواه فلان",
                    sharh="الشرح هنا", sharh_source="كتاب الشرح")
        body = self.client.get(reverse("hadith_detail", args=["nabawi", h.number])).content.decode()
        for needle in ("المتن هنا", "الإسناد هنا", "أبو هريرة", "رواه فلان", "الشرح هنا", "كتاب الشرح", "حديث نبوي"):
            self.assertIn(needle, body)

    def test_text_is_escaped(self):
        h = self.mk(matn="<script>alert(1)</script>")
        body = self.client.get(reverse("hadith_detail", args=["nabawi", h.number])).content.decode()
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_daily_pick_alternates_and_falls_back(self):
        d1, d2 = date(2026, 12, 27), date(2026, 12, 28)
        self.assertIsNone(hadith.of_the_day(d1))
        n = self.mk()
        self.assertEqual(hadith.of_the_day(d1), n)  # only one kind exists
        q = self.mk("qudsi")
        self.assertEqual({hadith.of_the_day(d1).kind, hadith.of_the_day(d2).kind}, {"nabawi", "qudsi"})
        self.assertEqual(hadith.of_the_day(d1), hadith.of_the_day(d1))

    def test_narrator_pages_only_with_published_hadith(self):
        self.mk(published=False, narrator=self.narr)
        self.assertEqual(self.client.get(reverse("narrator_detail", args=[self.narr.pk])).status_code, 404)
        self.mk(narrator=self.narr)
        r = self.client.get(reverse("narrator_detail", args=[self.narr.pk]))
        self.assertContains(r, "تعريف تجريبي")
        self.assertContains(r, "مصدر تجريبي")

    def test_studio_requires_staff(self):
        for url in (reverse("studio_hadith_list"), reverse("studio_hadith_new"), reverse("studio_narrator_new")):
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.alice)  # logged in but not staff
        for url in (reverse("studio_hadith_list"), reverse("studio_hadith_new"), reverse("studio_narrator_new")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302)
            self.assertIn("/login/", r["Location"])
        r = self.client.post(reverse("studio_hadith_new"), {"kind": "nabawi", "matn": "x"})
        self.assertEqual(Hadith.objects.count(), 0)

    def test_staff_can_write_and_publish(self):
        self.client.force_login(self.staff)
        r = self.client.post(reverse("studio_narrator_new"), {"name": "عائشة", "bio": "تعريف"})
        self.assertEqual(r.status_code, 302)
        nar = Narrator.objects.get(name="عائشة")
        r = self.client.post(reverse("studio_hadith_new"), {
            "kind": "qudsi", "matn": "متن", "isnad": "إسناد", "narrator": nar.pk, "takhrij": "رواه مسلم",
            "sharh": "شرح", "sharh_source": "بيدي", "is_published": "on"})
        self.assertEqual(r.status_code, 302)
        h = Hadith.objects.get()
        self.assertEqual((h.kind, h.number, h.narrator, h.is_published), ("qudsi", 1, nar, True))
        r = self.client.post(reverse("studio_hadith_edit", args=[h.pk]), {"kind": "qudsi", "number": 1, "matn": "متن معدل"})
        self.assertEqual(r.status_code, 302)
        h.refresh_from_db()
        self.assertEqual((h.matn, h.is_published), ("متن معدل", False))  # unchecked box unpublishes
        self.client.post(reverse("studio_hadith_delete", args=[h.pk]))
        self.assertEqual(Hadith.objects.count(), 0)
        self.client.post(reverse("studio_narrator_delete", args=[nar.pk]))
        self.assertEqual(Narrator.objects.filter(name="عائشة").count(), 0)

    def test_deleting_narrator_keeps_hadith(self):
        h = self.mk(narrator=self.narr)
        self.narr.delete()
        h.refresh_from_db()
        self.assertIsNone(h.narrator)


from datetime import timedelta

from django.utils import timezone

from . import services
from .models import AudioVersion, Goal, RecordingEvent


class CompletionRuleTests(BaseCase):
    def test_only_reviewed_or_published_with_range_count(self):
        self.make(self.alice, 1, 1, 7, status="draft")
        self.assertEqual(Coverage(self.alice).overall().done, 0)
        self.make(self.alice, 1, 1, 3, status="reviewed")
        self.assertEqual(Coverage(self.alice).surah(1).done, 3)
        self.make(self.alice, 2, 1, 5, status="published")
        self.assertEqual(Coverage(self.alice).overall().done, 8)
        Recording.objects.create(owner=self.alice, surah=3, status="published", audio=SimpleUploadedFile("x.mp3", MP3))
        self.assertEqual(Coverage(self.alice).surah(3).done, 0)  # no explicit range -> never counted

    def test_surah_is_complete_only_when_every_ayah_is_counted(self):
        self.make(self.alice, 1, 1, 6)
        self.assertFalse(Coverage(self.alice).surah(1).complete)
        self.make(self.alice, 1, 7, 7)
        self.assertTrue(Coverage(self.alice).surah(1).complete)

    def test_no_automatic_completion_on_upload(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 1,
                                             "start_ayah": 1, "end_ayah": 7})
        self.assertEqual(Coverage(self.alice).overall().done, 0)  # a new upload is a draft
        rec = Recording.objects.get()
        self.client.post(reverse("recording_status", args=[rec.pk]), {"status": "reviewed"})
        self.assertEqual(Coverage(self.alice).overall().done, 7)

    def test_range_must_be_given_in_full_or_not_at_all(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 1, "start_ayah": 3})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 1})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Recording.objects.get().has_range)

    def test_dashboard_states_the_rule(self):
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("dashboard")), "قاعدة الاحتساب")


class StatusAndHistoryTests(BaseCase):
    def test_status_change_is_owner_only_and_logged(self):
        rec = self.make(self.alice, status="draft")
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse("recording_status", args=[rec.pk]), {"status": "published"}).status_code, 404)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.post(reverse("recording_status", args=[rec.pk]), {"status": "bogus"}).status_code, 404)
        self.client.post(reverse("recording_status", args=[rec.pk]), {"status": "published"})
        rec.refresh_from_db()
        self.assertEqual(rec.status, "published")
        self.assertEqual(RecordingEvent.objects.get(kind="status").owner, self.alice)

    def test_history_survives_deletion_and_is_private(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 2, "start_ayah": 1, "end_ayah": 5})
        rec = Recording.objects.get()
        self.client.post(reverse("recording_delete", args=[rec.pk]))
        kinds = list(RecordingEvent.objects.values_list("kind", flat=True))
        self.assertEqual(set(kinds), {"uploaded", "deleted"})
        self.assertContains(self.client.get(reverse("history")), "البَقَرَة")
        self.client.force_login(self.bob)
        self.assertNotContains(self.client.get(reverse("history")), "البَقَرَة")

    def test_upload_records_format_and_duration(self):
        self.client.force_login(self.alice)
        data = make_real_mp3(3) if audiofx.available() else MP3
        self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", data), "surah": 1})
        rec = Recording.objects.get()
        self.assertEqual(rec.audio_format, "mp3")
        if audiofx.available():
            self.assertAlmostEqual(rec.duration_seconds, 3.0, delta=0.3)


class DisplayTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)

    def test_status_next_cannot_leave_the_site(self):
        rec = self.make(self.alice, status="draft")
        url = reverse("recording_status", args=[rec.pk])
        r = self.client.post(url, {"status": "reviewed", "next": "//evil.example/x"})
        self.assertEqual(r["Location"], reverse("library"))
        r = self.client.post(url, {"status": "draft", "next": "/library/?page=2"})
        self.assertEqual(r["Location"], "/library/?page=2")

    def test_recording_date_and_surah_goal_name_are_readable(self):
        self.make(self.alice, recorded_on=timezone.localdate().replace(day=1))
        self.assertContains(self.client.get(reverse("library")), timezone.localdate().replace(day=1).isoformat())
        Goal.objects.create(owner=self.alice, title="g", kind="surah", surah=18, start_date=timezone.localdate())
        self.assertContains(self.client.get(reverse("goals")), quran.get_surah(18).name_ar)

    def test_small_progress_is_not_shown_as_zero(self):
        self.make(self.alice, 1, 1, 3)
        self.assertContains(self.client.get(reverse("dashboard")), "&lt;1<span")


class LibraryTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)

    def titles(self, **params):
        r = self.client.get(reverse("library"), params)
        self.assertEqual(r.status_code, 200)
        return [x.title for x in r.context["page"]]

    def test_empty_states(self):
        self.assertContains(self.client.get(reverse("library")), "مكتبتك فارغة")
        self.make(self.alice, title="أ")
        self.assertContains(self.client.get(reverse("library"), {"q": "zzz"}), "لا توجد نتائج مطابقة")

    def test_search_by_title_notes_and_surah_name(self):
        self.make(self.alice, 18, 1, 10, title="مراجعة الصباح")
        self.make(self.alice, 2, 1, 5, title="ثانية", notes="ملاحظة خاصة")
        self.assertEqual(self.titles(q="الصباح"), ["مراجعة الصباح"])
        self.assertEqual(self.titles(q="ملاحظة"), ["ثانية"])
        self.assertEqual(self.titles(q="الكهف"), ["مراجعة الصباح"])  # surah name, ignoring diacritics
        self.assertEqual(self.titles(q="بقره"), ["ثانية"])  # taa marbuta / spelling variants

    def test_filters(self):
        a = self.make(self.alice, 1, 1, 7, title="a", status="draft")
        b = self.make(self.alice, 2, 1, 5, title="b", status="published")
        c = Recording.objects.create(owner=self.alice, surah=3, title="c", status="reviewed", audio=SimpleUploadedFile("x.mp3", MP3))
        AudioVersion.objects.create(recording=b, audio=SimpleUploadedFile("v.mp3", MP3), preset="clean")
        self.assertEqual(self.titles(status="draft"), ["a"])
        self.assertEqual(self.titles(surah="2"), ["b"])
        self.assertEqual(self.titles(versions="with"), ["b"])
        self.assertEqual(sorted(self.titles(versions="without")), ["a", "c"])
        self.assertEqual(self.titles(range="without"), ["c"])
        today = timezone.localdate().isoformat()
        self.assertEqual(len(self.titles(date_from=today, date_to=today)), 3)
        self.assertEqual(self.titles(date_from=(timezone.localdate() + timedelta(days=1)).isoformat()), [])
        self.assertEqual(self.titles(sort="surah"), ["a", "b", "c"])

    def test_pagination_keeps_filters(self):
        for i in range(30):
            self.make(self.alice, 1, 1, 2, title=f"t{i}", status="draft")
        r = self.client.get(reverse("library"), {"status": "draft", "page": 2})
        self.assertEqual(r.context["page"].number, 2)
        self.assertEqual(len(r.context["page"]), 12)
        self.assertContains(r, "?status=draft&page=3")
        self.assertEqual(self.client.get(reverse("library"), {"page": 99}).status_code, 200)  # clamps to last page

    def test_only_own_recordings(self):
        self.make(self.bob, title="سر بوب")
        self.assertEqual(self.titles(), [])

    def test_bad_filter_values_do_not_break_the_page(self):
        self.make(self.alice, title="x")
        for params in ({"surah": "abc"}, {"status": "zzz"}, {"date_from": "not-a-date"}, {"sort": "??"}):
            self.assertEqual(self.client.get(reverse("library"), params).status_code, 200)


class GoalTests(BaseCase):
    def test_recordings_goal_counts_only_counted_recordings_in_window(self):
        today = timezone.localdate()
        g = Goal.objects.create(owner=self.alice, title="g", kind="recordings", target=2, start_date=today - timedelta(days=7))
        self.make(self.alice, status="draft")
        self.make(self.alice, 1, 1, 2)
        p = services.goal_progress(g, self.alice)
        self.assertEqual((p["done"], p["achieved"]), (1, False))
        self.make(self.alice, 2, 1, 2, recorded_on=today - timedelta(days=30))  # before the window
        self.assertEqual(services.goal_progress(g, self.alice)["done"], 1)
        self.make(self.alice, 2, 3, 4)
        self.assertTrue(services.goal_progress(g, self.alice)["achieved"])

    def test_ayahs_goal_counts_distinct_ayahs(self):
        g = Goal.objects.create(owner=self.alice, title="g", kind="ayahs", target=5, start_date=timezone.localdate())
        self.make(self.alice, 2, 1, 3)
        self.make(self.alice, 2, 2, 4)  # overlap: ayahs 1-4 are 4 distinct ones
        self.assertEqual(services.goal_progress(g, self.alice)["done"], 4)
        self.make(self.alice, 3, 1, 1)
        self.assertTrue(services.goal_progress(g, self.alice)["achieved"])

    def test_surah_goal_needs_every_ayah(self):
        g = Goal.objects.create(owner=self.alice, title="الفاتحة", kind="surah", surah=1, start_date=timezone.localdate())
        self.make(self.alice, 1, 1, 6)
        self.assertFalse(services.goal_progress(g, self.alice)["achieved"])
        self.make(self.alice, 1, 7, 7)
        self.assertTrue(services.goal_progress(g, self.alice)["achieved"])

    def test_expired_only_when_not_achieved(self):
        past = timezone.localdate() - timedelta(days=3)
        g = Goal.objects.create(owner=self.alice, title="g", kind="recordings", target=1, start_date=past - timedelta(days=5), deadline=past)
        self.assertTrue(services.goal_progress(g, self.alice)["expired"])
        self.make(self.alice, recorded_on=past - timedelta(days=1))
        p = services.goal_progress(g, self.alice)
        self.assertTrue(p["achieved"] and not p["expired"])

    def test_goal_pages_and_ownership(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("goal_new"), {"title": "ختمة رمضان", "kind": "recordings", "target": 3,
                                                   "start_date": timezone.localdate().isoformat()})
        self.assertEqual(r.status_code, 302)
        g = Goal.objects.get()
        self.assertContains(self.client.get(reverse("goals")), "ختمة رمضان")
        bad = self.client.post(reverse("goal_new"), {"title": "x", "kind": "surah", "start_date": timezone.localdate().isoformat()})
        self.assertEqual(bad.status_code, 200)  # surah goal needs a surah
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse("goal_edit", args=[g.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("goal_delete", args=[g.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("goals")), "ختمة رمضان")


class SearchHelperTests(TestCase):
    def test_normalization(self):
        self.assertEqual(quran.search_surahs("الفاتحه"), [1])
        self.assertEqual(quran.search_surahs("2"), [2])
        self.assertIn(36, quran.search_surahs("يس"))
        self.assertEqual(quran.search_surahs(""), [])


# --- video creator -----------------------------------------------------------
import json

from PIL import Image

from .models import Background, VideoProject
from .video import backgrounds as video_backgrounds
from .video import render as video_render
from .video import text as video_text
from .video import timing as video_timing


def picture(width=1600, height=900, fmt="JPEG", exif=False):
    out, extra = io.BytesIO(), {}
    if exif:
        data = Image.Exif()
        data[0x010F] = "SecretCamera"
        extra["exif"] = data.tobytes()
    Image.new("RGB", (width, height), "#336699").save(out, fmt, **extra)
    return out.getvalue()


class VideoEngineTests(TestCase):
    def test_every_ayah_wraps_back_to_the_exact_dataset_text(self):
        # Compares with the dataset itself, so a failure names the ayah key and prints no text.
        font, bad = video_text.quran_font(), []
        for surah in quran.surahs():
            for ayah in range(1, surah.count + 1):
                source = video_text.ayah_text(surah.number, ayah)
                lines = video_text.wrap(font, source, 92, 1600)
                if " ".join(lines) != source:
                    bad.append(f"{surah.number}:{ayah}")
        self.assertEqual(bad, [])

    def test_long_ayah_is_split_into_cards_without_losing_words(self):
        style = video_render.Style(orientation="portrait")
        (segment,) = video_render.build_segments(2, 282, 282, False, style)
        self.assertGreater(len(segment.cards), 1)
        self.assertTrue(all(len(card) <= style.max_lines for card in segment.cards))
        joined = " ".join(line for card in segment.cards for line in card)
        self.assertTrue(joined == video_text.ayah_text(2, 282))

    def test_approximate_timing_is_valid_and_bad_timing_is_rejected(self):
        starts = video_timing.approximate(60, [10, 30, 20])
        self.assertIsNone(video_timing.problem(starts, 3, 60))
        for bad in ([], [0, 10], [0, 20, 10], [0, 10, 61], [-1, 10, 20], [0, 0, 5], [0, float("nan"), 5]):
            self.assertIsNotNone(video_timing.problem(bad, 3, 60), bad)

    def test_schedule_covers_the_whole_audio_in_order(self):
        plan = video_timing.schedule([1.0, 4.0], 10, [[1], [1, 1]])
        self.assertEqual((plan[0][0], plan[-1][1]), (0, 10))
        for before, after in zip(plan, plan[1:]):
            self.assertAlmostEqual(before[1], after[0])

    def test_every_theme_draws_at_both_sizes(self):
        self.assertEqual(set(video_render.THEMES), set(video_backgrounds.DRAWERS))
        for name in video_render.THEMES:
            for size in video_render.SIZES.values():
                self.assertEqual(video_backgrounds.draw(name, size).size, size)


@override_settings(AUDIO_JOBS_INLINE=True)
@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class VideoCase(BaseCase):
    def setUp(self):
        super().setUp()
        data = make_real_mp3(3)
        self.rec = Recording.objects.create(owner=self.alice, surah=112, start_ayah=1, end_ayah=4,
                                            audio=SimpleUploadedFile("x.mp3", data), size_bytes=len(data))
        self.client.force_login(self.alice)

    def create(self):
        r = self.client.post(reverse("video_new"), {"recording": self.rec.pk})
        self.assertEqual(r.status_code, 302)
        return VideoProject.objects.get()

    def settings_data(self, p, **changes):
        data = {f: getattr(p, f) for f in ("audio_source", "start_ayah", "end_ayah", "theme", "orientation",
                                           "font_scale", "align", "position", "color", "scrim")}
        data.update({f: "on" for f in ("basmala", "show_reference", "motion") if getattr(p, f)})
        data.update(changes)
        return data


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class VideoViewTests(VideoCase):
    def test_new_project_is_labelled_approximate_and_previews(self):
        p = self.create()
        self.assertEqual((p.timing_mode, len(p.timings), p.basmala), ("approximate", 5, True))
        page = self.client.get(reverse("video_edit", args=[p.pk]))
        self.assertContains(page, "وليس مزامنة دقيقة")
        for segment in (0, 1, 2):
            r = self.client.get(reverse("video_frame", args=[p.pk, segment, 0]))
            self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(self.client.get(reverse("video_frame", args=[p.pk, 9, 0])).status_code, 404)

    def test_recording_without_a_range_cannot_become_a_video(self):
        rec = self.make(self.alice)
        Recording.objects.filter(pk=rec.pk).update(start_ayah=None, end_ayah=None)
        self.client.post(reverse("video_new"), {"recording": rec.pk})
        self.assertEqual(VideoProject.objects.count(), 0)

    def test_manual_timing_and_range_change(self):
        p = self.create()
        url = reverse("video_timing", args=[p.pk])
        self.client.post(url, {"action": "save", "t": ["0.1", "0.5", "1.0", "1.5", "2.0"]})
        p.refresh_from_db()
        self.assertEqual((p.timing_mode, p.timings), ("manual", [0.1, 0.5, 1.0, 1.5, 2.0]))
        self.client.post(url, {"action": "save", "t": ["0.1", "2.0", "1.0", "1.5", "2.5"]})
        p.refresh_from_db()
        self.assertEqual(p.timings, [0.1, 0.5, 1.0, 1.5, 2.0])  # rejected, unchanged
        self.client.post(reverse("video_edit", args=[p.pk]), self.settings_data(p, end_ayah=2))
        p.refresh_from_db()
        self.assertEqual((p.end_ayah, p.timing_mode, len(p.timings)), (2, "approximate", 3))

    def test_ayahs_outside_the_recording_are_rejected(self):
        p = self.create()
        self.client.post(reverse("video_edit", args=[p.pk]), self.settings_data(p, end_ayah=5))
        p.refresh_from_db()
        self.assertEqual(p.end_ayah, 4)

    def test_export_download_publish_mark_and_delete(self):
        p = self.create()
        r = self.client.post(reverse("video_export", args=[p.pk]), HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 202)
        p.refresh_from_db()
        self.assertEqual((p.status, p.progress, p.error), ("done", 100, ""))
        self.assertIsNone(p.published_at)  # never published automatically
        path = Path(p.output.path)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height",
                                "-show_entries", "format=duration", "-of", "json", str(path)],
                               capture_output=True, check=True)
        info = json.loads(probe.stdout)
        self.assertEqual({s["codec_name"] for s in info["streams"]}, {"h264", "aac"})
        self.assertIn((1920, 1080), [(s.get("width"), s.get("height")) for s in info["streams"]])
        self.assertAlmostEqual(float(info["format"]["duration"]), p.duration_seconds, delta=0.2)
        r = self.client.get(reverse("video_file", args=[p.pk]), {"download": 1})
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "video/mp4"))
        self.assertIn("attachment", r["Content-Disposition"])
        self.client.post(reverse("video_published", args=[p.pk]))
        p.refresh_from_db()
        self.assertIsNotNone(p.published_at)
        self.assertEqual(services.activity(self.alice)["videos_published"], 1)
        self.client.post(reverse("video_edit", args=[p.pk]), self.settings_data(p, theme="night"))
        p.refresh_from_db()
        self.assertTrue(p.stale)
        self.client.post(reverse("video_delete", args=[p.pk]))
        self.assertFalse(path.exists())

    def test_failed_export_can_be_retried(self):
        p = self.create()
        VideoProject.objects.filter(pk=p.pk).update(duration_seconds=2.0, timings=[0, 0.3, 0.6, 0.9, 1.2])
        self.client.post(reverse("video_export", args=[p.pk]), HTTP_ACCEPT="application/json")
        p.refresh_from_db()
        self.assertEqual(p.status, "failed")  # the audio no longer matches the saved length
        self.assertTrue(p.error)
        self.assertFalse(p.output)
        self.assertContains(self.client.get(reverse("video_edit", args=[p.pk])), "أعد المحاولة")
        self.client.post(reverse("video_timing", args=[p.pk]), {"action": "approximate"})
        self.client.post(reverse("video_export", args=[p.pk]), HTTP_ACCEPT="application/json")
        p.refresh_from_db()
        self.assertEqual(p.status, "done")

    def test_one_job_at_a_time(self):
        p = self.create()
        ProcessingJob.objects.create(owner=self.alice, recording=self.rec, kind="save", status="running")
        r = self.client.post(reverse("video_export", args=[p.pk]), HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 409)

    def test_other_users_cannot_reach_a_project(self):
        p = self.create()
        self.client.force_login(self.bob)
        for name, args in (("video_edit", [p.pk]), ("video_status", [p.pk]), ("video_file", [p.pk]),
                           ("video_delete", [p.pk]), ("video_frame", [p.pk, 0, 0])):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 404, name)
        for name in ("video_export", "video_cancel", "video_timing", "video_published", "video_delete"):
            self.assertEqual(self.client.post(reverse(name, args=[p.pk])).status_code, 404, name)
        self.assertEqual(self.client.post(reverse("video_new"), {"recording": self.rec.pk}).status_code, 404)


@override_settings(PRIVATE_AUDIO_ROOT=Path(TMP))
class BackgroundTests(BaseCase):
    def upload(self, data, approved=True):
        fields = {"name": "بحر", "credit": "تصويري", "image": SimpleUploadedFile("p.jpg", data)}
        if approved:
            fields["approved"] = "on"
        return self.client.post(reverse("backgrounds"), fields)

    def test_upload_is_checked_stripped_and_private(self):
        self.client.force_login(self.alice)
        for bad in (b"not an image", picture(300, 200)):
            self.assertEqual(self.upload(bad).status_code, 200)
        self.assertEqual(self.upload(picture(), approved=False).status_code, 200)
        self.assertEqual(Background.objects.count(), 0)
        self.assertEqual(self.upload(picture(3000, 2000, exif=True)).status_code, 302)
        item = Background.objects.get()
        with Image.open(item.image.path) as img:
            self.assertEqual((max(img.size), dict(img.getexif())), (2600, {}))
        self.assertEqual(self.client.get(reverse("background_image", args=[item.pk])).status_code, 200)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse("background_image", args=[item.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("background_delete", args=[item.pk])).status_code, 404)


class ActivityTests(BaseCase):
    def test_counts_and_week_start(self):
        self.assertEqual(services.week_start(date(2026, 12, 27)), date(2026, 12, 26))  # Sunday -> Saturday
        self.assertEqual(services.week_start(date(2026, 12, 26)), date(2026, 12, 26))
        rec = self.make(self.alice, status="draft")
        self.make(self.bob)
        act = services.activity(self.alice)
        self.assertEqual((act["week"], act["month"], act["no_duration"], act["jobs"]), (1, 1, 1, []))
        ProcessingJob.objects.create(owner=self.alice, recording=rec, kind="save", status="failed")
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("dashboard")), "فشل")


from unittest import mock

from .video import translation as video_translation


def fake_quranenc(path):
    """Stands in for the QuranEnc API; the strings are placeholders, not translations."""
    if path.startswith("translations/list"):
        return {"translations": [{"key": "english_saheeh", "version": "9.9"}]}
    if "/aya/" in path:
        return {"result": {"sura": "1", "aya": "1", "translation": "placeholder opening"}}
    sura = path.split("/")[3].split("?")[0]
    return {"result": [{"sura": sura, "aya": str(a), "translation": f"placeholder {a}"} for a in range(1, 287)]}


class TranslationTests(TestCase):
    def test_snapshot_keeps_name_version_and_exact_text(self):
        with mock.patch.object(video_translation, "_get", fake_quranenc):
            snap = video_translation.fetch("english_saheeh", 112, 2, 3, True)
        self.assertEqual((snap["version"], snap["surah"], snap["ayahs"]),
                         ("9.9", 112, {"2": "placeholder 2", "3": "placeholder 3", "0": "placeholder opening"}))

    def test_only_footnote_numbers_are_removed(self):
        def marked(path):
            data = fake_quranenc(path)
            if "/sura/" in path:
                data["result"][0]["translation"] = "word,[12] [is] word.[3]"
            return data

        with mock.patch.object(video_translation, "_get", marked):
            snap = video_translation.fetch("english_saheeh", 112, 1, 1, False)
        self.assertEqual(snap["ayahs"]["1"], "word, [is] word.")

    def test_incomplete_or_unknown_is_rejected(self):
        with mock.patch.object(video_translation, "_get", fake_quranenc):
            for args in (("english_other", 112, 1, 2, False), ("english_saheeh", 2, 280, 290, False)):
                with self.assertRaises(video_translation.TranslationError):
                    video_translation.fetch(*args)

    def test_longest_ayah_fits_both_sizes_without_cutting(self):
        long_text = ("placeholder wording with āīū ḥ ʿ and ﷺ " * 40)[:1400].strip()
        snap = {"surah": 2, "name": "x", "version": "1", "ayahs": {"282": long_text}}
        for orientation in ("landscape", "portrait"):
            style = video_render.Style(orientation=orientation, translation=snap)
            (segment,) = video_render.build_segments(2, 282, 282, False, style)
            for card in range(len(segment.cards)):
                video_render.card_layer(style, 2, segment, card)
        font = video_text.LatinFont()
        self.assertEqual(" ".join(font.wrap(long_text, 24, 900)).split(), long_text.split())

    def test_translation_of_another_verse_is_never_drawn(self):
        style = video_render.Style(translation={"surah": 2, "name": "x", "version": "1", "ayahs": {"1": "placeholder"}})
        (segment,) = video_render.build_segments(112, 1, 1, False, style)
        with self.assertRaises(video_text.TextError):
            video_render.card_layer(style, 112, segment, 0)


@override_settings(AUDIO_JOBS_INLINE=True)
@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class VideoTranslationViewTests(VideoCase):
    def test_choose_fail_and_remove(self):
        p = self.create()
        url = reverse("video_edit", args=[p.pk])

        def offline(path):
            raise video_translation.TranslationError("offline")

        with mock.patch.object(video_translation, "_get", offline):
            self.client.post(url, self.settings_data(p, translation_key="english_saheeh"))
        p.refresh_from_db()
        self.assertEqual((p.translation_key, p.translation), ("", {}))
        with mock.patch.object(video_translation, "_get", fake_quranenc):
            self.client.post(url, self.settings_data(p, translation_key="english_saheeh"))
        p.refresh_from_db()
        self.assertEqual(sorted(p.translation["ayahs"]), ["0", "1", "2", "3", "4"])
        r = self.client.get(reverse("video_frame", args=[p.pk, 2, 0]))
        self.assertEqual(r.status_code, 200)
        self.client.post(url, self.settings_data(p, translation_key=""))
        p.refresh_from_db()
        self.assertEqual(p.translation, {})



class HardeningTests(BaseCase):
    def test_oversized_request_is_refused_before_it_is_read(self):
        with override_settings(MAX_AUDIO_MB=1):
            r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", b"x" * (4 * 1024 * 1024))})
        self.assertEqual(r.status_code, 413)

    @unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
    def test_fake_mp3_header_is_rejected(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", b"ID3" + b"\0" * 2000), "surah": 1})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Recording.objects.exists())

    def test_admin_signs_in_through_the_throttled_login(self):
        url = f"/{settings.ADMIN_URL}login/"
        r = self.client.post(url, {"username": "alice", "password": "correct-horse-battery"})
        self.assertIn(reverse("login"), r["Location"])
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_second_job_is_refused(self):
        rec = self.make(self.alice)
        ProcessingJob.objects.create(owner=self.alice, recording=rec, kind="save", status="queued")
        with self.assertRaises(jobs.Busy):
            jobs.start(rec, self.alice, "save", {})
        self.assertEqual(ProcessingJob.objects.count(), 1)

    def test_side_menu_marks_the_current_page(self):
        self.client.force_login(self.alice)
        body = self.client.get(reverse("library")).content.decode()
        self.assertIn('id="side"', body)
        self.assertEqual(body.count('aria-current="page"'), 1)


class NarratorImportTests(TestCase):
    def test_loads_ten_drafts_and_keeps_what_the_owner_wrote(self):
        Narrator.objects.create(name="عمر بن الخطاب", bio="own words")
        call_command("load_narrators", stdout=io.StringIO())
        call_command("load_narrators", stdout=io.StringIO())
        self.assertEqual(Narrator.objects.count(), 10)
        self.assertEqual(Narrator.objects.get(name="عمر بن الخطاب").bio, "own words")
        self.assertFalse(Narrator.objects.filter(is_published=True).exists())
        self.assertFalse(Narrator.objects.filter(died="").exists())
        self.assertFalse(Narrator.objects.filter(sources="").exists())

    def test_public_only_when_published(self):
        call_command("load_narrators", stdout=io.StringIO())
        n = Narrator.objects.get(name="أبو هريرة")
        url = reverse("narrator_detail", args=[n.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        Narrator.objects.filter(pk=n.pk).update(is_published=True)
        self.assertContains(self.client.get(url), "5374")
