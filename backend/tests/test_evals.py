"""The evals decide whether a change is good, so their own scoring is tested too."""

from pathlib import Path

from app.llm.caption import image_hash
from app.storage.vectors import Passage
from evals.captions import SavedCaptioner
from evals.run import HERE, Golden, Reply, load_golden, load_tables, unsupported_numbers


def passage(text: str, start: int | None = None, end: int | None = None) -> Passage:
    return Passage(
        chunk_id="c",
        table_index=None,
        image=None,
        file_id="f",
        file_name="talk.mp4",
        text=text,
        indexed_text=text,
        heading_path=[],
        page=None,
        page_end=None,
        score=0.0,
        modality="video",
        chunk_index=0,
        keyframes=[],
        start_ms=start,
        end_ms=end,
    )


def test_a_recording_must_be_cited_at_the_right_time() -> None:
    item = Golden("x", "?", "talk.mp4", None, [], [], at=60)
    assert item.is_in(passage("", 50_000, 61_000))
    assert not item.is_in(passage("", 0, 60_000))
    assert not item.is_in(passage(""))


def test_numbers_without_a_source_are_reported() -> None:
    reply = Reply("In 2025 it was 1,250 bar [7], not 9.5.", [passage("1250 bar")], None, "", "")
    assert unsupported_numbers("What was it in 2025?", reply) == ["9.5"]


def test_saved_captions_are_used_and_groq_is_not_asked(tmp_path: Path) -> None:
    known, new = tmp_path / "a.jpg", tmp_path / "b.jpg"
    known.write_bytes(b"a")
    new.write_bytes(b"b")
    saved = tmp_path / "captions.json"
    saved.write_text(f'{{"vlm": {{"{image_hash(known)}": "a pump"}}}}', encoding="utf-8")
    found: dict[int, str] = {}
    captioner = SavedCaptioner(None, "vlm", saved, ask=False)
    assert captioner.describe([known], found.__setitem__) is None
    error = captioner.describe([new, known], found.__setitem__)
    assert error is not None and error.code == "no_caption"
    assert found == {0: "a pump", 1: "a pump"}


def test_golden_questions_name_real_files_and_are_unique() -> None:
    golden = load_golden()
    tables = [*load_tables("golden_tables.jsonl"), *load_tables("golden_mixed.jsonl")]
    ids = [item.id for item in golden] + [item.id for item in tables]
    assert len(ids) == len(set(ids)) >= 30
    named = {item.file for item in golden if item.file} | {f for item in tables for f in item.files}
    assert named <= {path.name for path in (HERE / "corpus").iterdir()}
    assert all(item.answer for item in golden if item.file)
