import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from . import quran
from .models import Recording
from .services import Coverage
from .views import AUDIO_SALT

User = get_user_model()
TMP = tempfile.mkdtemp()
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 300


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
        self.assertEqual(r.content, MP3[:10])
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


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class EnhanceTests(BaseCase):
    def real(self, owner):
        data = make_real_mp3()
        return Recording.objects.create(owner=owner, surah=1, start_ayah=1, end_ayah=7,
                                        audio=SimpleUploadedFile("x.mp3", data), size_bytes=len(data)), data

    def test_clean_creates_copy_and_keeps_original(self):
        rec, data = self.real(self.alice)
        before = hashlib.sha256(Path(rec.audio.path).read_bytes()).hexdigest()
        self.client.force_login(self.alice)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "clean"})
        self.assertEqual(r.status_code, 302)
        rec.refresh_from_db()
        v = rec.versions.get()
        self.assertEqual(v.preset, "clean")
        self.assertIsNone(rec.active_version_id)  # owner chooses after listening
        self.assertEqual(hashlib.sha256(Path(rec.audio.path).read_bytes()).hexdigest(), before)
        self.assertGreater(Path(v.audio.path).stat().st_size, 1000)
        self.assertGreater(v.duration_seconds, 1)

    def test_room_requires_confirmation(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "room"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(rec.versions.count(), 0)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "room", "confirm_room": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(rec.versions.get().preset, "room")

    def test_version_switch_and_public_serves_selected(self):
        rec, data = self.real(self.alice)
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "clean"})
        Recording.objects.filter(pk=rec.pk).update(status="published")
        v = rec.versions.get()
        self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_version", "version": v.pk})
        rec.refresh_from_db()
        self.assertEqual(rec.active_version_id, v.pk)
        self.client.logout()
        body = b"".join(self.client.get(reverse("listen_audio", args=[rec.pk])).streaming_content)
        self.assertEqual(body, Path(v.audio.path).read_bytes())
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_original"})
        self.client.logout()
        body = b"".join(self.client.get(reverse("listen_audio", args=[rec.pk])).streaming_content)
        self.assertEqual(body, data)

    def test_cannot_touch_others_recording(self):
        rec, _ = self.real(self.bob)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "clean"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_original"}).status_code, 404)

    def test_delete_removes_both_files(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "clean"})
        rec.refresh_from_db()
        a, b = Path(rec.audio.path), Path(rec.versions.get().audio.path)
        self.client.post(reverse("recording_delete", args=[rec.pk]))
        self.assertFalse(a.exists() or b.exists())

    def test_room_filter_delays_are_short(self):
        # delays under 80 ms keep the effect a room tone, not a repeated syllable
        import re
        delays = re.search(r"aecho=[\d.]+:[\d.]+:([\d|]+):", audiofx.PRESETS["room"]).group(1).split("|")
        self.assertTrue(all(int(d) < 80 for d in delays))


def probe_duration(data):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", "-"],
                         input=data, capture_output=True, check=True)
    return float(out.stdout)


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class TrimTests(TestCase):
    def setUp(self):
        import io
        self.data = make_real_mp3(6)
        self.io = io

    def run_fx(self, preset="none", **kw):
        return audiofx.process(self.io.BytesIO(self.data), preset, **kw)

    def test_trim_keeps_selected_part(self):
        out = self.run_fx(trim_start=1, trim_end=4)
        self.assertAlmostEqual(probe_duration(out), 3.0, delta=0.2)

    def test_fades_and_preset_do_not_change_length(self):
        out = self.run_fx("clean", trim_start=0.5, trim_end=3.5, fade_in=0.5, fade_out=0.5)
        self.assertAlmostEqual(probe_duration(out), 3.0, delta=0.25)

    def test_rejects_bad_parameters(self):
        for kw in ({"trim_start": 4, "trim_end": 2}, {"trim_start": 99}, {"fade_in": 4, "fade_out": 4, "trim_end": 3}):
            with self.assertRaises(audiofx.AudioFxError):
                self.run_fx(**kw)

    def test_none_preset_without_edits_still_works(self):
        self.assertAlmostEqual(probe_duration(self.run_fx()), 6.0, delta=0.2)


@unittest.skipUnless(audiofx.available(), "ffmpeg not installed")
class EditorViewTests(BaseCase):
    def test_trim_via_form(self):
        data = make_real_mp3(6)
        rec = Recording.objects.create(owner=self.alice, surah=1, start_ayah=1, end_ayah=7,
                                       audio=SimpleUploadedFile("x.mp3", data), size_bytes=len(data))
        self.client.force_login(self.alice)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]),
                             {"preset": "none", "trim_start": "1", "trim_end": "3.5", "fade_in": "0.3"})
        self.assertEqual(r.status_code, 302)
        v = rec.versions.get()
        self.assertAlmostEqual(probe_duration(Path(v.audio.path).read_bytes()), 2.5, delta=0.25)
        self.assertEqual((v.trim_start, v.trim_end, v.fade_in), (1.0, 3.5, 0.3))  # settings are kept with the version
        bad = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "none", "trim_start": "5", "trim_end": "2"})
        self.assertEqual(bad.status_code, 200)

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
