"""Build tracker/data/quran_meta.json from the quran-text Hafs dataset.

Usage: python tools/build_quran_data.py path/to/hafs.json
Source: https://github.com/quran-ws/quran-text (data/mushaf/hafs.json), CC BY 4.0.
Only structure is stored (surah names, ayah counts, page/juz/hizb per ayah).
No Quran text is stored in this project.
"""
import json
import sys
from bisect import bisect_right
from pathlib import Path

src = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
page_starts, juz_starts, hizb_starts = src["page_starts"], src["juz_starts"], src["hizb_starts"]
surahs = [
    {"n": s["number"], "ar": s["name_ar"], "en": s["name_en"], "count": s["ayah_count"],
     "first": s["first_ayah"], "rev": s["revelation"]}
    for s in src["surahs"]
]
ayahs = [
    [bisect_right(page_starts, w), bisect_right(juz_starts, w), bisect_right(hizb_starts, w)]
    for w in src["ayah_starts"]
]
assert len(ayahs) == 6236 and sum(s["count"] for s in surahs) == 6236
out = Path(__file__).resolve().parent.parent / "tracker" / "data" / "quran_meta.json"
out.write_text(json.dumps({"surahs": surahs, "ayahs": ayahs}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
print("wrote", out, out.stat().st_size, "bytes")
