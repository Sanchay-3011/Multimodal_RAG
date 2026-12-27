"""Read video and audio files: what was said, what was shown, and when."""

import logging
import shutil
import tempfile
import uuid
import wave
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from app.ingestion.captions import CaptionStore
from app.ingestion.detect import ValidationFailed
from app.ingestion.document import Chunk, ParsedDocument
from app.ingestion.images import read_text
from app.ingestion.keyframes import candidate_times, find_scenes, group_alike, spread
from app.ingestion.media import Line, MediaInfo, MediaTools
from app.ingestion.parse import image_file
from app.ingestion.segments import clock, cut_segments, lines_in
from app.llm.transcribe import Transcriber

logger = logging.getLogger(__name__)

MAX_SCREEN_CHARS = 800  # of the text on one keyframe

Progress = Callable[[str], None]


class Transcript(BaseModel):
    """Saved after transcribing, so that a retry doesn't start over."""

    model: str
    lines: list[Line]
    duration_ms: int


class Keyframes(BaseModel):
    """Saved after looking for scenes. Picture N is stored next to it as N.jpg."""

    limit: int
    duration_ms: int
    scene_cuts: list[int]
    texts: list[str]  # what OCR read on each picture
    shown: list[tuple[int, int]]  # (time, picture)
    left_out: int


class RecordingReader:
    def __init__(self, tools: MediaTools, transcriber: Transcriber, max_keyframes: int) -> None:
        self._tools = tools
        self._transcriber = transcriber
        self._max_keyframes = max_keyframes

    def read(
        self,
        path: Path,
        kind: str,
        work: Path,
        images_path: Path,
        captions: CaptionStore,
        progress: Progress,
    ) -> ParsedDocument:
        info = self._tools.probe(path, kind)
        work.mkdir(parents=True, exist_ok=True)
        progress("transcribing")
        transcript = self._transcript(path, kind, info, work)
        frames = None
        if info.has_video and self._max_keyframes:
            progress("extracting frames")
            frames = self._keyframes(path, kind, work)
        durations = [transcript.duration_ms, frames.duration_ms if frames else 0]
        duration = info.duration_ms or max(durations)
        self._tools.check_duration(duration)

        names: list[str] = []
        texts: list[str | None] = []
        notes: list[str] = []
        failure = None
        if frames and frames.texts:
            progress("captioning")
            pictures = [work / f"{number}.jpg" for number in range(len(frames.texts))]
            texts, failure = captions.describe(pictures)
            for number, picture in enumerate(pictures):
                target = image_file(images_path, number)
                shutil.copyfile(picture, target)
                names.append(target.name)
            logger.info("keyframes=%d captions=%d", len(texts), len(texts) - texts.count(None))
        if failure:
            notes.append(
                f"{texts.count(None)} of {len(texts)} pictures from the video have no"
                f" description, so they may not be found. {failure.message}"
            )
        if frames and frames.left_out:
            notes.append(
                f"{frames.left_out} scenes were not described. The limit is"
                f" {self._max_keyframes} pictures per video."
            )
        if not transcript.lines:
            notes.append("No speech was found.")
        progress("indexing")
        chunks = _chunks(transcript.lines, frames, names, texts, duration, info.has_video)
        if not chunks:
            if failure:
                raise ValidationFailed(
                    failure.code,
                    f"The video could not be described. {failure.message} Then upload it again.",
                )
            raise ValidationFailed("nothing_found", "No speech or readable picture was found.")
        return ParsedDocument(chunks, None, notes=notes)

    def _transcript(self, path: Path, kind: str, info: MediaInfo, work: Path) -> Transcript:
        saved = work / "transcript.json"
        if saved.exists():
            earlier = Transcript.model_validate_json(saved.read_bytes())
            if earlier.model == self._transcriber.model_name:
                return earlier
        lines: list[Line] = []
        duration = 0
        with tempfile.TemporaryDirectory(dir=work) as folder:
            if info.subtitles is not None:
                target = Path(folder) / "subtitles.srt"
                lines = self._tools.read_subtitles(path, kind, info.subtitles, target)
            if not lines and info.has_audio:
                audio = Path(folder) / "audio.wav"
                self._tools.extract_audio(path, kind, audio)
                with wave.open(str(audio), "rb") as source:
                    duration = source.getnframes() * 1000 // source.getframerate()
                self._tools.check_duration(duration)
                lines = self._transcriber.transcribe(audio)
        duration = max([duration, *(line.end_ms for line in lines)])
        result = Transcript(model=self._transcriber.model_name, lines=lines, duration_ms=duration)
        _save(saved, result)
        return result

    def _keyframes(self, path: Path, kind: str, work: Path) -> Keyframes:
        saved = work / "keyframes.json"
        if saved.exists():
            earlier = Keyframes.model_validate_json(saved.read_bytes())
            if earlier.limit == self._max_keyframes:
                return earlier
        with tempfile.TemporaryDirectory(dir=work) as folder:
            proxy = Path(folder) / "small.mp4"
            self._tools.make_proxy(path, kind, proxy)
            cuts, duration = find_scenes(proxy)
            self._tools.check_duration(duration)
            alike = group_alike(proxy, candidate_times(cuts, duration))
        count = len({group for _, group in alike})
        chosen = {group: n for n, group in enumerate(spread(count, self._max_keyframes))}
        shown = [(time, chosen[group]) for time, group in alike if group in chosen]
        texts: list[str] = []
        for number in range(len(chosen)):
            time = next(time for time, picture in shown if picture == number)
            target = work / f"{number}.jpg"
            self._tools.grab_frame(path, kind, time, target)
            texts.append(read_text(target))
        result = Keyframes(
            limit=self._max_keyframes,
            duration_ms=duration,
            scene_cuts=cuts,
            texts=texts,
            shown=shown,
            left_out=count - len(chosen),
        )
        _save(saved, result)
        return result


def _save(target: Path, result: BaseModel) -> None:
    """Write it whole or not at all, in case the worker dies."""
    partial = target.with_name(f"{uuid.uuid4()}.part")
    partial.write_text(result.model_dump_json(), encoding="utf-8")
    partial.replace(target)


def _chunks(
    lines: list[Line],
    frames: Keyframes | None,
    names: list[str],
    captions: list[str | None],
    duration_ms: int,
    is_video: bool,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    cuts = frames.scene_cuts if frames else []
    for start, end in cut_segments(lines, cuts, duration_ms):
        spoken = " ".join(line.text for line in lines_in(lines, start, end))
        parts = [f"Spoken: {spoken}"] if spoken else []
        pictures: list[int] = []
        for time, picture in frames.shown if frames else []:
            if not start <= time < end or picture in pictures:
                continue
            pictures.append(picture)
            if caption := captions[picture]:
                parts.append(f"On screen at {clock(time)}: {caption}")
            if text := (frames.texts[picture] if frames else ""):
                parts.append(f"Text on screen at {clock(time)}: {text[:MAX_SCREEN_CHARS]}")
        if parts:
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text="\n\n".join(parts),
                    heading_path=[],
                    page=None,
                    page_end=None,
                    modality="video" if is_video else "audio",
                    start_ms=start,
                    end_ms=end,
                    keyframes=[names[picture] for picture in pictures],
                )
            )
    return chunks
