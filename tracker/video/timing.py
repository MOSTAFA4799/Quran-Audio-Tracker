"""When each ayah appears. No verified timing data exists for personal recordings, so the start times
are either a clearly labelled estimate or the ones the owner sets by listening.
"""
import math
import unicodedata

TITLE_LIMIT = 0.3  # a shorter gap before the first ayah is not worth a title card


def letters(text):
    return sum(1 for ch in text if unicodedata.category(ch) == "Lo")


def approximate(duration, weights):
    """Split the duration in proportion to each segment's letter count. An estimate, not synchronisation."""
    weights = [max(w, 1) + 4 for w in weights]  # a little extra for the pause after each ayah
    total, elapsed, starts = sum(weights), 0, []
    for w in weights:
        starts.append(round(duration * elapsed / total, 2))
        elapsed += w
    return starts


def problem(starts, count, duration):
    """An Arabic description of what is wrong with the start times, or None."""
    if len(starts) != count:
        return "عدد الأوقات لا يطابق عدد المقاطع. أعد التقسيم."
    if not all(math.isfinite(s) for s in starts):
        return "اكتب وقتاً بالثواني لكل آية."
    if starts and starts[0] < 0:
        return "الوقت لا يكون سالباً."
    if any(b - a < 0.2 for a, b in zip(starts, starts[1:])):
        return "كل وقت يجب أن يأتي بعد الذي قبله."
    if starts and starts[-1] > duration - 0.2:
        return "آخر وقت يجب أن يكون قبل نهاية الصوت."
    return None


def schedule(starts, duration, card_weights):
    """[(begin, end, segment_index, card_index)] covering the whole audio; segment None is the title card.

    `card_weights` lists, per segment, the letter count of each of its cards. An ayah that needs
    several cards shares its time between them in proportion (an estimate within the ayah).
    """
    out = []
    if starts and starts[0] > TITLE_LIMIT:
        out.append((0.0, starts[0], None, 0))
    for i, (begin, weights) in enumerate(zip(starts, card_weights)):
        if i == 0 and not out:
            begin = 0.0
        end = starts[i + 1] if i + 1 < len(starts) else duration
        total, at = sum(weights) or 1, begin
        for j, w in enumerate(weights):
            stop = end if j == len(weights) - 1 else at + (end - begin) * w / total
            out.append((at, stop, i, j))
            at = stop
    return out
