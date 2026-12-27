"""Run ffmpeg and ffprobe on uploaded media, which may be crafted to do harm.

The input format is always forced to the one detected from the file's content. Otherwise
a playlist dressed up as a video could make ffmpeg read other files on this computer: the
protocol whitelist has to allow "file", because the upload itself is one.
"""

import json
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from app.ingestion.detect import ValidationFailed
from app.ingestion.images import MAX_PIXELS, MAX_SIDE

logger = logging.getLogger(__name__)

_FORMATS = {
    "mp4": "mov",
    "mov": "mov",
    "m4a": "mov",
    "mkv": "matroska",
    "webm": "matroska",
    "mp3": "mp3",
    "wav": "wav",
    "flac": "flac",
    "ogg": "ogg",
}
MEDIA_TYPES = frozenset(_FORMATS)
SAMPLE_RATE = 16_000
PROXY_FPS = 5
_TEXT_SUBTITLES = frozenset({"subrip", "srt", "mov_text", "webvtt", "ass", "ssa", "text"})
_CUE = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3}) --> (\d+):(\d\d):(\d\d)[,.](\d{3})")
_TAG = re.compile(r"<[^>]*>|\{\\[^}]*\}")


class Line(BaseModel):
    """Something that was said, or a subtitle."""

    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class MediaInfo:
    duration_ms: int | None  # recordings made in a browser often don't say
    has_audio: bool
    has_video: bool
    subtitles: int | None  # number of the first text subtitle track


class MediaTools:
    def __init__(self, ffmpeg: str, ffprobe: str, timeout: float, max_minutes: int) -> None:
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe
        self._timeout = timeout
        self._max_minutes = max_minutes

    def probe(self, path: Path, kind: str) -> MediaInfo:
        output = self._run(
            [
                *(self._ffprobe, "-v", "error"),
                *("-show_entries", "format=duration"),
                *("-show_entries", "stream=codec_type,codec_name,width,height"),
                *("-show_entries", "stream_disposition=attached_pic"),
                *("-of", "json"),
                *_input(path, _FORMATS[kind]),
            ]
        )
        found = json.loads(output)
        streams = found.get("streams", [])
        # Cover art in a music file counts as a video stream, but isn't a video.
        video = [
            item
            for item in streams
            if item.get("codec_type") == "video"
            and not item.get("disposition", {}).get("attached_pic")
        ]
        if any(item.get("width", 0) * item.get("height", 0) > MAX_PIXELS for item in video):
            raise ValidationFailed("video_too_large", "The video's picture is too large.")
        subtitles = [item for item in streams if item.get("codec_type") == "subtitle"]
        duration = found.get("format", {}).get("duration")
        info = MediaInfo(
            duration_ms=int(float(duration) * 1000) if duration else None,
            has_audio=any(item.get("codec_type") == "audio" for item in streams),
            has_video=bool(video),
            subtitles=next(
                (n for n, s in enumerate(subtitles) if s.get("codec_name") in _TEXT_SUBTITLES),
                None,
            ),
        )
        if not info.has_audio and not info.has_video:
            raise ValidationFailed("no_media", "The file has no sound or video in it.")
        if info.duration_ms:
            self.check_duration(info.duration_ms)
        return info

    def check_duration(self, duration_ms: int) -> None:
        if duration_ms > self._max_minutes * 60_000:
            raise ValidationFailed(
                "media_too_long",
                f"The recording is longer than the limit of {self._max_minutes} minutes.",
            )

    def extract_audio(self, path: Path, kind: str, target: Path) -> None:
        """Write the first audio track as 16 kHz mono WAV, for the speech model."""
        output = ("-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le")
        self._convert(path, _FORMATS[kind], [*output, "-f", "wav"], target)

    def make_proxy(self, path: Path, kind: str, target: Path) -> None:
        """Write a small copy with a steady frame rate. Only this is given to OpenCV."""
        filters = f"fps={PROXY_FPS},scale=-2:'min(360,ih)',format=yuv420p"
        output = ("-map", "0:v:0", "-an", "-sn", "-vf", filters)
        encoder = ("-c:v", "libx264", "-preset", "ultrafast", "-f", "mp4")
        self._convert(path, _FORMATS[kind], [*output, *encoder], target)

    def grab_frame(self, path: Path, kind: str, at_ms: int, target: Path) -> None:
        size = f"scale='min({MAX_SIDE},iw)':'min({MAX_SIDE},ih)'"
        filters = f"{size}:force_original_aspect_ratio=decrease"
        output = ("-map", "0:v:0", "-frames:v", "1", "-vf", filters, "-q:v", "3", "-f", "mjpeg")
        self._convert(path, _FORMATS[kind], list(output), target, start_ms=at_ms)

    def read_subtitles(self, path: Path, kind: str, track: int, target: Path) -> list[Line]:
        output = ["-map", f"0:s:{track}", "-f", "srt"]
        self._convert(path, _FORMATS[kind], output, target)
        return parse_srt(target.read_text(encoding="utf-8", errors="replace"))

    def _convert(
        self, path: Path, form: str, output: list[str], target: Path, start_ms: int = 0
    ) -> None:
        seek = ["-ss", f"{start_ms / 1000:.3f}"] if start_ms else []
        # One second over the limit, so that a file which lies about its length is caught.
        limit = ["-t", str(self._max_minutes * 60 + 1)]
        command = [self._ffmpeg, "-v", "error", "-nostdin", "-y", *seek, *_input(path, form)]
        self._run([*command, *limit, *output, str(target)])

    def _run(self, command: list[str]) -> str:
        try:
            done = subprocess.run(  # noqa: S603 - a list, never a shell, with our own paths
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self._timeout,
                check=True,
            )
        except FileNotFoundError as exc:
            raise ValidationFailed(
                "ffmpeg_missing", "ffmpeg is not installed, so media files can't be read."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ValidationFailed(
                "media_timeout", "The recording took too long to process."
            ) from exc
        except subprocess.CalledProcessError as exc:
            logger.warning("%s failed: %s", Path(command[0]).stem, exc.stderr[-1000:])
            raise ValidationFailed(
                "corrupt_file", "The recording is damaged, or uses an unknown format."
            ) from exc
        return done.stdout.decode("utf-8", errors="replace")


def _input(path: Path, form: str) -> list[str]:
    return ["-protocol_whitelist", "file,pipe", "-f", form, "-i", str(path)]


def parse_srt(text: str) -> list[Line]:
    lines: list[Line] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        cue = _CUE.search(block)
        if cue is None:
            continue
        words = " ".join(_TAG.sub("", block[cue.end() :]).split())
        if words:
            numbers = [int(part) for part in cue.groups()]
            lines.append(Line(start_ms=_ms(numbers[:4]), end_ms=_ms(numbers[4:]), text=words))
    return lines


def _ms(parts: list[int]) -> int:
    hours, minutes, seconds, ms = parts
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms
