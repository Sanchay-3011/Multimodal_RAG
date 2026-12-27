"""Turn stored images into searchable chunks."""

from pathlib import Path

from app.ingestion.document import Chunk, ParsedImage
from app.llm.caption import Captioner, image_hash
from app.llm.groq import LlmError
from app.storage import metadata
from app.storage.db import connect, transaction
from app.storage.metadata import ClaimedJob


class CaptionStore:
    """Captions images, but never pays twice for the same image of a file."""

    def __init__(self, db_path: Path, job: ClaimedJob, captioner: Captioner) -> None:
        self._db_path = db_path
        self._job = job
        self._captioner = captioner

    def describe(self, paths: list[Path]) -> tuple[list[str | None], LlmError | None]:
        """Return a caption for each image, or None where the model stopped with an error."""
        model = self._captioner.model_name
        hashes = [image_hash(path) for path in paths]
        with connect(self._db_path) as conn:
            captions = [
                metadata.get_caption(conn, self._job.file_id, item, model) for item in hashes
            ]
        missing = [position for position, caption in enumerate(captions) if caption is None]
        if not missing:
            return captions, None

        def done(number: int, caption: str) -> None:
            position = missing[number]
            captions[position] = caption
            with transaction(self._db_path) as conn:
                metadata.save_caption(conn, self._job, hashes[position], model, caption)

        error = self._captioner.describe([paths[position] for position in missing], done)
        return captions, error


def image_chunks(images: list[ParsedImage], captions: list[str | None], start: int) -> list[Chunk]:
    """Build a chunk for every image that there is something to say about."""
    chunks: list[Chunk] = []
    for image, caption in zip(images, captions, strict=True):
        parts = [
            image.caption,
            caption or "",
            f"Text in the image:\n{image.text}" if image.text else "",
        ]
        text = "\n\n".join(part for part in parts if part)
        if text:
            chunks.append(
                Chunk(
                    index=start + len(chunks),
                    text=text,
                    heading_path=image.heading_path,
                    page=image.page,
                    page_end=image.page,
                    modality="image",
                    image=image.name,
                )
            )
    return chunks
