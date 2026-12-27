"""Name columns and work out their types from text values."""

import re
from collections.abc import Callable, Iterable

import duckdb

Check = Callable[[str], bool]

# Written in place of a missing value. They only count as missing in typed columns.
_MISSING = (
    *("na", "n/a", "#n/a", "null", "none", "nan", "-", "--", "?"),
    *("#div/0!", "#name?", "#null!", "#num!", "#ref!", "#value!"),  # Excel errors
)
_CODE_NAME = re.compile(r"(^|_)(phone|mobile|tel|telephone|zip|zipcode|postcode|postal)(_|$)")
_MAX_EXAMPLE_CHARS = 40
_ALL_VALUES_LIMIT = 12

_CODE = r"-?0\d+|\+\d+|\d{19,}"  # leading zeros, phone numbers and very long digits
_POINT = r"-?\d+(\.\d+)?|-?\d{1,3}(,\d{3})+(\.\d+)?"  # 1234.5 or 1,234.5
_SCIENTIFIC = r"-?\d+(\.\d+)?([eE][-+]\d+)?"  # the sign tells 1e+05 from a code like 1E5
_COMMA = r"-?\d+(,\d+)?|-?\d{1,3}(\.\d{3})+(,\d+)?"  # 1234,5 or 1.234,5
_SYMBOL = r"[$€£%]"

_DAY_FIRST = "day first"
_MONTH_FIRST = "month first"
_DATE_FORMATS = (
    ("%Y-%m-%d", None),
    ("%Y/%m/%d", None),
    ("%d.%m.%Y", None),  # dots are only used day first
    ("%d/%m/%Y", _DAY_FIRST),
    ("%m/%d/%Y", _MONTH_FIRST),
    ("%d-%m-%Y", _DAY_FIRST),
    ("%m-%d-%Y", _MONTH_FIRST),
)


def column_names(originals: Iterable[str], reserved: set[str]) -> list[str]:
    """Turn headings into unique snake_case names that need no quoting in SQL."""
    names: list[str] = []
    for position, original in enumerate(originals, start=1):
        base = snake_case(original) or f"column_{position}"
        if base in reserved:
            base += "_"
        name, suffix = base, 2
        while name in names:
            name, suffix = f"{base}_{suffix}", suffix + 1
        names.append(name)
    return names


def snake_case(text: str) -> str:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text.strip())
    name = re.sub(r"\W+|_+", "_", spaced.lower()).strip("_")[:60]
    return f"c_{name}" if name[:1].isdigit() else name


def convert(
    conn: duckdb.DuckDBPyConnection, table: str, column: str, *, decimal_comma: bool
) -> tuple[str, str | None]:
    """Return an SQL expression that gives a text column its proper type, and a note."""
    missing = ", ".join(f"'{word}'" for word in _MISSING)
    value = f"(CASE WHEN lower({column}) NOT IN ({missing}) THEN {column} END)"
    source = f"FROM {table} WHERE {value} IS NOT NULL"

    def every(condition: str) -> bool:
        row = conn.execute(f"SELECT count(*), count_if({condition}) {source}").fetchone()
        return row is not None and row[0] > 0 and row[0] == row[1]

    def matches(pattern: str, text: str = value) -> str:
        return f"regexp_full_match({text}, '{pattern}')"

    def any_match(pattern: str) -> bool:
        row = conn.execute(f"SELECT count_if({matches(pattern)}) {source}").fetchone()
        return bool(row and row[0])

    if _CODE_NAME.search(column) or any_match(_CODE):
        return column, None
    if every(f"lower({value}) IN ('true', 'false')"):
        return f"CAST({value} AS BOOLEAN)", None

    number, note = value, None
    symbol = _shared_symbol(conn, value, source)
    if symbol:
        number, note = f"trim(replace({value}, '{symbol}', ''))", f"in {symbol}"
    point, comma = every(matches(_POINT, number)), every(matches(_COMMA, number))
    if point or comma:
        # "1,234" can be read both ways. The file's own delimiter shows which is likelier.
        use_comma = comma and (not point or (decimal_comma and any_match(".*,.*")))
        plain = (
            f"replace(replace({number}, '.', ''), ',', '.')"
            if use_comma
            else f"replace({number}, ',', '')"
        )
        return f"CAST({plain} AS {_number_type(conn, plain, source)})", note

    if every(matches(_SCIENTIFIC)):
        return f"CAST({value} AS DOUBLE)", None
    has_time = matches(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d.*")
    if every(f"{has_time} AND TRY_CAST({value} AS TIMESTAMP) IS NOT NULL"):
        return f"CAST({value} AS TIMESTAMP)", None
    return _date(value, every) or (column, _ambiguous_date_note(value, every))


def _shared_symbol(conn: duckdb.DuckDBPyConnection, value: str, source: str) -> str | None:
    rows = conn.execute(
        f"SELECT DISTINCT regexp_extract({value}, '{_SYMBOL}') {source} LIMIT 2"
    ).fetchall()
    return str(rows[0][0]) if len(rows) == 1 and rows[0][0] else None


def _number_type(conn: duckdb.DuckDBPyConnection, plain: str, source: str) -> str:
    row = conn.execute(
        f"SELECT max(length(regexp_extract({plain}, '\\.(\\d+)$', 1))),"
        f" max(length(regexp_extract({plain}, '^-?(\\d+)', 1))) {source}"
    ).fetchone()
    decimals, digits = (row[0] or 0, row[1] or 0) if row else (0, 0)
    if decimals == 0 and digits <= 18:
        return "BIGINT"
    # DECIMAL adds up money exactly. DOUBLE is for scientific and calculated values.
    return f"DECIMAL(18, {decimals})" if decimals <= 6 and digits + decimals <= 16 else "DOUBLE"


def _date(value: str, every: Check) -> tuple[str, str | None] | None:
    found = [(pattern, order) for pattern, order in _DATE_FORMATS if every(_parses(value, pattern))]
    if len(found) != 1:
        return None
    return f"CAST(strptime({value}, '{found[0][0]}') AS DATE)", None


def _ambiguous_date_note(value: str, every: Check) -> str | None:
    if any(order == _DAY_FIRST and every(_parses(value, p)) for p, order in _DATE_FORMATS):
        return "text: these dates could be day first or month first"
    return None


def _parses(value: str, pattern: str) -> str:
    # The length check stops two-digit years from being read as the year 24.
    return f"(length({value}) >= 8 AND try_strptime({value}, '{pattern}') IS NOT NULL)"


def examples(
    conn: duckdb.DuckDBPyConnection, table: str, column: str, type_name: str
) -> tuple[list[str], bool]:
    """Return a few values for the table card, and whether they are all there are.

    Cards are sent to the LLM provider. So all values are listed only for categories,
    where values repeat, and never for columns such as names or phone numbers.
    """
    if type_name == "VARCHAR":
        rows = conn.execute(
            f"SELECT {column}, sum(count(*)) OVER () FROM {table} WHERE {column} IS NOT NULL"  # noqa: S608
            f" GROUP BY {column} ORDER BY count(*) DESC, {column} LIMIT {_ALL_VALUES_LIMIT + 1}"
        ).fetchall()
        complete = 0 < len(rows) <= _ALL_VALUES_LIMIT and rows[0][1] >= 2 * len(rows)
        shown = rows if complete else rows[:3]
        return [str(row[0])[:_MAX_EXAMPLE_CHARS] for row in shown], complete
    row = conn.execute(
        f"SELECT CAST(min({column}) AS VARCHAR), CAST(max({column}) AS VARCHAR) FROM {table}"  # noqa: S608
    ).fetchone()
    return ([f"{row[0]} to {row[1]}"] if row and row[0] is not None else []), False
