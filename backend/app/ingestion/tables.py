"""Load CSV, Excel, Parquet and JSON files into a DuckDB file."""

import csv
import datetime
import itertools
import re
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PurePath

import duckdb
from duckdb.sqltypes import DuckDBPyType

from app.ingestion.columns import column_names, convert, examples, snake_case
from app.ingestion.detect import BOMS, CHUNK_BYTES, ValidationFailed
from app.ingestion.document import ColumnInfo, TableInfo

TABLE_TYPES = frozenset({"csv", "xlsx", "parquet", "json"})
MAX_COLUMNS = 500
MIN_DOCUMENT_ROWS = 10
MAX_CELL_CHARS = 1_000_000
MEMORY_LIMIT = "2GB"

_SAMPLE_ROWS = 50
_TAIL_ROWS = 10
_TOTAL = re.compile(
    r"((grand|sub)[ -]?)?totals?|sum|total(t|e|en)?|summe|gesamt|suma|somme|итого", re.IGNORECASE
)
_NUMBER = re.compile(r"[-+$€£]?[\d.,]*\d[\d.,]*\s?[%$€£]?")
_DATE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}.*")
_YEAR = re.compile(r"(19|20)\d\d")

Row = list[str]


class NotTabular(Exception):
    """The JSON file has no regular table in it, so it should be read as text."""


def load_tables(path: Path, kind: str, file_name: str, target: Path) -> list[TableInfo]:
    """Create the DuckDB file at target. Raises NotTabular for irregular JSON."""
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_suffix(".csv")
    try:
        with duckdb.connect(str(target)) as conn:
            conn.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
            loader = _Loader(conn, PurePath(file_name).stem, scratch)
            if kind == "csv":
                loader.add_csv(path)
            elif kind == "xlsx":
                loader.add_excel(path)
            elif kind == "parquet":
                loader.add_parquet(path)
            else:
                loader.add_json(path)
            conn.execute("DROP TABLE IF EXISTS raw")
        if not loader.tables:
            raise ValidationFailed("no_rows", "No table with data rows was found in the file.")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        scratch.unlink(missing_ok=True)
    return loader.tables


@dataclass(frozen=True)
class DocumentTable:
    rows: list[Row]
    page: int | None


def load_document_tables(
    tables: list[DocumentTable], file_name: str, target: Path
) -> list[TableInfo]:
    """Load the larger, clean tables of a document. All of them stay searchable as text."""
    usable = [table for table in tables if len(table.rows) > MIN_DOCUMENT_ROWS]
    if not usable:
        return []
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_suffix(".csv")
    try:
        with duckdb.connect(str(target)) as conn:
            loader = _Loader(conn, PurePath(file_name).stem, scratch)
            for number, table in enumerate(usable, start=1):
                loader.add_document_table(table, f"table {number}")
            conn.execute("DROP TABLE IF EXISTS raw")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        scratch.unlink(missing_ok=True)
    if not loader.tables:
        target.unlink(missing_ok=True)
    return loader.tables


class _Loader:
    def __init__(self, conn: duckdb.DuckDBPyConnection, title: str, scratch: Path) -> None:
        self._conn = conn
        self._title = title
        self._scratch = scratch
        self._reserved = {
            row[0]
            for row in conn.execute(
                "SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category <> 'unreserved'"
            ).fetchall()
        }
        self.tables: list[TableInfo] = []

    def add_csv(self, path: Path) -> None:
        encoding = _encoding(path)
        csv.field_size_limit(MAX_CELL_CHARS)
        try:
            with path.open(encoding=encoding, errors="replace", newline="") as handle:
                delimiter = _delimiter(list(itertools.islice(handle, _SAMPLE_ROWS)))
                handle.seek(0)
                rows = csv.reader(handle, delimiter=delimiter)
                self._add_rows(rows, None, decimal_comma=delimiter == ";")
        except csv.Error as exc:
            raise ValidationFailed(
                "corrupt_file", "The CSV could not be read. A quote may be missing."
            ) from exc

    def add_excel(self, path: Path) -> None:
        from python_calamine import CalamineError, CalamineWorkbook, SheetTypeEnum

        try:
            workbook = CalamineWorkbook.from_path(str(path))
            sheets = [
                sheet.name
                for sheet in workbook.sheets_metadata
                if sheet.typ == SheetTypeEnum.WorkSheet
            ]
            for name in sheets:
                rows = workbook.get_sheet_by_name(name).to_python()
                self._add_rows(([_cell(value) for value in row] for row in rows), name)
        except CalamineError as exc:
            raise ValidationFailed("corrupt_file", "The Excel file could not be read.") from exc
        if len(self.tables) == 1:
            # One sheet is just "the file". Its name is still searchable on the card.
            self.tables[0].name = self._table_name(None, taken=set())

    def add_parquet(self, path: Path) -> None:
        try:
            self._conn.execute(
                "CREATE OR REPLACE TABLE raw AS SELECT * FROM read_parquet(?)", [str(path)]
            )
        except duckdb.Error as exc:
            raise ValidationFailed("corrupt_file", "The Parquet file could not be read.") from exc
        self._add_typed("raw", None)

    def add_json(self, path: Path) -> None:
        if not _is_closed(path):
            raise ValidationFailed("corrupt_file", "The JSON file is cut off at the end.")
        try:
            self._conn.execute(
                "CREATE OR REPLACE TABLE raw AS SELECT * FROM"
                " read_json(?, maximum_object_size = 500000000, map_inference_threshold = -1)",
                [str(path)],
            )
        except duckdb.Error as exc:
            raise ValidationFailed("corrupt_file", "The file is not valid JSON.") from exc
        types = self._types("raw")
        count = self._count("raw")
        lists = [
            name for name, kind in types.items() if re.fullmatch(r"STRUCT\(.*\)\[\]", kind, re.S)
        ]
        if count == 1 and lists:  # such as {"exported": "...", "orders": [{...}, {...}]}
            for name in lists:
                self._conn.execute(
                    f"CREATE OR REPLACE TABLE part AS SELECT unnest(value) FROM"  # noqa: S608
                    f" (SELECT unnest({_quote(name)}) AS value FROM raw)"
                )
                self._add_typed("part", name)
            self._conn.execute("DROP TABLE part")
            return
        if count < 2 or list(types) == ["json"] or not self._is_regular("raw", types):
            raise NotTabular
        self._add_typed("raw", None)

    def add_document_table(self, table: DocumentTable, name: str) -> None:
        width = len(table.rows[0])
        if width < 2 or not _is_header(table.rows[0]) or not all(table.rows[0]):
            return  # not clean enough to trust with sums
        before = len(self.tables)
        self._add_rows(table.rows, name)
        for info in self.tables[before:]:
            info.page = table.page

    def _is_regular(self, table: str, types: dict[str, str]) -> bool:
        """Most objects have most of the keys."""
        if len(types) > MAX_COLUMNS:
            return False
        filled = ", ".join(f"count({_quote(name)})" for name in types)
        row = self._conn.execute(f"SELECT {filled} FROM {table}").fetchone()  # noqa: S608
        return row is not None and sum(row) >= 0.5 * len(types) * self._count(table)

    def _add_rows(
        self, rows: Iterable[Row], sheet: str | None, *, decimal_comma: bool = False
    ) -> None:
        """Find the table within the rows and load it."""
        cleaned = (row for row in ([_clean(cell) for cell in row] for row in rows) if any(row))
        sample = list(itertools.islice(cleaned, _SAMPLE_ROWS))
        if not sample:
            return
        start = _table_start(sample)
        has_header = _is_header(sample[start])
        width = max(len(row) for row in sample[start:])
        if width > MAX_COLUMNS:
            raise ValidationFailed(
                "too_many_columns", f"A table has {width} columns. The limit is {MAX_COLUMNS}."
            )
        header = sample[start] if has_header else []
        header = header + [""] * (width - len(header))
        skipped = [_preview(row) for row in sample[:start]]
        body = itertools.chain(sample[start + has_header :], cleaned)
        count, footer = self._write(body, width)
        if count == 0:
            return
        fields = ", ".join(f"'c{i}': 'VARCHAR'" for i in range(width))
        self._conn.execute(
            "CREATE OR REPLACE TABLE raw AS SELECT * FROM read_csv(?, header = false,"  # noqa: S608
            " delim = ',', quote = '\"', escape = '\"', auto_detect = false, parallel = false,"
            " nullstr = '',"
            f" max_line_size = 100000000, columns = {{{fields}}})",
            [str(self._scratch)],
        )
        kept = [i for i, used in enumerate(self._used("raw", width)) if used or header[i]]
        originals = [header[i] or f"column {i + 1}" for i in kept]
        names = column_names(originals, self._reserved)
        self._conn.execute(
            "CREATE OR REPLACE TABLE raw AS SELECT "  # noqa: S608
            + ", ".join(f"c{i} AS {name}" for i, name in zip(kept, names, strict=True))
            + " FROM raw"
        )
        converted = [
            convert(self._conn, "raw", name, decimal_comma=decimal_comma) for name in names
        ]
        select = ", ".join(
            f"{expression} AS {name}"
            for (expression, _), name in zip(converted, names, strict=True)
        )
        notes = [note for _, note in converted]
        self._save(f"SELECT {select} FROM raw", sheet, originals, notes, skipped + footer)  # noqa: S608

    def _used(self, table: str, width: int) -> list[bool]:
        counts = ", ".join(f"count(c{i})" for i in range(width))
        row = self._conn.execute(f"SELECT {counts} FROM {table}").fetchone()  # noqa: S608
        return [bool(value) for value in row or ()]

    def _write(self, rows: Iterator[Row], width: int) -> tuple[int, list[str]]:
        """Write the data rows out evenly, holding back totals and notes at the end."""
        tail: deque[Row] = deque()
        count = 0
        with self._scratch.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            for number, row in enumerate(rows, start=1):
                if any(row[width:]):
                    raise ValidationFailed(
                        "uneven_rows", f"Data row {number} has more columns than the header."
                    )
                tail.append(row[:width] + [""] * (width - len(row)))
                if len(tail) > _TAIL_ROWS:
                    writer.writerow(tail.popleft())
                    count += 1
            footer: list[str] = []
            while tail and _is_footer(tail[-1], width):
                footer.insert(0, _preview(tail.pop()))
            writer.writerows(tail)
        return count + len(tail), footer

    def _add_typed(self, table: str, part: str | None) -> None:
        """Load a table that already has types, spreading out nested objects."""
        fields = _flatten(self._conn, table)
        if len(fields) > MAX_COLUMNS:
            raise ValidationFailed(
                "too_many_columns",
                f"A table has {len(fields)} columns. The limit is {MAX_COLUMNS}.",
            )
        if self._count(table) == 0 or not fields:
            return
        originals = [original for original, _ in fields]
        names = column_names(originals, self._reserved)
        select = ", ".join(
            f"{expression} AS {name}" for (_, expression), name in zip(fields, names, strict=True)
        )
        self._save(
            f"SELECT {select} FROM {table}",  # noqa: S608
            part,
            originals,
            [None] * len(names),
            [],
        )

    def _save(
        self,
        query: str,
        part: str | None,
        originals: list[str],
        notes: list[str | None],
        skipped: list[str],
    ) -> None:
        stored_as = f"t{len(self.tables)}"
        self._conn.execute(f"CREATE TABLE {stored_as} AS {query}")
        row_count = self._count(stored_as)
        columns = []
        types = self._types(stored_as).items()
        for (name, kind), original, note in zip(types, originals, notes, strict=True):
            values, complete = examples(self._conn, stored_as, name, kind)
            columns.append(
                ColumnInfo(
                    name=name,
                    original=original,
                    type=kind,
                    examples=values,
                    all_values=complete,
                    empty=row_count - self._count(stored_as, name),
                    note=note,
                )
            )
        self.tables.append(
            TableInfo(
                name=self._table_name(part, {table.name for table in self.tables}),
                stored_as=stored_as,
                sheet=part,
                row_count=row_count,
                columns=columns,
                skipped_rows=skipped,
            )
        )

    def _table_name(self, part: str | None, taken: set[str]) -> str:
        text = f"{self._title} {part}" if part else self._title
        base = snake_case(text) or "table_1"
        return column_names([*taken, base], self._reserved)[-1]

    def _types(self, table: str) -> dict[str, str]:
        return {row[0]: str(row[1]) for row in self._conn.execute(f"DESCRIBE {table}").fetchall()}

    def _count(self, table: str, column: str = "*") -> int:
        row = self._conn.execute(f"SELECT count({column}) FROM {table}").fetchone()  # noqa: S608
        return int(row[0]) if row else 0


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _flatten(conn: duckdb.DuckDBPyConnection, table: str) -> list[tuple[str, str]]:
    """List (label, expression) for every column, with objects split into their fields."""

    def expand(label: str, expression: str, kind: DuckDBPyType) -> Iterator[tuple[str, str]]:
        if kind.id == "struct":
            for name, child in kind.children:
                assert isinstance(child, DuckDBPyType)  # noqa: S101
                yield from expand(f"{label} {name}", f"{expression}.{_quote(name)}", child)
        elif kind.id in ("list", "array", "map", "union", "json"):
            yield label, f"CAST(to_json({expression}) AS VARCHAR)"
        elif kind.id in ("blob", "bit"):
            yield label, f"CASE WHEN {expression} IS NOT NULL THEN '(binary)' END"
        else:
            yield label, expression

    relation = conn.table(table)
    return [
        field
        for name, kind in zip(relation.columns, relation.types, strict=True)
        for field in expand(name, f"{table}.{_quote(name)}", kind)
    ]


def _encoding(path: Path) -> str:
    with path.open("rb") as handle:
        head = handle.read(4)
        for bom, name in BOMS:
            if head.startswith(bom):
                return name
    try:
        with path.open(encoding="utf-8", newline="") as text:
            while text.read(CHUNK_BYTES):
                pass
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8"


def _is_closed(path: Path) -> bool:
    """DuckDB reads a list that was cut off after a comma without complaining."""
    with path.open("rb") as handle:
        handle.seek(-min(CHUNK_BYTES, path.stat().st_size), 2)
        return handle.read().replace(b"\x00", b"").rstrip().endswith((b"]", b"}"))


def _delimiter(lines: list[str]) -> str:
    """Pick the delimiter that gives the most rows of the same, largest width."""

    def score(delimiter: str) -> int:
        widths = Counter(len(row) for row in csv.reader(lines, delimiter=delimiter) if row)
        return max(((width - 1) * count for width, count in widths.items()), default=0)

    return max(",;\t|", key=score)


def _clean(cell: str) -> str:
    return cell.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def _cell(value: object) -> str:
    """Write an Excel value the way it would appear in a clean CSV."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    if isinstance(value, float):
        return f"{Decimal(repr(value)):f}"  # never 1e-05
    if isinstance(value, datetime.datetime):
        midnight = value.time() == datetime.time()
        return value.date().isoformat() if midnight else value.isoformat(" ")
    return str(value)


def _filled(row: Row) -> int:
    return sum(1 for cell in row if cell)


def _table_start(sample: list[Row]) -> int:
    """Skip titles and notes: the table starts at the first row that is wide enough."""
    usual = Counter(_filled(row) for row in sample[-(len(sample) + 1) // 2 :]).most_common(1)[0][0]
    needed = max(1, round(usual * 0.6)) if usual < 3 else max(2, round(usual * 0.6))
    return next((i for i, row in enumerate(sample) if _filled(row) >= needed), 0)


def _is_header(row: Row) -> bool:
    """Headings are words. Years are allowed too, as in "Region, 2023, 2024"."""
    cells = [cell for cell in row if cell]
    values = [c for c in cells if _NUMBER.fullmatch(c) or _DATE.fullmatch(c)]
    return all(_YEAR.fullmatch(cell) for cell in values) and len(values) < len(cells)


def _is_footer(row: Row, width: int) -> bool:
    first = next(cell for cell in row if cell)
    return bool(_TOTAL.fullmatch(first.rstrip(": "))) or (
        width >= 3 and _filled(row) == 1 and bool(row[0])
    )


def _preview(row: Row) -> str:
    return " | ".join(cell for cell in row if cell)[:200]
