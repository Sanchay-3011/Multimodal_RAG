"""Run a checked query in a locked-down DuckDB connection."""

import datetime
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import duckdb

MAX_CELL_CHARS = 300
_THREADS = 4

Cell = str | int | float | bool | None


class QueryFailed(Exception):
    """The query didn't work. The message goes back to the model so it can fix it."""


@dataclass(frozen=True)
class Limits:
    seconds: float
    memory_mb: int
    rows: int


@dataclass(frozen=True)
class Source:
    name: str  # what the query calls the table
    path: Path
    stored_as: str


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[list[Cell]]
    truncated: bool


def run_query(sql: str, sources: Sequence[Source], limits: Limits) -> QueryResult:
    """Run SQL that passed check_sql. Blocking, so call it from a worker thread."""
    with duckdb.connect(":memory:") as conn:
        _open_tables(conn, sources, limits)
        timed_out = threading.Event()

        def stop() -> None:
            timed_out.set()
            conn.interrupt()

        timer = threading.Timer(limits.seconds, stop)
        timer.start()
        try:
            cursor = conn.execute(sql)
            columns = [column[0] for column in cursor.description or []]
            rows = cursor.fetchmany(limits.rows + 1)
        except duckdb.Error as exc:
            if timed_out.is_set():
                raise QueryFailed(
                    f"The query took longer than {limits.seconds:g} seconds."
                ) from exc
            raise QueryFailed(str(exc)[:600]) from exc
        finally:
            timer.cancel()
            timer.join()
    return QueryResult(
        columns=columns,
        rows=[[_cell(value) for value in row] for row in rows[: limits.rows]],
        truncated=len(rows) > limits.rows,
    )


def _open_tables(
    conn: duckdb.DuckDBPyConnection, sources: Sequence[Source], limits: Limits
) -> None:
    paths = list(dict.fromkeys(source.path for source in sources))
    for number, path in enumerate(paths):
        location = str(path).replace("'", "''")
        conn.execute(f"ATTACH '{location}' AS db{number} (READ_ONLY)")
    for source in sources:
        conn.execute(
            f'CREATE VIEW "{source.name}" AS'  # noqa: S608
            f" SELECT * FROM db{paths.index(source.path)}.{source.stored_as}"
        )
    conn.execute(f"SET memory_limit = '{limits.memory_mb}MB'")
    conn.execute(f"SET threads = {_THREADS}")
    conn.execute("SET temp_directory = ''")  # never spill to disk
    conn.execute("SET enable_external_access = false")
    conn.execute("SET lock_configuration = true")


def _cell(value: object) -> Cell:
    """Convert to something JSON can hold without changing how numbers read."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        # 0.1 + 0.2 should read 0.3.
        return float(f"{value:.12g}") if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return f"{value:f}"
    if isinstance(value, datetime.datetime):
        return value.isoformat(" ")
    return str(value)[:MAX_CELL_CHARS]
