"""Optional translations of the meanings, taken unaltered from QuranEnc.com.

Only the listed translations are offered. The text is fetched when the owner picks one, and kept with
the video project together with its title and version. Nothing is translated or rewritten here.
"""
import json
import re
import urllib.request

from django.core.cache import cache

API = "https://quranenc.com/api/v1"
CHOICES = {"english_saheeh": "English · Saheeh International", "english_rwwad": "English · Rowwad Translation Center"}
NAMES = {"english_saheeh": "Saheeh International", "english_rwwad": "Rowwad Translation Center"}
CACHE_SECONDS = 24 * 3600
# Footnote numbers like "[98]". The API's flag for leaving them out does not work on every route,
# and they would point at footnotes the video does not show. Bracketed words are part of the text.
_FOOTNOTE_MARK = re.compile(r"\[\d+\]")


class TranslationError(Exception):
    pass


def _get(path):
    cached = cache.get(f"quranenc:{path}")
    if cached is not None:
        return cached
    request = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": "quran-tracker"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
    except (OSError, ValueError) as exc:
        raise TranslationError("تعذّر جلب الترجمة من QuranEnc. حاول لاحقاً أو اختر «بدون ترجمة».") from exc
    cache.set(f"quranenc:{path}", data, CACHE_SECONDS)
    return data


def fetch(key, surah, start, end, basmala):
    """{"key", "name", "version", "ayahs": {"<ayah>": text}}; ayah "0" is the basmala (Al-Fatiha 1)."""
    if key not in CHOICES:
        raise TranslationError("ترجمة غير معروفة.")
    bad = TranslationError("رد QuranEnc غير مكتمل، فلم تُحفظ الترجمة.")
    try:
        meta = next(t for t in _get("translations/list/en")["translations"] if t["key"] == key)
        sura = _get(f"translation/sura/{key}/{int(surah)}?without_footnotes_symbols=1")["result"]
        rows = {int(r["aya"]): r["translation"] for r in sura if int(r["sura"]) == surah}
        ayahs = {str(a): rows[a] for a in range(start, end + 1)}
        if basmala:
            first = _get(f"translation/aya/{key}/1/1?without_footnotes_symbols=1")["result"]
            ayahs["0"] = first["translation"]
        version = str(meta["version"])
    except (KeyError, TypeError, ValueError, StopIteration) as exc:
        raise bad from exc
    if not all(isinstance(v, str) and v.strip() for v in ayahs.values()):
        raise bad
    ayahs = {a: _FOOTNOTE_MARK.sub("", v) for a, v in ayahs.items()}
    return {"key": key, "name": NAMES[key], "version": version, "surah": surah, "ayahs": ayahs}
