import json
from collections.abc import Sequence

from app.llm.groq import Message
from app.prompts import load_prompt
from app.retrieval.tables import TableAnswer
from app.storage.vectors import Passage

HISTORY_TURNS = 6
HISTORY_CHARS = 1500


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


def answer_messages(question: str, passages: list[Passage]) -> list[Message]:
    """Passages are JSON strings, so their text can't close its own delimiters."""
    lines = [
        json.dumps(
            {
                "passage": number,
                "file": item.file_name,
                "section": " > ".join(item.heading_path),
                "text": item.text,
            },
            ensure_ascii=False,
        )
        for number, item in enumerate(passages, start=1)
    ]
    content = "Passages (JSON, one per line):\n" + "\n".join(lines) + f"\n\nQuestion:\n{question}"
    return [Message("system", load_prompt("answer")), Message("user", content)]


def sql_messages(
    question: str, cards: Sequence[str], failures: Sequence[tuple[str, str]]
) -> list[Message]:
    """Ask for a query. Failures are earlier queries with the reason each didn't work."""
    lines = [json.dumps({"table": card}, ensure_ascii=False) for card in cards]
    content = "Tables (JSON, one per line):\n" + "\n".join(lines) + f"\n\nQuestion:\n{question}"
    if failures:
        tried = [json.dumps({"sql": sql, "error": error}) for sql, error in failures]
        content += "\n\nThese queries failed. Write a corrected one:\n" + "\n".join(tried)
    return [Message("system", load_prompt("sql")), Message("user", content)]


def table_answer_messages(question: str, answer: TableAnswer) -> list[Message]:
    notes = {
        f"{table.info.name}.{column.name}": column.note
        for table in answer.tables
        for column in table.info.columns
        if column.note
    }
    result = {
        "query": answer.sql,
        "column_notes": notes,
        "columns": answer.result.columns,
        "rows": answer.result.rows,
        "more_rows": answer.result.truncated,
    }
    content = f"Result 1 (JSON):\n{json.dumps(result, ensure_ascii=False)}\n\nQuestion:\n{question}"
    return [Message("system", load_prompt("table_answer")), Message("user", content)]
