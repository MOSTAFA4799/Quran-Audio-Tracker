# تلاوتي · Quran Audio Tracker

Private tracker for your own recitation recordings (MP3). Upload a recording, mark which ayahs it covers
(for example Al-Baqarah 1–50), and see progress by surah, juz and hizb. Arabic RTL interface in the MS Lab identity.

## Features
- Private login, no sign-up. One or more users; each sees only their own data. The only public pages are
  `/listen/` (published recordings) and the daily hadith.
- Searchable library (title, notes, surah name) with filters, sorting and pagination.
- Recordings per surah with an optional ayah range (give both ends or neither); partial surahs are expected.
- Statuses draft / reviewed / published, kept audio versions with their settings, goals and a history log.
- Progress per surah (ayah strip + gaps you still need to record), per juz (30) and per hizb (60), plus a dashboard.
- Quick upload from mobile or PC; "full surah" shortcut; edit range, or delete (file is removed too).
- Quran video creator with verified verse text, and dashboard statistics.

## Completion rule
An ayah counts only when a recording of that surah has an explicit ayah range covering it **and** its status is
"reviewed" or "published". Drafts and recordings without a range never count, and nothing is marked complete
automatically. Overlapping ranges are counted once. The rule lives in `COUNTED_STATUSES` (`tracker/models.py`).

## Run locally
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DJANGO_DEBUG=1
python manage.py migrate
python manage.py createsuperuser        # this is your login
python manage.py runserver
```
Open http://localhost:8000. Admin is at `/manage-9f3k/` (change it with `DJANGO_ADMIN_URL`).

## Security model
- Audio lives outside static files (`PRIVATE_AUDIO_ROOT`, or a private R2 bucket). Random file names.
- Playback goes through `/audio/<signed token>/`: needs login, a token signed for that user that expires
  (default 10 minutes), and ownership of the recording. R2 mode redirects to a short-lived presigned URL.
- Uploads: MP3 only, magic-byte check, size cap (`MAX_AUDIO_MB`), range validated against the surah.
- Login lockout after 5 failures, CSRF, strict CSP (no inline scripts or styles), HSTS and secure cookies
  when `DJANGO_DEBUG=0`, `no-store` on private pages, password validators (min 10 chars).
- Secrets only in environment variables (see `.env.example`).

## Free hosting (recommended)
- Audio: Cloudflare R2 (free tier, no egress fees). `pip install -r requirements-r2.txt` and set the `R2_*` variables.
- App + database: any free Django host (Render, Fly.io, PythonAnywhere). Use PostgreSQL via `DB_*`.
  Free tiers can sleep or change; keep audio in R2 and check current limits before you rely on one.
- Deploy: `Procfile` runs migrations and `collectstatic`, then gunicorn.

## Develop
```bash
python manage.py test
npm install && ./static_src/build.sh     # rebuild Tailwind CSS (committed output)
python tools/build_quran_data.py path/to/hafs.json   # regenerate Quran structure data
```
Later ideas: show the mushaf page with `quran-engine`, import in bulk, backup/export.

## Cloudflare R2 setup
1. Copy `.env.example` to `.env` (the app reads it automatically; it is git-ignored) and fill `R2_BUCKET`,
   `R2_ENDPOINT_URL`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`. The endpoint is the account S3 URL without the bucket name.
2. `pip install -r requirements-r2.txt`
3. Keep the bucket private (no public access, no custom domain). Playback uses short-lived presigned URLs.

## Public listening
- New recordings are private drafts. Set the status to "منشور" to show one at `/listen/`
  (no login; only title, surah, ayah range, notes and the audio are exposed). Change the status to take it down.

- Set `RECITER_NAME` in `.env` to show your name on the public pages.
- Install ffmpeg on Windows: `winget install Gyan.FFmpeg`, then reopen PowerShell.

## Audio studio
On any recording, "استوديو الصوت" (needs `ffmpeg`) offers trim and fades, noise reduction, a high-pass filter,
three-band equaliser (±6 dB), gentle compression, loudness levelling and an optional very light room ambience
(delays under 80 ms). Only loudness levelling is on by default. A peak limiter (about -1 dB) guards against clipping.
- Preview 30 seconds, compare with the untouched original (A/B), then save as a new version or download the MP3.
- Nothing changes pitch or speed or synthesises audio. The app cannot check or correct Tajweed.
- Saving a version with ambience needs a confirmation that you listened. Scholars differ on effects on recitation.
- Processing runs in a background thread with progress and cancel; no queue server is needed. A server restart
  stops a running job, which is then reported as failed. Set `AUDIO_JOBS_INLINE=1` to run inside the request.

## Video creator
"الفيديو" turns a recording with a known ayah range into an MP4 (1920×1080 or 1080×1920, H.264/AAC). Needs `ffmpeg`.
- Verse text comes from `quran-text` (hash-checked), shaped with HarfBuzz and drawn with FreeType. No image model.
- Six themes drawn by code, or your own uploaded picture (re-encoded, location data removed, private).
- Typography, colour, position, dimming, reference line, basmala and a slow background movement are adjustable.
- **Timing is approximate** (by letter count) until you set it yourself by tapping at the start of each ayah.
  The app does not detect words or ayahs in audio. A long ayah split over several cards is divided by estimate.
- Export runs in the background with progress, cancel and retry. Nothing is ever published or uploaded elsewhere;
  "منشور" is only your own mark for the statistics. Limit: 30 minutes per video.
- Optional English translation of the meanings (Saheeh International or Rowwad), fetched from QuranEnc.com
  when you choose it and shown with its name and version. Footnotes are not shown. An ayah split over several
  cards shows its whole translation on each. QuranEnc publishes no reuse terms; see `NOTICE.md`.
- Export uses much more CPU and memory than the rest of the app and is untested on free hosting tiers.

## Hardening and layout
- Oversized requests are refused (413) before being read; MP3 uploads are checked with `ffprobe` when installed.
- The admin signs in through the same attempt-limited login as the site. Attempts are counted per server process.
- One processing or export job per user at a time. Jobs run in a thread of the web process, not a queue server.
- App warnings and errors are logged to the console (`DJANGO_LOG_LEVEL`).
- Side navigation on wide screens; a menu button and bottom bar on phones and tablets.

## Narrator biographies
`python manage.py load_narrators` adds ten Companions (birth, death, biography, battles, hadith count, references)
as **unpublished drafts**, filling only empty fields. The data in `tracker/data/narrators.json` was gathered with
AI web research from page summaries: check each entry against its references, then tick "منشور للزوار".
Blank fields mean no source was opened for them.
