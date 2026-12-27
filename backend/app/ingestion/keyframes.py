"""Choose the frames of a video that are worth describing."""

from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageStat

from app.ingestion.media import PROXY_FPS

EVERY_MS = 30_000  # in a long scene, look again this often
GRID = (64, 36)
CHANGED = 16  # of 255, more than compression noise
SAME_SHARE = 0.01  # of the grid. Slides that differ in one line change 2.6% or more.
BLANK = 4  # brightness hardly varies, such as in a fade to black


def look(image: Image.Image) -> bytes:
    """A small grey copy. The usual perceptual hashes see all white slides as the same."""
    return image.convert("L").resize(GRID, Image.Resampling.BOX).tobytes()


def is_alike(one: bytes, other: bytes) -> bool:
    changed = sum(abs(a - b) > CHANGED for a, b in zip(one, other, strict=True))
    return changed <= SAME_SHARE * len(one)


def is_blank(image: Image.Image) -> bool:
    return float(ImageStat.Stat(image.convert("L")).stddev[0]) < BLANK


def find_scenes(proxy: Path) -> tuple[list[int], int]:
    """Return where new scenes start, without the first, and the length. Both in ms."""
    from scenedetect import AdaptiveDetector, detect

    # Two slides differ by a few words, so little changes. The adaptive detector compares
    # with the frames around it, which lets a low limit work without splitting on motion.
    detector = AdaptiveDetector(min_scene_len=PROXY_FPS, min_content_val=0.5, luma_only=True)
    scenes = detect(str(proxy), detector, start_in_scene=True)
    starts = [round(start.seconds * 1000) for start, _ in scenes]
    return starts[1:], round(scenes[-1][1].seconds * 1000) if scenes else 0


def candidate_times(cuts: list[int], duration_ms: int) -> list[int]:
    """The middle of each scene, or of each 30 seconds of a long one."""
    times: list[int] = []
    edges = [0, *cuts, duration_ms]
    for start, end in pairwise(edges):
        parts = max(1, -(-(end - start) // EVERY_MS))
        times += [start + (end - start) * (2 * part + 1) // (2 * parts) for part in range(parts)]
    return times


def group_alike(proxy: Path, times: list[int]) -> list[tuple[int, int]]:
    """Return (time, group) for each frame. Frames that look alike share a group."""
    groups: list[bytes] = []
    found: list[tuple[int, int]] = []
    for time, image in _frames(proxy, times):
        if is_blank(image):
            continue
        seen = look(image)
        group = next((n for n, other in enumerate(groups) if is_alike(seen, other)), len(groups))
        if group == len(groups):
            groups.append(seen)
        found.append((time, group))
    return found


def spread(count: int, limit: int) -> list[int]:
    """Pick at most this many of count positions, spread evenly."""
    if count <= limit:
        return list(range(count))
    return [(2 * n + 1) * count // (2 * limit) for n in range(limit)]


def _frames(proxy: Path, times: list[int]) -> Iterator[tuple[int, Image.Image]]:
    """Read the frames in one pass, because seeking in a video is slow and imprecise."""
    import cv2

    wanted = {time * PROXY_FPS // 1000: time for time in times}
    video = cv2.VideoCapture(str(proxy))
    try:
        for index in range(max(wanted, default=-1) + 1):
            if not video.grab():
                return
            if index in wanted:
                ok, pixels = video.retrieve()
                if ok:
                    yield wanted[index], Image.fromarray(pixels[:, :, ::-1])
    finally:
        video.release()
