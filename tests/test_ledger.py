"""The row and pointer files go through the same line split as the transcript."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from recallproof import load_memory_rows
from recallproof.ledger import LedgerError, PointerRecord, load_index, write_index


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_read_jsonl_accepts_unicode_line_separators(tmp_path: Path, separator: str):
    text = f"alpha{separator}beta"
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps({"row_id": "r1", "text": text}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    rows = load_memory_rows(memory)

    assert [row.text for row in rows] == [text]


def test_one_row_per_line_still_counts_the_file_lines(tmp_path: Path):
    """A separator inside one row must not split it into two rows."""
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        "\n".join(
            [
                json.dumps({"row_id": "r1", "text": "a\u2028b"}, ensure_ascii=False),
                json.dumps({"row_id": "r2", "text": "plain"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    rows = load_memory_rows(memory)

    assert [row.row_id for row in rows] == ["r1", "r2"]


def test_a_really_broken_line_still_fails_loudly(tmp_path: Path):
    memory = tmp_path / "rows.jsonl"
    memory.write_bytes(b'{"row_id": "r1", "text":\n')

    with pytest.raises(LedgerError, match="invalid JSON"):
        load_memory_rows(memory)


def test_pointer_index_shares_the_split(tmp_path: Path):
    pointers = tmp_path / "pointers.jsonl"
    pointers.write_text(
        json.dumps({"row_id": "r\u2028one", "source_ref": None}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )

    assert [record.row_id for record in load_index(pointers)] == ["r\u2028one"]


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_row_text_is_refused_at_load(tmp_path: Path, blank: str):
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps({"row_id": "r_ok", "text": "Ship it."})
        + "\n"
        + json.dumps({"row_id": "r_empty", "text": blank})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerError) as raised:
        load_memory_rows(memory)

    message = str(raised.value)
    assert str(memory) in message
    assert "row 2" in message
    assert "row text must not be empty" in message
    assert "\n" not in message


def test_load_memory_rows_rejects_duplicate_row_ids(tmp_path: Path):
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps({"row_id": "row_x", "text": "Alpha decision text"})
        + "\n"
        + json.dumps({"row_id": "row_x", "text": "Beta decision text"})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerError) as raised:
        load_memory_rows(memory)

    message = str(raised.value)
    assert str(memory) in message
    assert "row 2" in message
    assert "row_x" in message


def test_load_index_rejects_duplicate_row_ids(tmp_path: Path):
    pointers = tmp_path / "pointers.jsonl"
    pointers.write_text(
        '{"row_id": "row_x", "source_ref": null}\n'
        '{"row_id": "row_x", "source_ref": null}\n',
        encoding="utf-8",
    )

    with pytest.raises(LedgerError) as raised:
        load_index(pointers)

    message = str(raised.value)
    assert str(pointers) in message
    assert "record 2" in message
    assert "row_x" in message


def test_load_memory_rows_rejects_invalid_utf8(tmp_path: Path):
    memory = tmp_path / "rows.jsonl"
    memory.write_bytes(b'{"row_id": "r1", "text": "caf\xc3')

    with pytest.raises(LedgerError, match="cannot read") as raised:
        load_memory_rows(memory)
    assert str(memory) in str(raised.value)


def test_load_memory_rows_rejects_a_utf16_file(tmp_path: Path):
    memory = tmp_path / "rows.jsonl"
    memory.write_bytes('{"row_id": "r1", "text": "hello"}\n'.encode("utf-16"))

    with pytest.raises(LedgerError, match="cannot read"):
        load_memory_rows(memory)


def test_load_index_rejects_invalid_utf8(tmp_path: Path):
    pointers = tmp_path / "pointers.jsonl"
    pointers.write_bytes(b'{"row_id": "r1", "source_ref": null}\n\xff\xfe')

    with pytest.raises(LedgerError, match="cannot read"):
        load_index(pointers)


def test_write_index_failure_preserves_the_previous_index(tmp_path: Path, monkeypatch):
    path = tmp_path / "pointers.jsonl"
    write_index(path, [PointerRecord(row_id="r1", source_ref=None)])
    previous = path.read_bytes()

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("recallproof.ledger.os.replace", disk_full)

    with pytest.raises(LedgerError, match="cannot write") as raised:
        write_index(path, [PointerRecord(row_id="r2", source_ref=None)])

    assert str(path) in str(raised.value)
    assert path.read_bytes() == previous
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_index_staging_failure_preserves_the_previous_index(tmp_path: Path, monkeypatch):
    path = tmp_path / "pointers.jsonl"
    write_index(path, [PointerRecord(row_id="r1", source_ref=None)])
    previous = path.read_bytes()

    def fail_fsync(fd):
        raise OSError("input/output error")

    monkeypatch.setattr("recallproof.ledger.os.fsync", fail_fsync)

    with pytest.raises(LedgerError, match="cannot write"):
        write_index(path, [PointerRecord(row_id="r2", source_ref=None)])

    assert path.read_bytes() == previous
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_index_replaces_the_file(tmp_path: Path):
    path = tmp_path / "nested" / "pointers.jsonl"
    written = write_index(
        path,
        [
            PointerRecord(row_id="r1", source_ref=None),
            PointerRecord(row_id="r2", source_ref=None),
        ],
    )
    assert written == 2
    assert path.stat().st_mode & 0o7777 != 0o600

    path.chmod(0o640)
    replaced = write_index(path, [PointerRecord(row_id="r3", source_ref=None)])

    assert replaced == 1
    assert [record.row_id for record in load_index(path)] == ["r3"]
    assert path.stat().st_mode & 0o7777 == 0o640
    assert list(path.parent.glob("*.tmp")) == []
