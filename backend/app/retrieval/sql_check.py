"""Decide whether generated SQL may run. It is untrusted, so only known-safe parts pass."""

import re
from collections.abc import Collection

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

MAX_SQL_CHARS = 10_000

# DuckDB's built-in views show settings and file paths.
SYSTEM_NAME = re.compile(r"(duckdb|pg|sqlite|pragma|information)_.*", re.IGNORECASE)

# Functions that sqlglot has no class for. Everything not listed here is refused.
_SAFE_FUNCTIONS = frozenset(
    [
        "add",
        "age",
        "any_value",
        "arg_max",
        "arg_max_null",
        "arg_min",
        "arg_min_null",
        "argmax",
        "argmin",
        "bar",
        "bit_count",
        "cbrt",
        "century",
        "contains",
        "covar_pop",
        "covar_samp",
        "date_add",
        "date_diff",
        "date_part",
        "date_sub",
        "date_trunc",
        "datediff",
        "datepart",
        "datesub",
        "datetrunc",
        "day",
        "dayname",
        "dayofmonth",
        "dayofweek",
        "dayofyear",
        "decade",
        "divide",
        "entropy",
        "epoch",
        "epoch_ms",
        "era",
        "even",
        "fdiv",
        "first",
        "fmod",
        "format",
        "fsum",
        "gamma",
        "greatest",
        "hour",
        "isfinite",
        "isinf",
        "isnan",
        "isodow",
        "isoyear",
        "jaccard",
        "jaro_similarity",
        "jaro_winkler_similarity",
        "kahan_sum",
        "kurtosis",
        "last",
        "last_day",
        "least",
        "len",
        "levenshtein",
        "list_aggregate",
        "list_avg",
        "list_contains",
        "list_count",
        "list_distinct",
        "list_max",
        "list_min",
        "list_sort",
        "list_sum",
        "list_unique",
        "ltrim",
        "mad",
        "make_date",
        "make_time",
        "make_timestamp",
        "max_by",
        "mean",
        "median",
        "microsecond",
        "millisecond",
        "min_by",
        "minute",
        "mode",
        "month",
        "monthname",
        "multiply",
        "nextafter",
        "ord",
        "prefix",
        "printf",
        "product",
        "quantile",
        "quantile_cont",
        "quantile_disc",
        "quarter",
        "regexp_extract",
        "regexp_extract_all",
        "regexp_full_match",
        "regexp_matches",
        "regexp_replace",
        "regr_slope",
        "regr_intercept",
        "regr_r2",
        "reverse",
        "round_even",
        "roundbankers",
        "rpad",
        "lpad",
        "rtrim",
        "second",
        "sem",
        "skewness",
        "starts_with",
        "str_split",
        "string_split",
        "strftime",
        "strip_accents",
        "strpos",
        "strptime",
        "subtract",
        "suffix",
        "sumkahan",
        "timezone",
        "try_strptime",
        "trunc",
        "weekday",
        "weekofyear",
        "week",
        "year",
        "yearweek",
    ]
)
_BLOCKED = (
    exp.Command,
    exp.DDL,
    exp.Describe,
    exp.DML,
    exp.Into,
    exp.Parameter,
    exp.Placeholder,
    exp.ReadCSV,
    exp.ReadParquet,
    exp.SessionUser,
)
_ALLOWED_CURRENT = (
    exp.CurrentDate,
    exp.CurrentDatetime,
    exp.CurrentTime,
    exp.CurrentTimestamp,
    exp.Localtime,
    exp.Localtimestamp,
)


class SqlRejected(Exception):
    """The query isn't allowed. The message goes back to the model so it can fix it."""


def check_sql(sql: str, tables: Collection[str]) -> tuple[str, set[str]]:
    """Return the query to run and the tables it reads, or raise SqlRejected.

    The returned text is written from the checked syntax tree, so what runs is exactly
    what was checked.
    """
    if len(sql) > MAX_SQL_CHARS:
        raise SqlRejected("The query is too long.")
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="duckdb") if s is not None]
    except (SqlglotError, RecursionError) as exc:
        raise SqlRejected(f"The query could not be parsed: {str(exc)[:300]}") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select | exp.SetOperation):
        raise SqlRejected("Write exactly one SELECT statement. A WITH clause is allowed.")
    query = statements[0]

    ctes = {cte.alias.lower() for cte in query.find_all(exp.CTE)}
    if any(SYSTEM_NAME.fullmatch(name) for name in ctes):
        raise SqlRejected("Rename the WITH parts. Those names are reserved.")
    known = {name.lower(): name for name in tables}
    used: set[str] = set()
    for node in query.walk():
        if isinstance(node, _BLOCKED):
            raise SqlRejected("Only reading from the given tables is allowed.")
        if isinstance(node, exp.Table):
            name = _table_name(node)
            if name in known:
                used.add(known[name])
            elif name and name not in ctes:
                raise SqlRejected(
                    f"There is no table {node.name[:80]}. The tables are: {', '.join(tables)}."
                )
        elif isinstance(node, exp.Func):
            _check_function(node)
    if not used:
        raise SqlRejected("The query must read from at least one of the given tables.")
    return query.sql(dialect="duckdb", pretty=True, comments=False), used


def _table_name(node: exp.Table) -> str | None:
    """Return the plain name of a table, or None for a generated series."""
    if isinstance(node.this, exp.GenerateSeries):
        return None
    if not isinstance(node.this, exp.Identifier) or node.db or node.catalog:
        raise SqlRejected("Use only the given table names in FROM, with no functions or schemas.")
    return node.name.lower()


def _check_function(node: exp.Func) -> None:
    kind = type(node).__name__
    if isinstance(node, exp.Anonymous | exp.AnonymousAggFunc):
        name = node.name if isinstance(node.this, str) else node.this.name
        if name.lower() in _SAFE_FUNCTIONS and not node.find_ancestor(exp.Dot):
            return
    elif not kind.startswith("Current") or isinstance(node, _ALLOWED_CURRENT):
        return
    else:
        name = node.sql_name()
    raise SqlRejected(f"The function {name[:80]} is not allowed. Use a common SQL function.")
