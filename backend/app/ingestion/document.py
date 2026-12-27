"""Plain results of parsing, kept free of heavy imports so the API can use them."""

from dataclasses import dataclass
from pathlib import PurePath


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    heading_path: list[str]
    page: int | None
    page_end: int | None

    def indexed_text(self, file_name: str) -> str:
        """The text that is embedded and searched: title and headings, then the body."""
        context = " > ".join([PurePath(file_name).stem, *self.heading_path])
        return f"{context}\n\n{self.text}"


@dataclass(frozen=True)
class ParsedDocument:
    chunks: list[Chunk]
    page_count: int | None
