from pathlib import Path

import pytest

from app.ingestion.detect import ACCEPTED_TYPES, ValidationFailed, validate_file
from tests.samples import PNG, VALID, ftyp, office


def check(
    tmp_path: Path, name: str, content: bytes, unpacked: int = 10_000_000, entries: int = 100
) -> str:
    path = tmp_path / "stored"
    path.write_bytes(content)
    extension = name.rsplit(".", 1)[1].lower()
    return validate_file(path, extension, max_unpacked_bytes=unpacked, max_archive_entries=entries)


def reject(tmp_path: Path, name: str, content: bytes, **limits: int) -> ValidationFailed:
    with pytest.raises(ValidationFailed) as caught:
        check(tmp_path, name, content, **limits)
    return caught.value


@pytest.mark.parametrize(("name", "content", "expected"), VALID, ids=[v[0] for v in VALID])
def test_valid_files(tmp_path: Path, name: str, content: bytes, expected: str) -> None:
    assert check(tmp_path, name, content) == expected


def test_every_supported_extension_has_a_sample() -> None:
    assert {name.rsplit(".", 1)[1].lower() for name, _, _ in VALID} | {"jpeg"} == set(
        ACCEPTED_TYPES
    )


@pytest.mark.parametrize(
    ("name", "content", "says"),
    [
        ("fake.pdf", PNG, "PNG"),
        ("fake.png", b"%PDF-1.7\n", "PDF"),
        ("fake.txt", b"%PDF-1.7\n", "PDF"),
        ("fake.csv", office("xl/workbook.xml"), "XLSX"),
        ("fake.docx", office("xl/workbook.xml"), "XLSX"),
        ("fake.docx", office("readme.txt"), "ZIP archive"),
        ("old.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 9, "password-protected"),
        ("fake.mp4", b"#EXTM3U\nfile:///etc/passwd\n", "PLAIN TEXT"),
        ("photo.jpg", ftyp(b"heic"), "HEIC"),
        ("program.txt", b"MZ\x90\x00\x03\x00", "not a recognised format"),
        ("program.pdf", b"MZ\x90\x00\x03\x00", "not a recognised format"),
        ("noise.txt", bytes(range(1, 32)) * 10, "not a recognised format"),
        ("prose.json", b"hello", "JSON"),
        ("prose.html", b"hello", "no HTML tags"),
    ],
)
def test_fake_extensions(tmp_path: Path, name: str, content: bytes, says: str) -> None:
    error = reject(tmp_path, name, content)
    assert error.code == "type_mismatch"
    assert says in error.message


def test_binary_data_late_in_a_text_file(tmp_path: Path) -> None:
    content = b"a,b\n" * 400_000 + b"\x00\x01"
    assert reject(tmp_path, "a.csv", content).code == "type_mismatch"


def test_text_that_resembles_signatures_is_still_text(tmp_path: Path) -> None:
    assert check(tmp_path, "a.csv", b"ID3,name\n1,x\n") == "csv"
    assert check(tmp_path, "a.csv", b"PAR1,name\n1,x\n") == "csv"


def test_truncated_office_file(tmp_path: Path) -> None:
    content = office("word/document.xml", b"x" * 1000)
    assert reject(tmp_path, "a.docx", content[:-30]).code == "corrupt_file"


def test_damaged_office_part(tmp_path: Path) -> None:
    content = bytearray(office("word/document.xml", bytes(range(256)) * 4))
    position = content.index(b"word/document.xml") + len("word/document.xml") + 20
    content[position] ^= 0xFF
    assert reject(tmp_path, "a.docx", bytes(content)).code == "corrupt_file"


def test_zip_bomb(tmp_path: Path) -> None:
    content = office("word/document.xml", b"\x00" * 5_000_000)
    assert len(content) < 20_000
    error = reject(tmp_path, "a.docx", content, unpacked=1_048_576)
    assert error.code == "archive_too_large"
    assert "1 MB" in error.message


def test_zip_bomb_that_lies_about_its_size(tmp_path: Path) -> None:
    size = 5_000_000
    content = office("word/document.xml", b"\x00" * size)
    lying = content.replace(size.to_bytes(4, "little"), (10).to_bytes(4, "little"))
    assert lying != content
    assert reject(tmp_path, "a.docx", lying, unpacked=1_048_576).code == "corrupt_file"


def test_too_many_archive_entries(tmp_path: Path) -> None:
    content = office("word/document.xml")
    assert reject(tmp_path, "a.docx", content, entries=1).code == "archive_too_large"
