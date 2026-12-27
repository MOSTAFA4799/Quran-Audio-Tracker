"""Build tracker/data/hadith.json from fawazahmed0/hadith-api (Unlicense).

Usage: python tools/build_hadith_data.py ara-nawawi.json ara-qudsi.json
Texts are copied exactly as in the source (no normalisation, no editing).
"""
import json
import sys
from pathlib import Path

nawawi = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["hadiths"]
qudsi = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))["hadiths"]


def items(rows):
    return [{"n": r["hadithnumber"], "text": r["text"]} for r in rows if r["hadithnumber"] >= 1]


data = {
    "nabawi": {"title": "الأربعون النووية", "source": "hadith-api (ara-nawawi)", "items": items(nawawi)},
    "qudsi": {"title": "الأربعون القدسية", "source": "hadith-api (ara-qudsi)", "items": items(qudsi)},
}
assert [i["n"] for i in data["nabawi"]["items"]] == list(range(1, 43))
assert [i["n"] for i in data["qudsi"]["items"]] == list(range(1, 41))
out = Path(__file__).resolve().parent.parent / "tracker" / "data" / "hadith.json"
out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
print("wrote", out, out.stat().st_size, "bytes")
