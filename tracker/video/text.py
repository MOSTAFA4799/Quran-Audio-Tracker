"""Verified Quran text and Arabic shaping.

The text comes only from the pinned `quran-text` release (KFGQPC Hafs) and is drawn with the font that
release ships, shaped by HarfBuzz. It is never typed, normalised or rewritten here: lines break only
at spaces, and a missing glyph is an error instead of silently using another font.
"""
import hashlib
import re
from functools import lru_cache
from pathlib import Path

import freetype
import uharfbuzz as hb
from PIL import Image

from .. import quran

# Pinned contents of quran-text 0.1.0. A different file means a different text: refuse to render.
TEXT_SHA256 = "31186b3ac554ea8d5db1dbc1f67ac5a6d3bd99a62091d04ff73f39be18bf2568"
FONT_SHA256 = "5c47602425fb4190327ab9e1a2e8ed2f53dceaf595d8ccc29ac32b8b209ad398"
CAPTION_FONT = Path(__file__).resolve().parent.parent / "static/tracker/fonts/MSLabArabic-Regular.ttf"

# A run of Arabic-Indic digits reads left to right. With the end-of-ayah sign (U+06DD) kept in the
# same run, the font draws the number inside the ornament, as in the printed mushaf.
_RUNS = re.compile("(\u06dd?[\u0660-\u0669]+)")
_AYAH_END = "\u06dd"
_DIVISION = "\u06de"  # rub al-hizb sign, written before its word


class TextError(Exception):
    pass


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=1)
def mushaf():
    import quran_text_data
    from quran_text import Mushaf

    source = Path(next(iter(quran_text_data.__path__))) / "hafs.json"
    edition = Mushaf.hafs()
    if _sha256(source) != TEXT_SHA256 or _sha256(edition.font.path) != FONT_SHA256:
        raise TextError("ملفات النص القرآني أو الخط لا تطابق الإصدار المعتمد. أعد تثبيت quran-text==0.1.0.")
    return edition


def ayah_text(surah, ayah):
    return mushaf().ayah(surah, ayah).render(marks=True, ayah_marks=True)


def basmala_text():
    """Al-Fatiha 1:1 without its number, from the same verified source."""
    return mushaf().ayah(1, 1).render(marks=True)


def arabic_number(value):
    return "".join(chr(0x0660 + int(d)) for d in str(value))


class Font:
    def __init__(self, path):
        self.hb_face = hb.Face(hb.Blob.from_file_path(str(path)))
        self.hb_font = hb.Font(self.hb_face)
        self.ft = freetype.Face(str(path))
        self.upem = self.hb_face.upem

    def _shape(self, text):
        runs = []
        for part in _RUNS.split(text):
            if not part:
                continue
            buf = hb.Buffer()
            buf.add_str(part)
            buf.direction = "ltr" if _RUNS.fullmatch(part) else "rtl"
            buf.script, buf.language = "Arab", "ar"
            hb.shape(self.hb_font, buf)
            if any(info.codepoint == 0 for info in buf.glyph_infos):
                raise TextError("الخط لا يحتوي على أحد رموز النص، فلن يُرسم بخط بديل.")
            runs.append((buf.glyph_infos, buf.glyph_positions))
        return runs

    def width(self, text, size):
        return sum(p.x_advance for _, positions in self._shape(text) for p in positions) * size / self.upem

    def draw(self, mask, text, size, x_left, baseline):
        """Paint one right-to-left line into an 'L' image."""
        scale = size / self.upem
        self.ft.set_pixel_sizes(0, size)
        x = x_left + self.width(text, size)
        for infos, positions in self._shape(text):  # first logical run sits at the right
            x -= sum(p.x_advance for p in positions) * scale
            _paint(mask, self.ft, infos, positions, scale, x, baseline)


TRANSLATION_FONT = Path(__file__).resolve().parent / "NotoSans-Regular.ttf"
_SALAWAT = "\ufdfa"  # the one sign in these translations that the Latin font lacks


class LatinFont:
    """Left-to-right lines of a translation. Never used for Quran text."""

    def __init__(self):
        self.faces = {False: self._face(TRANSLATION_FONT), True: self._face(CAPTION_FONT)}

    @staticmethod
    def _face(path):
        face = hb.Face(hb.Blob.from_file_path(str(path)))
        return hb.Font(face), freetype.Face(str(path)), face.upem

    def _shape(self, line):
        for part in re.split(f"({_SALAWAT})", line):
            if not part:
                continue
            arabic = part == _SALAWAT
            font, ft, upem = self.faces[arabic]
            buf = hb.Buffer()
            buf.add_str(part)
            buf.direction = "rtl" if arabic else "ltr"
            buf.script, buf.language = ("Arab", "ar") if arabic else ("Latn", "en")
            hb.shape(font, buf)
            if any(info.codepoint == 0 for info in buf.glyph_infos):
                raise TextError("خط الترجمة لا يحتوي على أحد الرموز، فلن يُرسم بخط بديل.")
            yield ft, upem, buf.glyph_infos, buf.glyph_positions

    def width(self, line, size):
        return sum(p.x_advance * size / upem for _, upem, _, positions in self._shape(line) for p in positions)

    def draw(self, mask, line, size, x_left, baseline):
        pen = x_left
        for ft, upem, infos, positions in self._shape(line):
            ft.set_pixel_sizes(0, size)
            pen = _paint(mask, ft, infos, positions, size / upem, pen, baseline)

    def wrap(self, paragraph, size, max_width):
        lines, current = [], ""
        for word in paragraph.split():
            candidate = f"{current} {word}" if current else word
            if current and self.width(candidate, size) > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        return lines + [current] if current else lines


def _paint(mask, ft, infos, positions, scale, pen, baseline):
    """Rasterise one shaped run from `pen` rightwards and return where it ends."""
    for info, pos in zip(infos, positions):
        ft.load_glyph(info.codepoint, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_NO_HINTING)
        slot = ft.glyph
        bitmap = slot.bitmap
        if bitmap.width and bitmap.rows:
            glyph = Image.frombytes("L", (bitmap.width, bitmap.rows), bytes(bitmap.buffer), "raw", "L", bitmap.pitch)
            at = (round(pen + pos.x_offset * scale) + slot.bitmap_left,
                  round(baseline - pos.y_offset * scale) - slot.bitmap_top)
            mask.paste(255, at, glyph)
        pen += pos.x_advance * scale
    return pen


def quran_font():
    # A new object per caller: FreeType faces keep state and must not be shared between threads.
    return Font(mushaf().font.path)


def caption_font():
    return Font(CAPTION_FONT)


def tokens(text):
    """Split at spaces, keeping the ayah-end sign with the word before it and the division sign with the next."""
    words = []
    for word in text.split(" "):
        if words and (word.startswith(_AYAH_END) or words[-1] == _DIVISION):
            words[-1] += " " + word
        else:
            words.append(word)
    return words


def wrap(font, text, size, max_width):
    """Break into lines at spaces only. Joining the lines with a space gives back `text` exactly."""
    lines, current = [], ""
    for token in tokens(text):
        candidate = f"{current} {token}" if current else token
        if current and font.width(candidate, size) > max_width:
            lines.append(current)
            current = token
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def surah_name(number):
    return quran.get_surah(number).name_ar
