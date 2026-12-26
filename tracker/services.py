"""Coverage maths: which ayahs the user has recorded, by surah, juz and hizb."""
from dataclasses import dataclass

from . import quran
from .models import Recording


@dataclass
class Progress:
    done: int
    total: int

    @property
    def percent(self):
        return round(100 * self.done / self.total) if self.total else 0

    @property
    def complete(self):
        return self.total > 0 and self.done == self.total


class Coverage:
    """Union of the user's recorded ranges as a bitmap over the 6236 ayahs."""

    def __init__(self, user):
        self.bits = bytearray(quran.TOTAL_AYAHS)
        self.counts = {}
        rows = Recording.objects.filter(owner=user).values_list("surah", "start_ayah", "end_ayah")
        for surah, start, end in rows:
            lo, hi = quran.global_range(surah, start, end)
            self.bits[lo:hi] = b"\x01" * (hi - lo)
            self.counts[surah] = self.counts.get(surah, 0) + 1

    def surah_bits(self, surah_number):
        s = quran.get_surah(surah_number)
        return self.bits[s.first : s.first + s.count]

    def surah(self, surah_number):
        bits = self.surah_bits(surah_number)
        return Progress(sum(bits), len(bits))

    def overall(self):
        return Progress(sum(self.bits), quran.TOTAL_AYAHS)

    def unit(self, kind, number):
        done = total = 0
        for surah, a, b in quran.unit_slices(kind, number):
            bits = self.surah_bits(surah)[a - 1 : b]
            done += sum(bits)
            total += len(bits)
        return Progress(done, total)

    def gaps(self, surah_number):
        """Uncovered ayah ranges of a surah as [(from, to), ...] (1-based)."""
        out, start = [], None
        bits = self.surah_bits(surah_number)
        for i, bit in enumerate(bits, 1):
            if not bit and start is None:
                start = i
            if bit and start is not None:
                out.append((start, i - 1))
                start = None
        if start is not None:
            out.append((start, len(bits)))
        return out
