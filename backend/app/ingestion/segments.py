"""Cut a recording into pieces that can be searched and cited."""

from app.ingestion.media import Line

MIN_MS = 30_000
MAX_MS = 60_000
TAIL_MS = 10_000  # a shorter rest is joined to the last piece
_SENTENCE_ENDS = (".", "?", "!", "\u2026", "\u3002", "\uff1f", "\uff01")


def cut_segments(
    lines: list[Line], scene_cuts: list[int], duration_ms: int
) -> list[tuple[int, int]]:
    """Cut every 30 to 60 seconds.

    The best place is a new scene while nobody speaks, then the end of a sentence, then
    any pause between lines. A cut in the middle of speech is the last resort.
    """
    segments: list[tuple[int, int]] = []
    start = 0
    while duration_ms - start > MAX_MS + TAIL_MS:
        low, high = start + MIN_MS, start + MAX_MS
        near = [line for line in lines if line.end_ms > low and line.start_ms < high]

        def is_quiet(time: int, spoken: list[Line] = near) -> bool:
            return not any(line.start_ms < time < line.end_ms for line in spoken)

        ends = [line for line in near if line.end_ms <= high and is_quiet(line.end_ms)]
        options = [
            [cut for cut in scene_cuts if low <= cut <= high and is_quiet(cut)],
            [line.end_ms for line in ends if line.text.endswith(_SENTENCE_ENDS)],
            [line.end_ms for line in ends],
            [high],
        ]
        cut = max(next(option for option in options if option))
        segments.append((start, cut))
        start = cut
    if duration_ms > start:
        segments.append((start, duration_ms))
    return segments


def lines_in(lines: list[Line], start_ms: int, end_ms: int) -> list[Line]:
    """Each line belongs to the piece that holds its middle, so none is lost or repeated."""
    return [line for line in lines if start_ms <= (line.start_ms + line.end_ms) // 2 < end_ms]


def clock(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"
