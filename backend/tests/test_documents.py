"""Real files through the real parser. Skipped until the models have been downloaded."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from huggingface_hub import try_to_load_from_cache

from app.ingestion.document import Chunk
from app.ingestion.parse import DocumentParser, ParserConfig

CORPUS = Path(__file__).parents[1] / "evals" / "corpus"
TOKENIZER = "Qwen/Qwen3-Embedding-0.6B"


@pytest.fixture(scope="module")
def parser() -> Iterator[DocumentParser]:
    if not isinstance(try_to_load_from_cache(TOKENIZER, "tokenizer.json"), str):
        pytest.skip("models are not downloaded yet")
    parser = DocumentParser(ParserConfig(TOKENIZER, 512, 500), 300)
    yield parser
    parser.close()


def find(chunks: list[Chunk], text: str) -> Chunk:
    [chunk] = [chunk for chunk in chunks if text in chunk.text]
    return chunk


def test_pdf_keeps_pages_and_parent_headings(parser: DocumentParser) -> None:
    parsed = parser.parse(CORPUS / "pump-manual.pdf", "pdf", "pump-manual.pdf", Path("unused"))
    assert parsed.page_count == 5
    chunk = find(parsed.chunks, "22 newton metres")
    assert chunk.page == 3
    assert chunk.heading_path == ["HX-350 pump", "Installation"]
    assert "E71" in find(parsed.chunks, "Firmware checksum error").text


def test_scan_is_read_with_ocr(parser: DocumentParser) -> None:
    parsed = parser.parse(
        CORPUS / "calibration-scan.pdf", "pdf", "calibration-scan.pdf", Path("unused")
    )
    assert "HC-88213" in find(parsed.chunks, "0.04 bar").text


def test_office_files(parser: DocumentParser) -> None:
    handbook = parser.parse(
        CORPUS / "employee-handbook.docx", "docx", "employee-handbook.docx", Path("unused")
    )
    assert handbook.page_count is None
    assert find(handbook.chunks, "| Japan").heading_path[-1] == "Daily allowance"
    deck = parser.parse(CORPUS / "q3-review.pptx", "pptx", "q3-review.pptx", Path("unused"))
    assert (deck.page_count, find(deck.chunks, "up 21 percent").page) == (6, 2)
