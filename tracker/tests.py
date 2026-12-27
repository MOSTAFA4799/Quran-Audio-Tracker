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

    def make(self, owner, surah=1, start=1, end=3):
        return Recording.objects.create(
            owner=owner, surah=surah, start_ayah=start, end_ayah=end,
            audio=SimpleUploadedFile("x.mp3", MP3), size_bytes=len(MP3),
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
        pub = self.make(self.alice, 1, 1, 3)
        priv = self.make(self.alice, 2, 1, 5)
        pub.is_public = True
        pub.save()
        r = self.client.get(reverse("listen_home"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "الفَاتِحة")
        self.assertNotContains(r, "البَقَرَة")
        self.assertEqual(self.client.get(reverse("listen_surah", args=[1])).status_code, 200)
        self.assertEqual(self.client.get(reverse("listen_surah", args=[2])).status_code, 404)
        self.assertEqual(self.client.get(reverse("listen_audio", args=[pub.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("listen_audio", args=[priv.pk])).status_code, 404)

    def test_public_page_exposes_no_private_fields(self):
        rec = self.make(self.alice, 1, 1, 3)
        rec.is_public, rec.notes, rec.original_name = True, "ملاحظة", "secret-name.mp3"
        rec.save()
        body = self.client.get(reverse("listen_surah", args=[1])).content.decode()
        self.assertNotIn("secret-name", body)
        self.assertNotIn("alice", body)
        self.assertNotIn(rec.sha256 or "zzz", body)

    def test_publish_flag_is_opt_in_on_upload(self):
        self.client.force_login(self.alice)
        r = self.client.post(reverse("upload"), {"audio": SimpleUploadedFile("a.mp3", MP3), "surah": 1,
                                                 "start_ayah": 1, "end_ayah": 7})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Recording.objects.get().is_public)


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
        self.assertTrue(rec.processed_audio)
        self.assertEqual(rec.processing_preset, "clean")
        self.assertFalse(rec.play_processed)  # owner chooses after listening
        self.assertEqual(hashlib.sha256(Path(rec.audio.path).read_bytes()).hexdigest(), before)
        self.assertGreater(Path(rec.processed_audio.path).stat().st_size, 1000)

    def test_room_requires_confirmation(self):
        rec, _ = self.real(self.alice)
        self.client.force_login(self.alice)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "room"})
        self.assertEqual(r.status_code, 200)
        rec.refresh_from_db()
        self.assertFalse(rec.processed_audio)
        r = self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "room", "confirm_room": "on"})
        self.assertEqual(r.status_code, 302)
        rec.refresh_from_db()
        self.assertEqual(rec.processing_preset, "room")

    def test_version_switch_and_public_serves_selected(self):
        rec, data = self.real(self.alice)
        self.client.force_login(self.alice)
        self.client.post(reverse("recording_enhance", args=[rec.pk]), {"preset": "clean"})
        rec.refresh_from_db()
        rec.is_public = True
        rec.save()
        self.client.post(reverse("recording_version", args=[rec.pk]), {"action": "use_processed"})
        rec.refresh_from_db()
        self.assertTrue(rec.play_processed)
        self.client.logout()
        body = b"".join(self.client.get(reverse("listen_audio", args=[rec.pk])).streaming_content)
        self.assertEqual(body, Path(rec.processed_audio.path).read_bytes())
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
        a, b = Path(rec.audio.path), Path(rec.processed_audio.path)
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
        rec.refresh_from_db()
        self.assertAlmostEqual(probe_duration(Path(rec.processed_audio.path).read_bytes()), 2.5, delta=0.25)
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
