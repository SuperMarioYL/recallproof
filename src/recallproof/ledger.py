"""The grounded memory row, and the sidecar pointer index that pins it.

A memory row is the unit under challenge. It is the same row a memory store
hands back — ``row_id`` plus the recalled ``text`` — with one addition: a
``derivation`` class saying whether the row claims to be an extractive slice of a
session event, or an AI-compressed abstraction.

The pointer index is a sidecar JSONL file. Each record carries the
:class:`SourceRef` for one row, referencing the session JSONL by
``line_index`` / ``source_uuid`` / ``event_sha256``. Nothing is written into
claude-mem's or mem0's SQLite stores: those stores are not opened, and the index
lives next to the memory export the user already has.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .transcript import Transcript, split_jsonl_lines

DerivationClass = Literal["extractive", "abstractive"]


class LedgerError(Exception):
    """A memory row file or pointer index could not be read."""


class SourceRef(BaseModel):
    """A replayable pointer to the session event a row was derived from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str
    source_uuid: str
    line_index: int = Field(ge=0)
    parent_depth: int = Field(ge=0)
    event_sha256: str = Field(min_length=64, max_length=64)
    block_index: int = Field(ge=0)
    span: tuple[int, int]
    derivation: Literal["extractive"] = "extractive"

    def describe(self) -> str:
        start, end = self.span
        return (
            f"line {self.line_index} block {self.block_index} "
            f"chars {start}:{end} uuid {self.source_uuid[:8]}"
        )


class MemoryRow(BaseModel):
    """A recalled row as exported by a memory store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    text: str
    derivation: DerivationClass = "extractive"
    source_ref: SourceRef | None = None

    @field_validator("text")
    @classmethod
    def _text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("row text must not be empty")
        return value

    @property
    def is_abstractive(self) -> bool:
        """Whether the row is an AI-compressed abstraction rather than a slice."""
        return self.derivation == "abstractive"


class PointerRecord(BaseModel):
    """One line of the sidecar pointer index."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    source_ref: SourceRef | None = None


def read_jsonl(path: str | Path) -> list[dict]:
    path = Path(path)
    try:
        raw_lines = split_jsonl_lines(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise LedgerError(f"cannot read {path}: {exc}") from exc
    rows: list[dict] = []
    for number, raw in enumerate(raw_lines, start=1):
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LedgerError(f"{path}:{number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise LedgerError(f"{path}:{number}: expected a JSON object")
        rows.append(record)
    return rows


def _validation_detail(exc: ValidationError) -> str:
    """Summarize a pydantic failure as one line: ``location: message``."""
    parts: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg", "")).removeprefix("Value error, ")
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts)


def load_memory_rows(path: str | Path) -> list[MemoryRow]:
    """Read memory rows from a JSONL export."""
    rows: list[MemoryRow] = []
    seen: dict[str, int] = {}
    for number, record in enumerate(read_jsonl(path), start=1):
        try:
            row = MemoryRow.model_validate(record)
        except ValidationError as exc:
            raise LedgerError(f"{path}: row {number}: {_validation_detail(exc)}") from exc
        if row.row_id in seen:
            raise LedgerError(
                f"{path}: row {number}: duplicate row_id {row.row_id!r} "
                f"(first seen at row {seen[row.row_id]})"
            )
        seen[row.row_id] = number
        rows.append(row)
    return rows


def load_index(path: str | Path) -> list[PointerRecord]:
    """Read a sidecar pointer index."""
    records: list[PointerRecord] = []
    seen: dict[str, int] = {}
    for number, record in enumerate(read_jsonl(path), start=1):
        try:
            item = PointerRecord.model_validate(record)
        except ValidationError as exc:
            raise LedgerError(f"{path}: record {number}: {_validation_detail(exc)}") from exc
        if item.row_id in seen:
            raise LedgerError(
                f"{path}: record {number}: duplicate row_id {item.row_id!r} "
                f"(first seen at record {seen[item.row_id]})"
            )
        seen[item.row_id] = number
        records.append(item)
    return records


def write_index(path: str | Path, records: Iterable[PointerRecord]) -> int:
    """Write a sidecar pointer index; returns the number of records written.

    The new index is staged in a sibling temporary file and moved into place
    with ``os.replace``, so a failed or interrupted write leaves the previous
    index untouched instead of truncating it.
    """
    path = Path(path)
    lines = [record.model_dump_json(exclude_none=False) for record in records]
    payload = "".join(f"{line}\n" for line in lines)
    try:
        existing_mode = path.stat().st_mode & 0o7777
    except OSError:
        existing_mode = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f"{path.name}.", suffix=".tmp", dir=path.parent
        )
    except OSError as exc:
        raise LedgerError(f"cannot write {path}: {exc}") from exc
    tmp_path = Path(tmp_name)
    try:
        # mkstemp creates 0600; match the destination (or the usual umask-derived
        # mode for a new file) so a shared pointer file keeps its permissions.
        if existing_mode is None:
            umask = os.umask(0)
            os.umask(umask)
            existing_mode = 0o666 & ~umask
        os.chmod(tmp_path, existing_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException as exc:
        tmp_path.unlink(missing_ok=True)
        if isinstance(exc, Exception):
            raise LedgerError(f"cannot write {path}: {exc}") from exc
        raise
    return len(lines)


def pin(transcript: Transcript, row: MemoryRow) -> SourceRef | None:
    """Resolve ``row`` to a replayable pointer, or ``None`` if it cannot be.

    Resolution is deliberately narrow: the row text must appear verbatim inside
    a single selected ``text`` block of a ``user`` / ``assistant`` record. If it
    does not, the row is not extractively derivable, and no pointer is invented.

    An abstractive row is never pinned even when its text happens to be verbatim
    in the transcript: the verdict layer refuses to judge it, so a pointer for it
    would be a pin nothing ever re-derives.
    """
    if row.is_abstractive or not row.text.strip():
        return None
    found = transcript.span_of(row.text)
    if found is None:
        return None
    event, span = found
    return SourceRef(
        session_id=event.session_id,
        source_uuid=event.uuid,
        line_index=event.line_index,
        parent_depth=event.parent_depth,
        event_sha256=event.sha256,
        block_index=event.block_index,
        span=span,
    )


def build_index(transcript: Transcript, rows: Iterable[MemoryRow]) -> list[PointerRecord]:
    """Pin every row; unresolved and abstractive rows are recorded with ``source_ref`` null."""
    return [PointerRecord(row_id=row.row_id, source_ref=pin(transcript, row)) for row in rows]
