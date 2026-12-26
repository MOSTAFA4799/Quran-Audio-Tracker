"""Audio enhancement with ffmpeg. The original file is never touched; a new MP3 is produced.

Presets
- clean: gentle noise reduction, low-frequency rumble cut, loudness levelling.
- room:  clean + a very light, short room ambience (delays under 80 ms at low gain, so it is
         heard as space and not as a repeated letter). Optional, off by default; the owner must
         listen and confirm that no letter is repeated or blurred.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

PRESETS = {
    "clean": "highpass=f=70,afftdn=nr=10:nf=-40,loudnorm=I=-16:TP=-1.5:LRA=11",
    "room": "highpass=f=70,afftdn=nr=10:nf=-40,aecho=0.9:0.9:30|55:0.10|0.06,loudnorm=I=-16:TP=-1.5:LRA=11",
}
MAX_SECONDS = 60 * 60
TIMEOUT_SECONDS = 600


class AudioFxError(Exception):
    pass


def available():
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise AudioFxError("تعذّر قراءة الملف الصوتي.")


def process(source_file, preset):
    """Return bytes of the enhanced MP3 made from a file-like object."""
    if preset not in PRESETS:
        raise AudioFxError("إعداد غير معروف.")
    if not available():
        raise AudioFxError("ffmpeg غير مثبّت على الخادم.")
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp, "in.mp3"), Path(tmp, "out.mp3")
        with open(src, "wb") as fh:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                fh.write(chunk)
        if _duration(src) > MAX_SECONDS:
            raise AudioFxError("الملف أطول من ساعة.")
        cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-vn", "-af", PRESETS[preset],
               "-c:a", "libmp3lame", "-q:a", "2", str(dst)]
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
        except subprocess.TimeoutExpired:
            raise AudioFxError("استغرقت المعالجة وقتاً طويلاً.")
        if run.returncode != 0 or not dst.exists():
            raise AudioFxError("فشلت معالجة الصوت.")
        return dst.read_bytes()
