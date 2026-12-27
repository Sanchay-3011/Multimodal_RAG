import datetime
import io
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pytest

from app.ingestion.detect import ValidationFailed
from app.ingestion.document import TableInfo
from app.ingestion.tables import NotTabular, load_tables


class Loaded:
    def __init__(self, path: Path, tables: list[TableInfo]) -> None:
        self.path = path
        self.tables = tables

    def rows(self, table: int = 0) -> list[tuple[Any, ...]]:
        with duckdb.connect(str(self.path), read_only=True) as conn:
            return conn.execute(f"SELECT * FROM t{table}").fetchall()  # noqa: S608

    def types(self, table: int = 0) -> dict[str, str]:
        return {column.name: column.type for column in self.tables[table].columns}


def load(tmp_path: Path, name: str, content: bytes) -> Loaded:
    source = tmp_path / "raw"
    source.write_bytes(content)
    target = tmp_path / "out.duckdb"
    target.unlink(missing_ok=True)
    return Loaded(target, load_tables(source, name.rsplit(".")[-1], name, target))


def excel(sheets: dict[str, Any]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.worksheets[0])
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def column(tmp_path: Path, *values: str, name: str = "x", delimiter: str = ",") -> tuple[str, Any]:
    """Load one column next to a filler column. Return its type and first value."""
    rows = [f'n{delimiter}"{name}"', *(f'a{delimiter}"{value}"' for value in values)]
    loaded = load(tmp_path, "t.csv", "\n".join(rows).encode())
    return list(loaded.types().values())[1], loaded.rows()[0][1]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (("1", "22", "-3"), ("BIGINT", 1)),
        (("1.50", "2"), ("DECIMAL(18,2)", Decimal("1.50"))),
        (("1,234.50", "7"), ("DECIMAL(18,2)", Decimal("1234.50"))),
        (("1.234,50", "7"), ("DECIMAL(18,2)", Decimal("1234.50"))),
        (("$1,200", "$3"), ("BIGINT", 1200)),
        (("5%", "10%"), ("BIGINT", 5)),
        (("5%", "$10"), ("VARCHAR", "5%")),
        (("7", "N/A", "9"), ("BIGINT", 7)),
        (("x", "N/A"), ("VARCHAR", "x")),
        (("0.123456789", "2"), ("DOUBLE", 0.123456789)),
        (("00501", "10001"), ("VARCHAR", "00501")),
        (("+4712345678", "4799999999"), ("VARCHAR", "+4712345678")),
        (("12345678901234567890", "1"), ("VARCHAR", "12345678901234567890")),
        (("true", "FALSE"), ("BOOLEAN", True)),
        (("2024-01-31", "2024-02-01"), ("DATE", datetime.date(2024, 1, 31))),
        (("31.12.2024", "01.02.2024"), ("DATE", datetime.date(2024, 12, 31))),
        (("31/12/2024", "01/02/2024"), ("DATE", datetime.date(2024, 12, 31))),
        (("12/31/2024", "01/02/2024"), ("DATE", datetime.date(2024, 12, 31))),
        (("03/04/2024", "01/02/2024"), ("VARCHAR", "03/04/2024")),
        (
            ("2024-01-31 10:30", "2024-02-01 00:00"),
            ("TIMESTAMP", datetime.datetime(2024, 1, 31, 10, 30)),
        ),
        (("1.5e-05", "2.5"), ("DOUBLE", 1.5e-05)),
        (("1E5", "2E7"), ("VARCHAR", "1E5")),
        (("-$5", "$1.50"), ("DECIMAL(18,2)", Decimal("-5.00"))),
        (("4", "#DIV/0!"), ("BIGINT", 4)),
        (("1", "two"), ("VARCHAR", "1")),
    ],
)
def test_types(tmp_path: Path, values: tuple[str, ...], expected: tuple[str, Any]) -> None:
    assert column(tmp_path, *values) == expected


def test_type_hints_from_the_context(tmp_path: Path) -> None:
    assert column(tmp_path, "1,234", "2,500")[1] == 1234
    assert column(tmp_path, "1,234", "2,500", delimiter=";")[1] == Decimal("1.234")
    assert column(tmp_path, "10001", "20002", name="Zip Code") == ("VARCHAR", "10001")


def test_ambiguous_dates_say_so(tmp_path: Path) -> None:
    loaded = load(tmp_path, "t.csv", b"a,day\nx,03/04/2024\ny,05/06/2024\n")
    assert "day first or month first" in loaded.tables[0].describe()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_european_csv_in_any_encoding(tmp_path: Path, encoding: str) -> None:
    text = "Navn;Bel\u00f8p;Dato\r\n\u00c5se;1.234,50;31.12.2024\r\nBo;2,00;01.01.2025\r\n"
    loaded = load(tmp_path, "salg.csv", text.encode(encoding))
    assert list(loaded.types()) == ["navn", "bel\u00f8p", "dato"]
    assert loaded.rows()[0] == ("\u00c5se", Decimal("1234.50"), datetime.date(2024, 12, 31))


def test_awkward_headings(tmp_path: Path) -> None:
    text = b"Order ID,orderDate,Amount (EUR),Amount (EUR),,2024,order\n1,x,2,3,4,5,6\n"
    [table] = load(tmp_path, "t.csv", text).tables
    assert [c.name for c in table.columns] == [
        "order_id",
        "order_date",
        "amount_eur",
        "amount_eur_2",
        "column_5",
        "c_2024",
        "order_",
    ]
    assert table.columns[2].original == "Amount (EUR)"


def test_csv_without_headings(tmp_path: Path) -> None:
    loaded = load(tmp_path, "t.csv", b"1,Ann,3.5\n2,Bo,4.5\n")
    assert list(loaded.types()) == ["column_1", "column_2", "column_3"]
    assert len(loaded.rows()) == 2


def test_titles_totals_and_notes_are_left_out(tmp_path: Path) -> None:
    rows = [
        ["ACME sales export"],
        [],
        ["Region", "Item", 2023, 2024],
        *[["North", f"item {n}", n, 10] for n in range(20)],
        ["Total", None, 190, 200],
        [],
        ["Source: finance system"],
    ]
    loaded = load(tmp_path, "report.xlsx", excel({"Data": rows}))
    [table] = loaded.tables
    assert table.name == "report"
    assert table.sheet == "Data"
    assert list(loaded.types()) == ["region", "item", "c_2023", "c_2024"]
    assert table.row_count == len(loaded.rows()) == 20
    assert table.skipped_rows == [
        "ACME sales export",
        "Total | 190 | 200",
        "Source: finance system",
    ]


def test_excel_sheets_and_cell_types(tmp_path: Path) -> None:
    orders = [["ID", "Zip", "Day", "Paid", "Price"]] + [
        [n, f"00{n}01", datetime.date(2024, 1, n), n % 2 == 0, 1.25] for n in range(1, 4)
    ]
    content = excel({"Orders": orders, "Empty": [], "People": [["Name", "Age"], ["Ann", 40]]})
    loaded = load(tmp_path, "shop.xlsx", content)
    assert [table.name for table in loaded.tables] == ["shop_orders", "shop_people"]
    assert loaded.rows(0)[0] == (1, "00101", datetime.date(2024, 1, 1), False, Decimal("1.25"))
    assert loaded.rows(1) == [("Ann", 40)]


def test_small_excel_numbers_stay_numbers(tmp_path: Path) -> None:
    loaded = load(tmp_path, "t.xlsx", excel({"S": [["a", "b"], ["x", 0.00001], ["y", 2.5]]}))
    assert float(loaded.rows()[0][1]) == 0.00001


def test_quotes_newlines_and_short_rows(tmp_path: Path) -> None:
    loaded = load(tmp_path, "t.csv", b'a,b,c\n"x, ""y""\nz",2,3\nshort,5\n')
    assert loaded.rows() == [('x, "y"\nz', 2, 3), ("short", 5, None)]


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("t.csv", b"a,b\n1,2\n1,2,3\n" + b"1,2\n" * 60 + b"1,2,3,4\n", "uneven_rows"),
        ("t.csv", b"a,b\n", "no_rows"),
        ("t.csv", ",".join("x" * 501).encode() + b"\n", "too_many_columns"),
        ("t.json", b'[{"a": 1},', "corrupt_file"),
        ("t.parquet", b"PAR1 broken PAR1", "corrupt_file"),
        ("t.xlsx", b"not a workbook", "corrupt_file"),
    ],
)
def test_unusable_files(tmp_path: Path, name: str, content: bytes, code: str) -> None:
    with pytest.raises(ValidationFailed) as caught:
        load(tmp_path, name, content)
    assert caught.value.code == code
    assert [path.name for path in tmp_path.iterdir()] == ["raw"]  # nothing half-made is left


def test_json_objects_are_spread_out(tmp_path: Path) -> None:
    content = b"""[{"id": 1, "zip": "00501", "customer": {"name": "Ann", "city": "Oslo"},
                    "tags": ["a"]},
                   {"id": 2, "zip": "10001", "customer": {"name": "Bo", "city": null},
                    "tags": []}]"""
    loaded = load(tmp_path, "t.json", content)
    assert list(loaded.types()) == ["id", "zip", "customer_name", "customer_city", "tags"]
    assert loaded.rows()[0] == (1, "00501", "Ann", "Oslo", '["a"]')


def test_json_with_a_wrapper(tmp_path: Path) -> None:
    loaded = load(tmp_path, "api.json", b'{"next": null, "users": [{"id": 1}, {"id": 2}]}')
    assert [(t.name, t.row_count) for t in loaded.tables] == [("api_users", 2)]


@pytest.mark.parametrize("content", [b'{"name": "x", "deep": {"a": 1}}', b"[1, 2, 3]", b'["a"]'])
def test_irregular_json_is_not_a_table(tmp_path: Path, content: bytes) -> None:
    with pytest.raises(NotTabular):
        load(tmp_path, "t.json", content)


def test_parquet_keeps_its_types(tmp_path: Path) -> None:
    source = tmp_path / "x.parquet"
    query = "SELECT 1 AS \"Order ID\", DATE '2024-01-01' AS day, 'x' AS s"
    duckdb.sql(f"COPY ({query}) TO '{source.as_posix()}' (FORMAT parquet)")
    loaded = load(tmp_path, "t.parquet", source.read_bytes())
    assert loaded.types() == {"order_id": "INTEGER", "day": "DATE", "s": "VARCHAR"}


def test_card_lists_values_and_ranges(tmp_path: Path) -> None:
    rows = "".join(f"{n},{'paid' if n % 2 else 'open'},name {n}\n" for n in range(1, 31))
    [table] = load(tmp_path, "My Orders.csv", f"ID,Status,Who\n{rows}".encode()).tables
    card = table.describe()
    assert "Table my_orders (30 rows)" in card
    assert '- id BIGINT "ID", examples: 1 to 30' in card
    assert "values: open | paid" in card
    assert "name 30" not in card or card.count("name ") <= 3


def test_cards_do_not_list_personal_data(tmp_path: Path) -> None:
    rows = "".join(f"Person {n},0{n}2345678,{'a' if n % 2 else 'b'}\n" for n in range(1, 9))
    [table] = load(tmp_path, "t.csv", f"Name,Phone,Kind\n{rows}".encode()).tables
    assert [len(column.examples) for column in table.columns] == [3, 3, 2]
    assert [column.all_values for column in table.columns] == [False, False, True]


def test_cards_say_how_many_cells_are_empty(tmp_path: Path) -> None:
    [table] = load(tmp_path, "t.csv", b"id,fault\n1,E17\n2,\n3,E17\n4,\n").tables
    assert [column.empty for column in table.columns] == [0, 2]
    assert "- fault VARCHAR, values: E17, empty in 2 rows" in table.describe()
