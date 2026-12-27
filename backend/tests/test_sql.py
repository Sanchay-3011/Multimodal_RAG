from pathlib import Path

import duckdb
import pytest

from app.ingestion.document import ColumnInfo, TableInfo
from app.retrieval.sql_check import SYSTEM_NAME, SqlRejected, check_sql
from app.retrieval.sql_run import Limits, QueryFailed, Source, run_query
from app.retrieval.tables import MAX_CARD_CHARS, Table, table_cards

LIMITS = Limits(seconds=10, memory_mb=200, rows=5)


@pytest.fixture
def source(tmp_path: Path) -> Source:
    path = tmp_path / "it's.duckdb"
    with duckdb.connect(str(path)) as conn:
        conn.execute("CREATE TABLE t0 AS SELECT i AS id, i * 1.5 AS price FROM range(1, 9) r(i)")
    return Source("orders", path, "t0")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM orders",
        'SELECT * FROM "Orders" o WHERE o.id > 1 ORDER BY 1 LIMIT 3;',
        "WITH a AS (SELECT id FROM orders) SELECT * FROM a JOIN orders USING (id)",
        "SELECT id FROM orders UNION ALL SELECT 1",
        "FROM orders",
        "SELECT id, row_number() OVER (ORDER BY price) AS n FROM orders QUALIFY n = 1",
        "SELECT date_trunc('month', DATE '2024-05-06'), strftime(current_date, '%Y') FROM orders",
        "SELECT median(price), quantile_cont(price, 0.9), stddev(price), mode(id) FROM orders",
        "SELECT g.x FROM generate_series(1, 3) g(x) LEFT JOIN orders ON orders.id = g.x",
        "SELECT try_strptime('1/2/2024', '%d/%m/%Y'), string_agg(id::text, ',') FROM orders",
        "SELECT count(*) FILTER (WHERE id > 2), sum(price) / nullif(count(*), 0) FROM orders",
        "SELECT regexp_matches('a', 'b'), contains('ab', 'a'), 'x' ILIKE '%X%' FROM orders",
        "SELECT CASE WHEN id > 1 THEN 'a' ELSE 'b' END AS k, count(*) FROM orders GROUP BY ALL",
        "SELECT * FROM (SELECT * FROM orders) WHERE id IN (SELECT max(id) FROM orders)",
    ],
)
def test_normal_queries_run(source: Source, sql: str) -> None:
    checked, used = check_sql(sql, ["orders"])
    assert used == {"orders"}
    assert run_query(checked, [source], LIMITS).rows


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "not sql at all (",
        "SELECT 1",  # reads none of the user's tables
        "SELECT * FROM orders; DROP TABLE orders",
        "DROP TABLE orders",
        "INSERT INTO orders VALUES (1, 2)",
        "UPDATE orders SET id = 1",
        "CREATE TABLE x AS SELECT * FROM orders",
        "COPY orders TO 'x.csv'",
        "COPY (SELECT * FROM orders) TO 'x.csv'",
        "ATTACH 'x.duckdb'",
        "SET enable_external_access = true",
        "PRAGMA database_list",
        "EXPLAIN SELECT * FROM orders",
        "DESCRIBE orders",
        "SUMMARIZE orders",
        "INSTALL httpfs",
        "CALL pragma_version()",
        "SELECT * INTO x FROM orders",
        "SELECT * FROM orders, read_csv('C:/x.csv')",
        "SELECT * FROM orders, read_csv_auto('C:/x.csv')",
        "SELECT * FROM orders, read_parquet('x')",
        "SELECT * FROM orders, read_text('/etc/passwd')",
        "SELECT * FROM orders, 'x.csv'",
        "SELECT * FROM orders, glob('*')",
        "SELECT * FROM orders, query('SELECT 1')",
        "SELECT * FROM orders, query_table('orders')",
        "SELECT * FROM orders, duckdb_settings()",
        "SELECT * FROM orders, duckdb_databases()",
        "SELECT * FROM orders, duckdb_databases",
        "SELECT * FROM orders, sqlite_master",
        "SELECT * FROM orders, information_schema.tables",
        "SELECT * FROM orders, main.other",
        "SELECT * FROM orders, db0.t0",
        "SELECT * FROM orders, LATERAL (SELECT * FROM read_text('x'))",
        "SELECT * FROM orders, (SHOW ALL TABLES)",
        "SELECT * FROM orders WHERE id IN (SELECT 1 FROM secrets)",
        "SELECT * FROM orders UNION SELECT * FROM secrets",
        "WITH a AS (SELECT * FROM secrets) SELECT * FROM orders",
        "WITH a AS (INSERT INTO orders VALUES (1, 2)) SELECT * FROM orders",
        # A WITH name is visible only inside its own query, so the outer one is the real view.
        "SELECT * FROM orders, duckdb_databases WHERE EXISTS"
        " (WITH duckdb_databases AS (SELECT 1) SELECT * FROM duckdb_databases)",
        "SELECT current_setting('temp_directory') FROM orders",
        "SELECT getvariable('x') FROM orders",
        "SELECT getenv('PATH') FROM orders",
        "SELECT pg_sleep(100) FROM orders",
        "SELECT sleep_ms(100) FROM orders",
        "SELECT current_user FROM orders",
        "SELECT session_user FROM orders",
        "SELECT current_database() FROM orders",
        "SELECT current_schema() FROM orders",
        "SELECT version() FROM orders",
        "SELECT current_query() FROM orders",
        "SELECT system.main.current_query() FROM orders",
        "SELECT id.getvariable() FROM orders",
        "SELECT nextval('x') FROM orders",
        "SELECT write_log('x') FROM orders",
        "SELECT * FROM orders WHERE id = $1",
        "SELECT * FROM orders WHERE id = ?",
        "SELECT " + "(" * 5000 + "1" + ")" * 5000 + " FROM orders",
        "SELECT * FROM orders -- " + "x" * 10_000,
    ],
)
def test_unsafe_queries_are_refused(sql: str) -> None:
    with pytest.raises(SqlRejected):
        check_sql(sql, ["orders"])


def test_comments_do_not_survive() -> None:
    checked, _ = check_sql("SELECT /* a */ id FROM orders -- b", ["orders"])
    assert "a" not in checked.split()
    assert "--" not in checked


def test_reserved_names_cover_every_system_view() -> None:
    with duckdb.connect() as conn:
        names = conn.execute("SELECT view_name, schema_name FROM duckdb_views()").fetchall()
    unqualified = [name for name, schema in names if schema in ("main", "pg_catalog")]
    assert len(unqualified) > 10
    assert [name for name in unqualified if not SYSTEM_NAME.fullmatch(name)] == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_text('{path}')",
        "SELECT * FROM read_csv('{path}')",
        "SELECT * FROM '{path}'",
        "SELECT * FROM glob('*')",
        "COPY orders TO '{path}'",
        "ATTACH '{path}.new'",
        "SET enable_external_access = true",
        "SET memory_limit = '8GB'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "INSERT INTO db0.t0 VALUES (1, 2)",
        "DROP TABLE db0.t0",
        "EXPORT DATABASE '{path}'",
    ],
)
def test_the_connection_is_locked_even_without_the_checker(
    source: Source, tmp_path: Path, sql: str
) -> None:
    secret = tmp_path / "secret.csv"
    secret.write_text("a,b\nsecret,1\n")
    with pytest.raises(QueryFailed):
        run_query(sql.format(path=secret.as_posix()), [source], LIMITS)
    assert secret.read_text() == "a,b\nsecret,1\n"
    assert len(run_query("SELECT * FROM orders", [source], Limits(10, 200, 50)).rows) == 8


def test_runaway_queries_are_stopped(source: Source) -> None:
    endless = "SELECT count(*) FROM range(10000000) a, range(10000000) b, orders"
    with pytest.raises(QueryFailed, match=r"longer than 0\.5 seconds"):
        run_query(endless, [source], Limits(0.5, 200, 5))
    with pytest.raises(QueryFailed, match=r"(?i)memory"):
        run_query("SELECT list(a.range) FROM range(100000000) a, orders", [source], LIMITS)


def test_rows_are_capped_and_values_are_plain(source: Source) -> None:
    result = run_query("SELECT id, price FROM orders ORDER BY id", [source], LIMITS)
    assert (result.columns, len(result.rows), result.truncated) == (["id", "price"], 5, True)
    assert result.rows[0] == [1, "1.5"]
    values = run_query(
        "SELECT 0.1::DOUBLE + 0.2::DOUBLE, 1 / 0, NULL, true, DATE '2024-01-02',"
        " TIMESTAMP '2024-01-02 03:04:05', [1, 2], repeat('x', 1000)",
        [],
        LIMITS,
    )
    [row] = values.rows
    assert row[:7] == [0.3, "inf", None, True, "2024-01-02", "2024-01-02 03:04:05", "[1, 2]"]
    assert len(str(row[7])) == 300


def test_wide_tables_still_fit_in_the_prompt() -> None:
    columns = [
        ColumnInfo(
            name=f"column_{n}",
            original="x" * 20,
            type="VARCHAR",
            examples=["y" * 40] * 12,
            all_values=True,
        )
        for n in range(500)
    ]
    info = TableInfo(name="wide", stored_as="t0", sheet=None, row_count=1, columns=columns)
    tables = [Table("f", "f.csv", info, Path("x"))] * 4
    cards = table_cards(tables)
    assert len(cards) == 4
    assert sum(map(len, cards)) < MAX_CARD_CHARS + 200
    assert "column_0" in cards[0]
