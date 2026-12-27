from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.generation.answer import SqlPlan
from app.generation.route import Route
from app.ingestion.tables import DocumentTable, load_document_tables
from app.llm.groq import LlmError
from app.worker import Worker
from tests.conftest import upload
from tests.fakes import FakeLlm
from tests.test_chat import Events, ask, text_of

SALES = b"customer,amount\nAcme,10\nZenith,90\nAcme,5\n"
CONTRACT = b"Acme pays within 30 days.\nZenith pays within 60 days.\nThe office is blue."
TOP = SqlPlan(
    can_answer=True,
    sql="SELECT customer, sum(amount) AS total FROM sales GROUP BY 1 ORDER BY 2 DESC LIMIT 1",
)


def route(name: str, order: str = "parallel", **more: object) -> Route:
    fields = {"table_question": "", "document_question": "", "tables": [], **more}
    return Route.model_validate({"route": name, "order": order, **fields})


@pytest.fixture
def mixed(client: TestClient, worker: Worker) -> TestClient:
    upload(client, "sales.csv", SALES)
    upload(client, "contract.txt", CONTRACT)
    while worker.run_once():
        pass
    return client


def citations(events: Events) -> list[str]:
    return [data["kind"] for name, data in events if name == "citation"]


def models(llm: FakeLlm) -> list[str]:
    return [model for model, _ in llm.calls]


def test_sql_route(mixed: TestClient, llm: FakeLlm) -> None:
    llm.replies = [route("sql"), TOP, ["Zenith [1]."]]
    events = ask(mixed, "top customer?", source="auto")
    assert models(llm) == ["router-model", "sql-model", "answer-model"]
    assert citations(events) == ["query"]
    assert events[-1][1]["route"] == "sql"


def test_vector_route(mixed: TestClient, llm: FakeLlm) -> None:
    llm.replies = [route("vector"), ["Blue [1]."]]
    events = ask(mixed, "office is blue?", source="auto")
    assert models(llm) == ["router-model", "answer-model"]
    assert (citations(events), events[-1][1]["route"]) == (["passage"], "vector")


def test_both_routes_share_one_answer(mixed: TestClient, llm: FakeLlm) -> None:
    llm.replies = [route("both"), TOP, ["Zenith leads [1]. It pays in 60 days [2]."]]
    events = ask(mixed, "Zenith pays within", source="auto")
    assert citations(events) == ["query", "passage"]
    assert events[-1][1]["status"] == "answered"
    sources = llm.calls[-1][1][1].content
    assert '"source": 1, "query"' in sources
    assert '"source": 2, "file": "contract.txt"' in sources


def test_documents_are_searched_for_what_the_tables_reveal(mixed: TestClient, llm: FakeLlm) -> None:
    first = route(
        "both", "tables_first", table_question="top customer?", document_question="pays within"
    )
    llm.replies = [first, TOP, ["60 days [2]."]]
    events = ask(mixed, "When does our top customer pay?", source="auto")
    [quote] = [data["quote"] for name, data in events if name == "citation"]
    assert quote == "Zenith pays within 60 days."
    assert "top customer?" in llm.calls[1][1][1].content


def test_tables_are_queried_for_what_the_documents_reveal(mixed: TestClient, llm: FakeLlm) -> None:
    llm.replies = [route("both", "documents_first"), TOP, ["90 [1]."]]
    ask(mixed, "Sales of whoever pays within 60 days?", source="auto")
    assert "Zenith pays within 60 days." in llm.calls[1][1][1].content


def test_one_kind_of_file_needs_no_routing(
    client: TestClient, worker: Worker, llm: FakeLlm
) -> None:
    upload(client, "sales.csv", SALES)
    worker.run_once()
    llm.replies = [TOP, ["Zenith [1]."]]
    assert ask(client, "top?", source="auto")[-1][1]["route"] == "sql"
    assert models(llm) == ["sql-model", "answer-model"]


def test_when_routing_or_sql_fails_the_rest_still_answers(mixed: TestClient, llm: FakeLlm) -> None:
    broken = SqlPlan(can_answer=True, sql="SELECT nope FROM sales")
    llm.replies = [LlmError("rate_limited", "Wait.", 9), *[broken] * 3, ["30 days [1]."]]
    events = ask(mixed, "Acme pays within?", source="auto")
    assert text_of(events) == "30 days [1]."
    assert events[-1][1]["route"] == "both"
    llm.replies = [route("both"), SqlPlan(can_answer=False, sql=""), ["30 days [1]."]]
    assert citations(ask(mixed, "Acme pays within?", source="auto")) == ["passage"]


def test_router_can_only_pick_tables_that_were_found(mixed: TestClient, llm: FakeLlm) -> None:
    llm.replies = [route("sql", tables=["salaries"]), TOP, ["Zenith [1]."]]
    assert ask(mixed, "top?", source="auto")[-1][1]["status"] == "answered"


def test_document_tables_are_loaded_when_large_and_clean(tmp_path: Path) -> None:
    body = [[f"P-{n}", str(n)] for n in range(12)]
    target = tmp_path / "x.duckdb"
    tables = [
        DocumentTable([["Part", "Stock"], *body], 3),
        DocumentTable([["Part", "Stock"], *body[:4]], 4),  # too small
        DocumentTable([["Part", ""], *body], 5),  # a heading is missing
        DocumentTable(body, 6),  # no headings at all
    ]
    [loaded] = load_document_tables(tables, "manual.pdf", target)
    assert (loaded.name, loaded.page, loaded.row_count) == ("manual_table_1", 3, 12)
    assert loaded.columns[1].type == "BIGINT"
    target.unlink()
    assert load_document_tables(tables[1:], "manual.pdf", target) == []
    assert list(tmp_path.iterdir()) == []
