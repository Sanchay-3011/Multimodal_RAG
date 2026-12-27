"""Turn speech into text, on this computer."""

import logging
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from app.ingestion.media import SAMPLE_RATE, Line

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)


MAX_WORDS_PER_SECOND = 10
MIN_CONFIDENCE = -0.5


def is_invented(words: int, seconds: float, confidence: float) -> bool:
    """Whether a line can't have been said, such as "Thanks for watching!" in one second.

    Whisper adds these at the end of recordings. Fast speech alone is not enough, because
    some languages count every character as a word.
    """
    return words > MAX_WORDS_PER_SECOND * max(seconds, 0.1) and confidence < MIN_CONFIDENCE


class Transcriber:
    def __init__(self, model: str) -> None:
        self.model_name = model
        self._model: WhisperModel | None = None

    def transcribe(self, audio: Path) -> list[Line]:
        """Transcribe a 16 kHz mono WAV file in its own language."""
        import numpy as np

        if self._model is None:
            from faster_whisper import WhisperModel

            # On the processor: its GPU version needs another CUDA than PyTorch brings.
            self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        with wave.open(str(audio), "rb") as source:
            samples = np.frombuffer(source.readframes(source.getnframes()), dtype=np.int16)
        if samples.size == 0:
            return []
        started = time.perf_counter()
        # Without the speech filter, Whisper invents text over silence and music.
        # Without earlier text as context, one mistake can't repeat itself for minutes.
        found, info = self._model.transcribe(
            samples.astype(np.float32) / 32768.0,
            vad_filter=True,
            condition_on_previous_text=False,
            # Times of whole lines stretch over the silence that was filtered out.
            word_timestamps=True,
            hallucination_silence_threshold=2.0,
        )
        lines = [
            Line(
                start_ms=round(item.start * 1000),
                end_ms=round(item.end * 1000),
                text=item.text.strip(),
            )
            for item in found
            if item.text.strip()
            and not is_invented(len(item.words or []), item.end - item.start, item.avg_logprob)
        ]
        logger.info(
            "transcribed seconds=%d language=%s lines=%d took=%.0fs",
            samples.size // SAMPLE_RATE,
            info.language,
            len(lines),
            time.perf_counter() - started,
        )
        return lines
