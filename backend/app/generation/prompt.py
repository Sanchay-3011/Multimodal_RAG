import json
from collections.abc import Sequence

from app.generation.evidence import Images, pictures
from app.ingestion.segments import clock
from app.llm.groq import Message
from app.prompts import load_prompt
from app.retrieval.tables import Table, TableAnswer, table_cards
from app.storage.vectors import Passage

HISTORY_TURNS = 6
HISTORY_CHARS = 1500
ROUTE_PASSAGE_CHARS = 200


def rewrite_messages(question: str, history: list[Message]) -> list[Message]:
    conversation = [
        {"role": turn.role, "content": turn.content[:HISTORY_CHARS]}
        for turn in history[-HISTORY_TURNS:]
    ]
    content = (
        f"Conversation (JSON):\n{json.dumps(conversation, ensure_ascii=False)}\n\n"
        f"Last question (JSON):\n{json.dumps(question, ensure_ascii=False)}"
    )
    return [Message("system", load_prompt("rewrite")), Message("user", content)]


def answer_messages(
    question: str, passages: list[Passage], images: Images | None = None
) -> list[Message]:
    """Passages are JSON strings, so their text can't close its own delimiters."""
    lines = [
        json.dumps({"passage": number, **_passage(item, images)}, ensure_ascii=False)
        for number, item in enumerate(passages, start=1)
    ]
    content = "Passages (JSON, one per line):\n" + "\n".join(lines) + f"\n\nQuestion:\n{question}"
    return [Message("system", load_prompt("answer")), _with_images(content, images)]


def sql_messages(
    question: str,
    cards: Sequence[str],
    failures: Sequence[tuple[str, str]],
    passages: Sequence[Passage] = (),
) -> list[Message]:
    """Ask for a query. Failures are earlier queries with the reason each didn't work."""
    lines = [json.dumps({"table": card}, ensure_ascii=False) for card in cards]
    content = "Tables (JSON, one per line):\n" + "\n".join(lines) + f"\n\nQuestion:\n{question}"
    if passages:
        lines = [json.dumps(_passage(item), ensure_ascii=False) for item in passages]
        content += "\n\nPassages that may name what to look up (JSON):\n" + "\n".join(lines)
    if failures:
        tried = [json.dumps({"sql": sql, "error": error}) for sql, error in failures]
        content += "\n\nThese queries failed. Write a corrected one:\n" + "\n".join(tried)
    return [Message("system", load_prompt("sql")), Message("user", content)]


def table_answer_messages(question: str, answer: TableAnswer) -> list[Message]:
    result = json.dumps(_result(answer), ensure_ascii=False)
    content = f"Result 1 (JSON):\n{result}\n\nQuestion:\n{question}"
    return [Message("system", load_prompt("table_answer")), Message("user", content)]


def combined_answer_messages(
    question: str, sources: Sequence[Passage | TableAnswer], images: Images | None = None
) -> list[Message]:
    lines = [
        json.dumps(
            {
                "source": number,
                **(_passage(item, images) if isinstance(item, Passage) else _result(item)),
            },
            ensure_ascii=False,
        )
        for number, item in enumerate(sources, start=1)
    ]
    content = "Sources (JSON, one per line):\n" + "\n".join(lines) + f"\n\nQuestion:\n{question}"
    return [Message("system", load_prompt("combined_answer")), _with_images(content, images)]


def route_messages(
    question: str, tables: list[Table], passages: Sequence[Passage]
) -> list[Message]:
    cards = [json.dumps({"table": card}, ensure_ascii=False) for card in table_cards(tables)]
    found = [
        json.dumps(
            {
                "document": item.file_name,
                "section": " > ".join(item.heading_path),
                "text": item.text[:ROUTE_PASSAGE_CHARS],
            },
            ensure_ascii=False,
        )
        for item in passages
    ]
    content = (
        "Tables (JSON, one per line):\n"
        + "\n".join(cards)
        + "\n\nBest matches in the documents (JSON, one per line):\n"
        + "\n".join(found)
        + f"\n\nQuestion:\n{question}"
    )
    return [Message("system", load_prompt("route")), Message("user", content)]


def _with_images(content: str, images: Images | None) -> Message:
    return Message("user", content, tuple((images or {}).values()))


def _time(item: Passage) -> dict[str, str]:
    if item.start_ms is None or item.end_ms is None:
        return {}
    return {"time": f"{clock(item.start_ms)} to {clock(item.end_ms)}"}


def _passage(item: Passage, images: Images | None = None) -> dict[str, object]:
    order = list(images or {})
    attached = [order.index(name) + 1 for name in pictures(item) if name in order]
    return {
        **({"attached_images": attached} if attached else {}),
        **_time(item),
        "file": item.file_name,
        "section": " > ".join(item.heading_path),
        "text": item.text,
    }


def _result(answer: TableAnswer) -> dict[str, object]:
    notes = {
        f"{table.info.name}.{column.name}": column.note
        for table in answer.tables
        for column in table.info.columns
        if column.note
    }
    return {
        "query": answer.sql,
        "column_notes": notes,
        "columns": answer.result.columns,
        "rows": answer.result.rows,
        "more_rows": answer.result.truncated,
    }
