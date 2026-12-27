"""Real files through the real parser. Skipped until the models have been downloaded."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from docx import Document
from huggingface_hub import try_to_load_from_cache
from PIL import Image, ImageDraw, ImageFont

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


def test_pdf_keeps_pages_and_parent_headings(parser: DocumentParser, tmp_path: Path) -> None:
    parsed = parser.parse(
        CORPUS / "pump-manual.pdf", "pdf", "pump-manual.pdf", Path("unused"), tmp_path / "img"
    )
    assert parsed.page_count == 5
    chunk = find(parsed.chunks, "22 newton metres")
    assert chunk.page == 3
    assert chunk.heading_path == ["HX-350 pump", "Installation"]
    assert "E71" in find(parsed.chunks, "Firmware checksum error").text


def test_scan_is_read_with_ocr(parser: DocumentParser, tmp_path: Path) -> None:
    parsed = parser.parse(
        CORPUS / "calibration-scan.pdf",
        "pdf",
        "calibration-scan.pdf",
        Path("unused"),
        tmp_path / "img",
    )
    assert "HC-88213" in find(parsed.chunks, "0.04 bar").text


def test_office_files(parser: DocumentParser, tmp_path: Path) -> None:
    handbook = parser.parse(
        CORPUS / "employee-handbook.docx",
        "docx",
        "employee-handbook.docx",
        Path("unused"),
        tmp_path / "img",
    )
    assert handbook.page_count is None
    assert find(handbook.chunks, "| Japan").heading_path[-1] == "Daily allowance"
    deck = parser.parse(
        CORPUS / "q3-review.pptx", "pptx", "q3-review.pptx", Path("unused"), tmp_path / "img"
    )
    assert (deck.page_count, find(deck.chunks, "up 21 percent").page) == (6, 2)


def test_figures_and_larger_tables_are_taken_out(parser: DocumentParser, tmp_path: Path) -> None:
    picture = Image.new("RGB", (900, 300), "white")
    font = ImageFont.load_default(60)
    ImageDraw.Draw(picture).text((40, 100), "VALVE V-204 OPEN", fill="black", font=font)
    picture.save(tmp_path / "figure.png")
    Image.new("RGB", (40, 40), "red").save(tmp_path / "icon.png")
    document = Document()
    document.add_heading("Valves", 1)
    document.add_picture(str(tmp_path / "figure.png"))
    document.add_picture(str(tmp_path / "icon.png"))
    document.add_picture(str(tmp_path / "figure.png"))  # the same figure again
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Valve", "Turns"
    for number in range(12):
        cells = table.add_row().cells
        cells[0].text, cells[1].text = f"V-{number}", str(number)
    document.save(str(tmp_path / "valves.docx"))

    target = tmp_path / "valves.duckdb"
    parsed = parser.parse(tmp_path / "valves.docx", "docx", "valves.docx", target, tmp_path / "img")
    [image] = parsed.images
    assert "V-204" in image.text
    assert image.heading_path == ["Valves"]
    assert (tmp_path / image.name).exists()
    assert parsed.tables and parsed.tables[0].row_count == 12
    assert target.exists()
