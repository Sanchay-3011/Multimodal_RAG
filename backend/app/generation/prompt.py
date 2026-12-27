import json

from app.llm.groq import Message
from app.prompts import load_prompt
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
