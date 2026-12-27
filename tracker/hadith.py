"""Daily hadith pick from the hadith the owner has written and published."""
from datetime import date

from .models import Hadith

KINDS = {"nabawi": "حديث نبوي", "qudsi": "حديث قدسي"}


def published(kind=None):
    qs = Hadith.objects.filter(is_published=True).select_related("narrator")
    return qs.filter(kind=kind) if kind else qs


def of_the_day(day: date):
    """Alternate nabawi and qudsi by day among published entries; use the other kind if one is empty."""
    ordinal = day.toordinal()
    order = ["nabawi", "qudsi"] if ordinal % 2 == 0 else ["qudsi", "nabawi"]
    for kind in order:
        items = list(published(kind).order_by("number"))
        if items:
            both = all(published(k).exists() for k in KINDS)
            idx = (ordinal // 2) % len(items) if both else ordinal % len(items)
            return items[idx]
    return None
