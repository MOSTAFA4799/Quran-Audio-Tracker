"""Static hadith collections (Forty Hadith of an-Nawawi, Forty Hadith Qudsi) and the daily pick."""
import json
from datetime import date
from functools import lru_cache
from pathlib import Path

KINDS = {"nabawi": "حديث نبوي", "qudsi": "حديث قدسي"}


@lru_cache(maxsize=1)
def _load():
    return json.loads((Path(__file__).parent / "data" / "hadith.json").read_text(encoding="utf-8"))


def collection(kind):
    if kind not in KINDS:
        raise KeyError(kind)
    return _load()[kind]


def get(kind, number):
    items = collection(kind)["items"]
    if not 1 <= number <= len(items):
        raise KeyError(number)
    c = collection(kind)
    return {"kind": kind, "kind_ar": KINDS[kind], "n": number, "total": len(items),
            "text": items[number - 1]["text"], "collection": c["title"]}


def of_the_day(day: date):
    """Alternates nabawi and qudsi by day and walks each collection in order, repeating when finished."""
    ordinal = day.toordinal()
    kind = "nabawi" if ordinal % 2 == 0 else "qudsi"
    size = len(collection(kind)["items"])
    return get(kind, (ordinal // 2) % size + 1)
