"""Plain results of parsing, kept free of heavy imports so the API can use them."""

from dataclasses import dataclass
from pathlib import PurePath
from typing import Literal

from pydantic import BaseModel

Modality = Literal["text", "table"]


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    heading_path: list[str]
    page: int | None
    page_end: int | None
    modality: Modality = "text"
    table_index: int | None = None  # for a table card, which table it describes

    def indexed_text(self, file_name: str) -> str:
        """The text that is embedded and searched: title and headings, then the body."""
        context = " > ".join([PurePath(file_name).stem, *self.heading_path])
        return f"{context}\n\n{self.text}"


class ColumnInfo(BaseModel):
    name: str
    original: str
    type: str
    examples: list[str]
    all_values: bool  # the examples are every value that occurs
    empty: int = 0  # rows with no value
    note: str | None = None


class TableInfo(BaseModel):
    """One table in a DuckDB file. This is stored as JSON in SQLite."""

    name: str  # what generated SQL calls it
    stored_as: str  # its name inside the DuckDB file
    sheet: str | None
    page: int | None = None  # for a table found inside a document
    row_count: int
    columns: list[ColumnInfo]
    skipped_rows: list[str] = []  # titles, totals and notes that were left out

    def describe(self, *, examples: bool = True) -> str:
        """The table card: used to find the table, and to write SQL for it."""
        lines = [f"Table {self.name} ({self.row_count} rows)"]
        for column in self.columns:
            label = "" if column.original == column.name else f' "{column.original}"'
            kind = "values" if column.all_values else "examples"
            line = f"- {column.name} {column.type}{label}"
            if examples and column.examples:
                line += f", {kind}: {' | '.join(column.examples)}"
            if column.empty:
                line += f", empty in {column.empty} rows"
            if column.note:
                line += f" ({column.note})"
            lines.append(line)
        return "\n".join(lines)


@dataclass(frozen=True)
class ParsedDocument:
    chunks: list[Chunk]
    page_count: int | None
    # Tables that were loaded into DuckDB. Each has a chunk that is its card.
    tables: list[TableInfo] | None = None
