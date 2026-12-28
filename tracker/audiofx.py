"""Audio enhancement with ffmpeg. The original file is never touched; a new MP3 is produced.

Every effect is optional and listed in `OPTIONS`. Nothing here changes pitch or speed, and nothing
synthesises or replaces audio: the filters only reduce noise, shape tone and level, and (if asked)
add a very short room ambience. No setting can check or correct Tajweed.

Chain order: trim -> rumble filter -> noise reduction -> equaliser -> compression -> ambience
-> loudness -> peak limiter -> fades.
"""
import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

NOISE = {"off": None, "light": "afftdn=nr=6:nf=-40", "medium": "afftdn=nr=12:nf=-40"}
HIGHPASS = "highpass=f=70"
EQ_LIMIT = 6  # dB either way
EQ_BANDS = {  # key -> ffmpeg filter; gentle, wide bands
    "bass": "bass=g={g}:f=150",
    "mid": "equalizer=f=2500:t=o:w=1.2:g={g}",
    "treble": "treble=g={g}:f=7000",
}
COMPRESSION = {"off": None, "gentle": "acompressor=threshold=0.125:ratio=2:attack=20:release=250"}
# Delays stay under 80 ms at low gain, so it is heard as space and not as a repeated letter.
REVERB = {"off": None, "very_light": "aecho=0.9:0.9:30|55:0.06|0.03", "light": "aecho=0.9:0.9:30|55:0.10|0.06"}
LOUDNESS = {"off": None, "-18": -18, "-16": -16}
LIMITER = "alimiter=limit=0.891:level=0:attack=5:release=50"  # ceiling about -1 dBFS, no auto-gain

DEFAULTS = {
    "noise": "off", "highpass": False, "bass": 0, "mid": 0, "treble": 0, "compression": "off",
    "reverb": "off", "loudness": "-16", "trim_start": None, "trim_end": None, "fade_in": 0.0, "fade_out": 0.0,
}

MAX_SECONDS = 60 * 60
TIMEOUT_SECONDS = 900
PREVIEW_SECONDS = 30
SAMPLE_RATE = 44100


class AudioFxError(Exception):
    pass


class Cancelled(Exception):
    pass


def available():
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def normalise(options):
    """Return a complete, validated copy of the options. Unknown or out-of-range values raise."""
    unknown = set(options) - set(DEFAULTS) - {"peak_db"}
    if unknown:
        raise AudioFxError("إعداد غير معروف.")
    o = {**DEFAULTS, **{k: v for k, v in options.items() if k in DEFAULTS}}
    for key, table in (("noise", NOISE), ("compression", COMPRESSION), ("reverb", REVERB), ("loudness", LOUDNESS)):
        o[key] = str(o[key] or "off")
        if o[key] not in table:
            raise AudioFxError("إعداد غير معروف.")
    o["highpass"] = bool(o["highpass"])
    for key in EQ_BANDS:
        o[key] = int(o[key] or 0)
        if abs(o[key]) > EQ_LIMIT:
            raise AudioFxError(f"حدود المعادل من -{EQ_LIMIT} إلى +{EQ_LIMIT} ديسيبل.")
    for key in ("trim_start", "trim_end"):
        o[key] = None if o[key] in (None, "") else float(o[key])
    for key in ("fade_in", "fade_out"):
        o[key] = float(o[key] or 0)
    return o


def tone_filters(o):
    """The filters that change the sound (everything except trim, loudness, limiter and fades)."""
    chain = []
    if o["highpass"]:
        chain.append(HIGHPASS)
    if NOISE[o["noise"]]:
        chain.append(NOISE[o["noise"]])
    chain += [EQ_BANDS[k].format(g=o[k]) for k in EQ_BANDS if o[k]]
    if COMPRESSION[o["compression"]]:
        chain.append(COMPRESSION[o["compression"]])
    if REVERB[o["reverb"]]:
        chain.append(REVERB[o["reverb"]])
    return chain


def _duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise AudioFxError("تعذّر قراءة الملف الصوتي.")


def run_ffmpeg(args, expected_seconds, on_fraction, should_cancel, log_level="error", timeout=TIMEOUT_SECONDS):
    """Run ffmpeg, reporting progress 0..1. Returns its stderr text."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-y", "-v", log_level, "-nostats", "-progress", "pipe:1", *args]
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
        timed_out = threading.Event()

        def _kill():
            timed_out.set()
            proc.kill()

        watchdog = threading.Timer(timeout, _kill)
        watchdog.start()
        try:
            for line in proc.stdout:
                if should_cancel and should_cancel():
                    raise Cancelled
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit() and on_fraction and expected_seconds > 0:
                    on_fraction(min(int(value) / 1_000_000 / expected_seconds, 1.0))
            proc.wait()
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        err.seek(0)
        text = err.read().decode("utf-8", "replace")
    if timed_out.is_set():
        raise AudioFxError("استغرقت المعالجة وقتاً طويلاً.")
    if proc.returncode != 0:
        raise AudioFxError("فشلت معالجة الملف (ffmpeg).")
    return text


def _loudness_filter(target, chain, src, length, on_fraction, should_cancel):
    """Measure first, then apply one steady gain where possible (keeps the recitation's own dynamics)."""
    base = f"loudnorm=I={target}:TP=-1.5:LRA=20"
    log = run_ffmpeg(["-i", str(src), "-vn", "-af", ",".join(chain + [f"{base}:print_format=json"]), "-f", "null", "-"],
               length, on_fraction, should_cancel, log_level="info")
    found = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", log)
    if not found:
        raise AudioFxError("تعذّر قياس مستوى الصوت.")
    m = json.loads(found.group(0))
    values = [m["input_i"], m["input_tp"], m["input_lra"], m["input_thresh"], m["target_offset"]]
    if not all(math.isfinite(float(v)) for v in values):
        return None  # silence: nothing to level
    return (f"{base}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
            f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")


def _peak_db(path):
    out = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True, timeout=300, check=False)
    found = re.search(r"max_volume: (-?[\d.]+) dB", out.stderr)
    return float(found.group(1)) if found else None


def render(source_file, options, excerpt_start=None, on_progress=None, should_cancel=None):
    """Return (mp3_bytes, info) for the edited copy of a file-like object.

    With `excerpt_start` (seconds in the original) only a PREVIEW_SECONDS preview is produced.
    `info` holds `start` (where the result begins in the original) and `peak_db`.
    """
    o = normalise(options)
    if not available():
        raise AudioFxError("ffmpeg غير مثبّت على الخادم.")

    def report(value):
        if on_progress:
            on_progress(int(value))

    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp, "in.mp3"), Path(tmp, "out.mp3")
        with open(src, "wb") as fh:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                fh.write(chunk)
        duration = _duration(src)
        if duration > MAX_SECONDS:
            raise AudioFxError("الملف أطول من ساعة.")
        start = max(o["trim_start"] or 0.0, 0.0)
        end = min(o["trim_end"], duration) if o["trim_end"] is not None else duration
        if start >= end or start >= duration:
            raise AudioFxError("حدود القص غير صحيحة.")
        if o["fade_in"] < 0 or o["fade_out"] < 0 or o["fade_in"] + o["fade_out"] > end - start:
            raise AudioFxError("مدة التلاشي أطول من المقطع.")

        out_start, out_end = start, end
        if excerpt_start is not None:
            out_start = min(max(float(excerpt_start), start), max(end - 1.0, start))
            out_end = min(out_start + PREVIEW_SECONDS, end)

        def cut(a, b):
            # Trimming inside the filter graph is sample-accurate and restarts time at zero for the fades.
            return [f"atrim=start={a:.3f}:end={b:.3f}", "asetpts=PTS-STARTPTS"]

        tone = tone_filters(o)
        report(1)
        loud = None
        if LOUDNESS[o["loudness"]] is not None:
            # Always measured on the whole kept part, so a preview has the same level as the final file.
            loud = _loudness_filter(LOUDNESS[o["loudness"]], cut(start, end) + tone, src, end - start,
                                    lambda f: report(1 + f * 34), should_cancel)

        chain = cut(out_start, out_end) + tone
        if loud:
            chain += [loud, f"aresample={SAMPLE_RATE}"]
        if tone or loud:
            chain.append(LIMITER)
        length = out_end - out_start
        if o["fade_in"] and out_start == start:
            chain.append(f"afade=t=in:st=0:d={o['fade_in']:.3f}")
        if o["fade_out"] and out_end == end:
            chain.append(f"afade=t=out:st={max(length - o['fade_out'], 0):.3f}:d={o['fade_out']:.3f}")

        low = 35 if loud else 1
        run_ffmpeg(["-i", str(src), "-vn", "-af", ",".join(chain), "-c:a", "libmp3lame", "-q:a", "2", str(dst)],
             length, lambda f: report(low + f * (95 - low)), should_cancel)
        if not dst.exists():
            raise AudioFxError("فشلت معالجة الصوت.")
        info = {"start": out_start, "peak_db": _peak_db(dst)}
        report(98)
        return dst.read_bytes(), info


def describe(options):
    """Arabic labels for every setting that is switched on, so the processing is transparent."""
    o = normalise(options)
    parts = []
    if o["trim_start"] is not None or o["trim_end"] is not None:
        end = "النهاية" if o["trim_end"] is None else f"{o['trim_end']:g}"
        parts.append(f"قص {o['trim_start'] or 0:g}–{end} ث")
    if o["highpass"]:
        parts.append("فلتر الهدير المنخفض")
    if o["noise"] != "off":
        parts.append({"light": "إزالة ضوضاء خفيفة", "medium": "إزالة ضوضاء متوسطة"}[o["noise"]])
    names = {"bass": "الترددات المنخفضة", "mid": "الوسطى", "treble": "العالية"}
    parts += [f"{names[k]} {o[k]:+d} dB" for k in EQ_BANDS if o[k]]
    if o["compression"] != "off":
        parts.append("ضغط لطيف")
    if o["reverb"] != "off":
        parts.append({"very_light": "صدى خفيف جداً", "light": "صدى خفيف"}[o["reverb"]])
    if o["loudness"] != "off":
        parts.append(f"ضبط المستوى {o['loudness']} LUFS")
    if o["fade_in"]:
        parts.append(f"تلاشي دخول {o['fade_in']:g} ث")
    if o["fade_out"]:
        parts.append(f"تلاشي خروج {o['fade_out']:g} ث")
    return parts


def changes_something(options):
    return bool(describe(options))


def duration_of_path(path):
    return round(_duration(path), 2)


def is_mp3_audio(fileobj):
    """True when ffprobe finds playable MP3 audio; None when ffprobe is missing and it cannot be checked."""
    if not available():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "probe.mp3")
        with open(path, "wb") as fh:
            for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
                fh.write(chunk)
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-f", "mp3", "-select_streams", "a:0", "-show_entries",
                 "stream=codec_name:format=duration", "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, text=True, timeout=60)
            values = out.stdout.split()
            return out.returncode == 0 and len(values) == 2 and values[0].startswith("mp3") and float(values[1]) > 0
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return False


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
