"""Add the researched narrator biographies. Never overwrites anything already written."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand

from tracker.models import Narrator

DATA = Path(__file__).resolve().parents[2] / "data" / "narrators.json"


class Command(BaseCommand):
    help = "Load narrator biographies as unpublished drafts, filling only empty fields."

    def handle(self, *args, **options):
        created = filled = 0
        for row in json.loads(DATA.read_text(encoding="utf-8")):
            values = {
                "full_name": row["full_name"][:250], "born": row["born"], "died": row["died"], "bio": row["bio"],
                "battles": "\n".join(row["battles"]), "battles_note": row["battles_note"],
                "hadith_count": row["hadith_count"], "hadith_count_note": row["hadith_count_note"],
                "sources": "\n".join(f'{s["title"]} {s["url"]}' for s in row["sources"])[:5000],
            }
            narrator, new = Narrator.objects.get_or_create(name=row["name"], defaults=values)
            if new:
                created += 1
                continue
            empty = [k for k, v in values.items() if getattr(narrator, k) in ("", None) and v not in ("", None)]
            for key in empty:
                setattr(narrator, key, values[key])
            if empty:
                narrator.save()
                filled += 1
        self.stdout.write(f"added {created}, completed {filled}")
