import io
from pathlib import Path

import pytest
from docling.datamodel.base_models import DocumentStream
from docling.document_converter import DocumentConverter

import app.ingestion.parse as parse
from app.ingestion.chunk import chunk_document
from app.ingestion.detect import ValidationFailed
from app.ingestion.document import Chunk
from app.ingestion.parse import DocumentParser, ParserConfig, decode_text
from tests import fakes
from tests.fakes import WordTokenizer

CONFIG = ParserConfig("unused", 50, 10)


def chunks(name: str, content: str) -> list[Chunk]:
    stream = DocumentStream(name=name, stream=io.BytesIO(content.encode()))
    document = DocumentConverter().convert(stream).document
    return chunk_document(document, WordTokenizer(), has_pages=False)


def test_chunks_follow_headings() -> None:
    result = chunks("a.md", "# Guide\n\n## Setup\n\nInstall it.\n\n## Use\n\nRun it.\n")
    assert [(chunk.heading_path, chunk.text) for chunk in result] == [
        (["Guide", "Setup"], "Install it."),
        (["Guide", "Use"], "Run it."),
    ]
    assert [chunk.index for chunk in result] == [0, 1]
    assert result[0].indexed_text("manual.md") == "manual > Guide > Setup\n\nInstall it."


def test_long_text_is_split_within_the_limit() -> None:
    result = chunks("a.md", "# T\n\n" + " ".join(f"Sentence number {n}." for n in range(100)))
    assert len(result) > 3
    assert all(len(chunk.text.split()) <= 50 for chunk in result)
    assert "number 99." in result[-1].text


def test_split_tables_repeat_their_header() -> None:
    rows = "\n".join(f"| P{n} | {n * 10} |" for n in range(40))
    result = chunks("a.md", f"# Parts\n\n| Part | Price |\n|---|---|\n{rows}\n")
    assert len(result) > 1
    for chunk in result:
        assert "Part" in chunk.text.splitlines()[0]
        assert "Price" in chunk.text.splitlines()[0]
    assert sum(chunk.text.count("| P") for chunk in result) >= 40


def test_html_cannot_load_other_files(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    [chunk] = chunks("a.html", f'<p>Hi</p><img src="{secret.as_uri()}"><iframe src="{secret}">')
    assert "TOPSECRET" not in chunk.text


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_decode_text(encoding: str) -> None:
    assert decode_text("Jos\u00e9 paid 5 \u20ac".encode(encoding)) == "Jos\u00e9 paid 5 \u20ac"


@pytest.mark.parametrize(
    ("child", "timeout", "code"),
    [(fakes.crash, 60, "parse_failed"), (fakes.hang, 1, "parse_timeout")],
)
def test_broken_child_process_fails_one_file(
    child: object, timeout: float, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parse, "_serve", child)
    parser = DocumentParser(CONFIG, timeout)
    for _ in range(2):  # the second file gets a fresh process
        with pytest.raises(ValidationFailed) as caught:
            parser.parse(Path("x"), "pdf", "x.pdf", Path("unused"), Path("unused"))
        assert caught.value.code == code
        assert parser._process is None


def test_bad_pdfs_are_rejected_early(tmp_path: Path) -> None:
    path = tmp_path / "broken"
    path.write_bytes(b"%PDF-1.7\nnot really")
    with pytest.raises(ValidationFailed) as caught:
        parse._check_pdf(path, 10)
    assert caught.value.code == "corrupt_file"


def test_tables_load_in_the_child_process(tmp_path: Path) -> None:
    source, target = tmp_path / "raw", tmp_path / "out.duckdb"
    source.write_bytes(b"id,name\n1,Ann\n2,Bo\n")
    parser = DocumentParser(CONFIG, 60)
    try:
        parsed = parser.parse(source, "csv", "people.csv", target, tmp_path / "img")
        assert parsed.tables and parsed.tables[0].row_count == 2
        assert parsed.chunks[0].modality == "table"
        assert target.exists()
        source.write_bytes(b"id,name\n")
        with pytest.raises(ValidationFailed) as caught:
            parser.parse(source, "csv", "people.csv", target, tmp_path / "img")
        assert caught.value.code == "no_rows"
    finally:
        parser.close()
