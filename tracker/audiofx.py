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
    "none": "",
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


def process(source_file, preset, trim_start=None, trim_end=None, fade_in=0.0, fade_out=0.0):
    """Return bytes of the edited MP3 made from a file-like object.

    trim_start/trim_end are seconds within the original; fades are seconds inside the kept part.
    """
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
        duration = _duration(src)
        start = max(float(trim_start or 0), 0.0)
        end = min(float(trim_end), duration) if trim_end else duration
        if start >= end or start >= duration:
            raise AudioFxError("حدود القص غير صحيحة.")
        length = end - start
        fade_in, fade_out = float(fade_in or 0), float(fade_out or 0)
        if fade_in < 0 or fade_out < 0 or fade_in + fade_out > length:
            raise AudioFxError("مدة التلاشي أطول من المقطع.")
        filters = [PRESETS[preset]] if PRESETS[preset] else []
        if fade_in:
            filters.append(f"afade=t=in:st=0:d={fade_in:.3f}")
        if fade_out:
            filters.append(f"afade=t=out:st={length - fade_out:.3f}:d={fade_out:.3f}")
        cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-vn", "-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
        if filters:
            cmd += ["-af", ",".join(filters)]
        cmd += ["-c:a", "libmp3lame", "-q:a", "2", str(dst)]
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
        except subprocess.TimeoutExpired:
            raise AudioFxError("استغرقت المعالجة وقتاً طويلاً.")
        if run.returncode != 0 or not dst.exists():
            raise AudioFxError("فشلت معالجة الصوت.")
        return dst.read_bytes()


def duration_of(fileobj):
    """Duration in seconds of an uploaded/stored file, or None when ffprobe is missing or cannot read it."""
    if not available():
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "probe.mp3")
            with open(path, "wb") as fh:
                for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
                    fh.write(chunk)
            return round(_duration(path), 2)
    except (AudioFxError, subprocess.TimeoutExpired, OSError):
        return None
