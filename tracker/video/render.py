"""Compose preview frames and export the video. Background and text are separate layers."""
import tempfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from .. import audiofx
from . import backgrounds, text, timing

SIZES = {"landscape": (1920, 1080), "portrait": (1080, 1920)}
FPS = 25
FADE_LEVELS = 3  # alpha steps, two frames each
MOTION_ZOOM = 1.06
MAX_VIDEO_SECONDS = 30 * 60
TIMEOUT_SECONDS = 3600

THEMES = {
    "dawn": ("الفجر والسحاب", "#ffffff", 30),
    "golden": ("ضوء الذهب", "#fff8e8", 35),
    "mountains": ("الجبال والضباب", "#ffffff", 40),
    "ocean": ("البحر الهادئ", "#ffffff", 30),
    "night": ("سماء الليل", "#f7eed9", 10),
    "forest": ("الغابة", "#ffffff", 40),
    "geometric": ("زخرفة هندسية", "#f7eed9", 0),
}


@dataclass(frozen=True)
class Style:
    theme: str = "dawn"
    orientation: str = "landscape"
    font_scale: int = 100  # percent
    align: str = "center"
    position: str = "center"
    color: str = "#ffffff"
    scrim: int = 30  # percent the background is dimmed
    show_reference: bool = True
    motion: bool = True
    background_path: object = ""  # an uploaded picture (path or file object), instead of the theme drawing
    translation: object = None  # a snapshot from translation.fetch, or None

    @property
    def size(self):
        return SIZES[self.orientation]

    @property
    def font_size(self):
        base = 92 if self.orientation == "landscape" else 84
        return round(base * self.font_scale / 100)

    @property
    def line_height(self):
        return round(self.font_size * 1.95)

    @property
    def max_lines(self):
        cap = 3 if self.orientation == "landscape" else 5
        if self.translation:
            cap -= 1  # leave room for the translation under the verse
        return max(1, min(cap, int(self.size[1] * 0.6 // self.line_height)))

    @property
    def max_width(self):
        return round(self.size[0] * 0.84)


def replace_background(style, source):
    return replace(style, background_path=source)


@dataclass(frozen=True)
class Segment:
    """The basmala or one ayah, broken into cards of lines."""

    ayah: int  # 0 for the basmala
    cards: tuple

    @property
    def weights(self):
        return [sum(timing.letters(line) for line in card) for card in self.cards]

    @property
    def weight(self):
        return sum(self.weights)


@lru_cache(maxsize=24)
def _segments(surah, start, end, basmala, font_size, max_width, max_lines):
    font = text.quran_font()
    sources = ([(0, text.basmala_text())] if basmala else []) + [(a, text.ayah_text(surah, a)) for a in range(start, end + 1)]
    segments = []
    for ayah, source in sources:
        lines = text.wrap(font, source, font_size, max_width)
        segments.append(Segment(ayah, tuple(tuple(lines[i:i + max_lines]) for i in range(0, len(lines), max_lines))))
    return tuple(segments)


def build_segments(surah, start, end, basmala, style):
    return _segments(surah, start, end, basmala, style.font_size, style.max_width, style.max_lines)


def _rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def _is_light(value):
    r, g, b = _rgb(value)
    return 0.299 * r + 0.587 * g + 0.114 * b > 128


def base_image(style, size=None):
    """Background with the dimming that keeps the text readable. No text."""
    size = size or style.size
    if style.background_path:
        with Image.open(style.background_path) as img:
            picture = ImageOps.fit(img.convert("RGB"), size, Image.LANCZOS)
    else:
        picture = backgrounds.draw(style.theme, size)
    veil = (0, 0, 0) if _is_light(style.color) else (255, 255, 255)
    return Image.blend(picture, Image.new("RGB", size, veil), style.scrim / 100)


def _lines_layer(size, style, rows):
    """rows: [(font, text, pixel_size, baseline_y, align)] -> transparent layer with a soft shadow."""
    w, h = size
    mask = Image.new("L", size, 0)
    margin = round(w * 0.08)
    for font, line, px, baseline, align in rows:
        width = font.width(line, px)
        x = {"center": (w - width) / 2, "right": w - margin - width, "left": margin}[align]
        font.draw(mask, line, px, x, baseline)
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    small = mask.resize((w // 4, h // 4), Image.BILINEAR).filter(ImageFilter.GaussianBlur(3))
    shade = (0, 0, 0) if _is_light(style.color) else (255, 255, 255)
    shadow = Image.new("RGBA", size, shade + (0,))
    shadow.putalpha(small.resize(size, Image.BILINEAR).point(lambda v: min(int(v * 1.3), 170)))
    layer.alpha_composite(shadow)
    ink = Image.new("RGBA", size, _rgb(style.color) + (0,))
    ink.putalpha(mask)
    layer.alpha_composite(ink)
    return layer


def _translation_lines(style, font, paragraph, height_left):
    """The whole ayah's translation at the largest size that fits; it is never cut."""
    for px in range(38, 21, -2):
        lines = font.wrap(paragraph, px, style.max_width)
        if len(lines) * round(px * 1.45) <= height_left:
            return lines, px
    raise text.TextError("الترجمة أطول من المساحة المتاحة. صغّر خط الآيات أو اختر «بدون ترجمة».")


def card_layer(style, surah, segment, card_index):
    quran_font, caption = text.quran_font(), text.caption_font()
    w, h = style.size
    lines, px, lh = segment.cards[card_index], style.font_size, style.line_height
    block = lh * len(lines)
    ref_px = round(px * 0.45)

    # An ayah split over several cards keeps its full translation on each of them: the translation's
    # words cannot be matched to the Arabic line breaks.
    translated, small, paragraph = [], 24, ""
    if style.translation:
        paragraph = style.translation["ayahs"].get(str(segment.ayah))
        if style.translation["surah"] != surah or not paragraph:  # never put one verse's meaning under another
            raise text.TextError("الترجمة المحفوظة لا تطابق الآيات. اختر «بدون ترجمة» واحفظ، ثم اخترها من جديد.")
    if paragraph:
        latin = text.LatinFont()
        room = h * 0.9 - block - (ref_px * 2.2 if style.show_reference else 0) - small * 3
        translated, t_px = _translation_lines(style, latin, paragraph, room)
        t_lh = round(t_px * 1.45)
    extra = t_lh * len(translated) + small * 3 if translated else 0
    total = block + extra + (ref_px * 2.2 if style.show_reference and translated else 0)

    if style.position == "top":
        top = h * (0.05 if translated else 0.12)
    elif style.position == "bottom":
        floor = 0.95 if translated else (0.82 if style.orientation == "portrait" else 0.86)
        top = h * floor - total
    else:
        top = (h - total) / 2
    rows = [(quran_font, line, px, round(top + lh * i + lh * 0.66), style.align) for i, line in enumerate(lines)]
    y = top + block
    if translated:
        rows += [(latin, line, t_px, round(y + t_lh * (i + 0.8)), style.align) for i, line in enumerate(translated)]
        y += t_lh * len(translated)
        note = f"Translation of the meanings · {style.translation['name']} · QuranEnc.com v{style.translation['version']}"
        rows.append((latin, note, small, round(y + small * 1.7), style.align))
        y += small * 2.4
    if style.show_reference:
        label = f"سورة {text.surah_name(surah)}"
        if segment.ayah:
            label += f"   الآية {text.arabic_number(segment.ayah)}"
        rows.append((caption, label, ref_px, round(y + ref_px * 1.8), style.align))
    return _lines_layer(style.size, style, rows)


def title_layer(style, surah, start, end):
    caption = text.caption_font()
    w, h = style.size
    px = round(style.font_size * 1.1)
    ayahs = (f"الآية {text.arabic_number(start)}" if start == end
             else f"الآيات {text.arabic_number(start)} إلى {text.arabic_number(end)}")
    rows = [(caption, f"سورة {text.surah_name(surah)}", px, round(h * 0.48), "center"),
            (caption, ayahs, round(px * 0.5), round(h * 0.48 + px * 1.2), "center")]
    return _lines_layer(style.size, style, rows)


def preview_frame(style, surah, start, end, segments, segment_index, card_index, width=960):
    """Exactly what the exported video shows (before motion), scaled down."""
    frame = base_image(style).convert("RGBA")
    if segment_index is None:
        frame.alpha_composite(title_layer(style, surah, start, end))
    else:
        frame.alpha_composite(card_layer(style, surah, segments[segment_index], card_index))
    w, h = style.size
    scale = width / max(w, h)
    return frame.convert("RGB").resize((round(w * scale), round(h * scale)), Image.LANCZOS)


def _even(value):
    return int(value) // 2 * 2


def export(style, surah, start, end, segments, starts, audio_path, out_path, duration,
           on_progress=None, should_cancel=None):
    """Write an H.264/AAC MP4. The video lasts exactly as long as the audio."""
    if duration > MAX_VIDEO_SECONDS:
        raise audiofx.AudioFxError("مدة الفيديو أطول من 30 دقيقة.")
    wrong = timing.problem(starts, len(segments), duration)
    if wrong:
        raise audiofx.AudioFxError(wrong)

    def report(value):
        if on_progress:
            on_progress(int(value))

    def check():
        if should_cancel and should_cancel():
            raise audiofx.Cancelled

    w, h = style.size
    plan = timing.schedule(starts, duration, [s.weights for s in segments])
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        big = (_even(w * MOTION_ZOOM), _even(h * MOTION_ZOOM)) if style.motion else (w, h)
        base_image(style, big).save(tmp / "base.png", compress_level=1)
        Image.new("RGBA", (w, h), (0, 0, 0, 0)).save(tmp / "blank.png", compress_level=1)

        entries = []  # (file name, frames)
        for n, (begin, stop, seg, card) in enumerate(plan):
            check()
            # Cumulative frame numbers, so rounding never drifts away from the audio.
            frames = round(stop * FPS) - round(begin * FPS)
            if frames <= 0:
                continue
            layer = title_layer(style, surah, start, end) if seg is None else card_layer(style, surah, segments[seg], card)
            name = f"c{n:04d}.png"
            layer.save(tmp / name, compress_level=1)
            fade = FADE_LEVELS if frames >= FADE_LEVELS * 6 else 0
            steps = []
            for level in range(1, fade + 1):
                faded = layer.copy()
                faded.putalpha(layer.getchannel("A").point(lambda v, k=level: v * k // (FADE_LEVELS + 1)))
                steps.append(f"c{n:04d}_{level}.png")
                faded.save(tmp / steps[-1], compress_level=1)
            entries += [(s, 2) for s in steps]
            entries.append((name, frames - 4 * fade))
            entries += [(s, 2) for s in reversed(steps)]
            report(1 + 24 * (n + 1) / len(plan))

        listing = "".join(f"file '{name}'\nduration {frames / FPS:.3f}\n" for name, frames in entries)
        (tmp / "cards.txt").write_text(listing + "file 'blank.png'\n", encoding="utf-8")

        graph = "[0:v]format=rgb24,loop=loop=-1:size=1:start=0,setpts=N/(%d*TB)" % FPS
        if style.motion:
            graph += f",crop={w}:{h}:x='(in_w-out_w)*t/{duration:.3f}':y='(in_h-out_h)*(1-t/{duration:.3f})'"
        graph += f"[bg];[1:v]fps={FPS},format=rgba[tx];[bg][tx]overlay=0:0:format=auto,format=yuv420p[v]"
        args = ["-framerate", str(FPS), "-i", str(tmp / "base.png"),
                "-f", "concat", "-safe", "0", "-i", str(tmp / "cards.txt"),
                "-i", str(audio_path),
                "-filter_complex", graph, "-map", "[v]", "-map", "2:a",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out_path)]
        audiofx.run_ffmpeg(args, duration, lambda f: report(25 + f * 72), should_cancel, timeout=TIMEOUT_SECONDS)
    report(98)
