"""Re-derivation must be a property of the files, not of the moment it ran.

These tests are the m1 gate in pytest form: a pinned pointer re-derives
byte-identically across runs, and every way of losing that property produces
``NOT_DERIVABLE`` rather than a guess.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from recallproof import (
    MemoryRow,
    Verdict,
    build_index,
    challenge,
    load_memory_rows,
    load_transcript,
    pin,
    rederive,
)
from recallproof.spike import (
    ABSTRACTIVE_TEXT,
    COUNTERFEIT_TEXT,
    EXTRACTIVE_TEXT,
    write_fixture,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SESSION = REPO_ROOT / "examples" / "session.jsonl"
MEMORY = REPO_ROOT / "examples" / "memory_rows.jsonl"


@pytest.fixture(scope="module")
def transcript():
    return load_transcript(SESSION)


@pytest.fixture(scope="module")
def derived_ref(transcript):
    row = load_memory_rows(MEMORY)[0]
    source_ref = pin(transcript, row)
    assert source_ref is not None
    return row, source_ref


def test_extractive_row_rederives_byte_identically_100_times(transcript, derived_ref):
    """The gate: same inputs, same verdict, every single run."""
    row, source_ref = derived_ref
    digests = set()
    for _ in range(100):
        fresh = load_transcript(SESSION)
        derivation = rederive(fresh.events, source_ref, row.text)
        assert derivation.verdict is Verdict.DERIVED
        assert derivation.reproduced == row.text
        digests.add(
            json.dumps(
                {
                    "verdict": derivation.verdict.value,
                    "span": derivation.span,
                    "uuid": derivation.event.uuid,
                    "sha256": derivation.event.sha256,
                },
                sort_keys=True,
            )
        )
    assert len(digests) == 1


def test_span_is_a_slice_of_the_pinned_block(transcript, derived_ref):
    row, source_ref = derived_ref
    event = transcript.event(source_ref.line_index, source_ref.block_index)
    assert event is not None
    start, end = source_ref.span
    assert event.text[start:end] == row.text
    assert len(event.sha256) == 64


def test_changed_line_fails_re_derivation(transcript, derived_ref):
    row, source_ref = derived_ref
    stale = source_ref.model_copy(update={"event_sha256": "0" * 64})
    derivation = rederive(transcript.events, stale, row.text)
    assert derivation.verdict is Verdict.NOT_DERIVABLE
    assert "changed since it was pinned" in derivation.reason


def test_shortened_span_fails_instead_of_matching_loosely(transcript, derived_ref):
    row, source_ref = derived_ref
    shifted = source_ref.model_copy(
        update={"span": (source_ref.span[0], source_ref.span[1] - 1)}
    )
    derivation = rederive(transcript.events, shifted, row.text)
    assert derivation.verdict is Verdict.NOT_DERIVABLE


def test_span_outside_the_block_fails(transcript, derived_ref):
    row, source_ref = derived_ref
    overrun = source_ref.model_copy(update={"span": (0, 10_000)})
    derivation = rederive(transcript.events, overrun, row.text)
    assert derivation.verdict is Verdict.NOT_DERIVABLE
    assert "outside a" in derivation.reason


def test_missing_event_fails(transcript, derived_ref):
    row, source_ref = derived_ref
    ghost = source_ref.model_copy(update={"line_index": 9_999})
    derivation = rederive(transcript.events, ghost, row.text)
    assert derivation.verdict is Verdict.NOT_DERIVABLE
    assert derivation.event is None


def test_wrong_uuid_fails(transcript, derived_ref):
    row, source_ref = derived_ref
    swapped = source_ref.model_copy(update={"source_uuid": "0" * 36})
    derivation = rederive(transcript.events, swapped, row.text)
    assert derivation.verdict is Verdict.NOT_DERIVABLE
    assert "is now" in derivation.reason


def test_derived_requires_the_row_text_to_be_compared(transcript, derived_ref):
    """``DERIVED`` is never returned without a byte-for-byte comparison.

    ``rederive`` has no way to answer "does this pointer still resolve?" without
    the row text, and a text that does not match the slice is not derived.
    """
    row, source_ref = derived_ref
    with pytest.raises(TypeError):
        rederive(transcript.events, source_ref)  # type: ignore[call-arg]
    assert (
        rederive(transcript.events, source_ref, f"{row.text} AND DELETE PROD.").verdict
        is Verdict.NOT_DERIVABLE
    )


def test_abstractive_row_is_never_pinned_even_when_its_text_is_verbatim(tmp_path: Path):
    """The index must not pin a row the verdict layer refuses to judge."""
    session = tmp_path / "session.jsonl"
    session.write_text(
        json.dumps(
            {
                "parentUuid": None,
                "type": "user",
                "uuid": "aaaa1111-0000-4000-8000-0000000000a1",
                "timestamp": "2026-10-19T09:00:00.000Z",
                "sessionId": "aaaa1111-2222-4333-8444-555566667777",
                "message": {"role": "user", "content": "Ship it."},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps(
            {
                "row_id": "abs_in_transcript",
                "text": "Ship it.",
                "derivation": "abstractive",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    transcript = load_transcript(session)
    row = load_memory_rows(memory)[0]
    assert transcript.locate(row.text) is not None  # the text is verbatim in the session
    assert pin(transcript, row) is None
    assert build_index(transcript, [row])[0].source_ref is None
    assert challenge(transcript, [row])[0].verdict is Verdict.UNSUPPORTED_DERIVATION


def test_abstractive_row_is_never_judged(tmp_path: Path):
    session, memory = write_fixture(tmp_path)
    transcript = load_transcript(session)
    rows = load_memory_rows(memory)
    verdicts = {item.row_id: item for item in challenge(transcript, rows)}
    abstractive = verdicts["fixture_abstractive"]
    assert abstractive.verdict is Verdict.UNSUPPORTED_DERIVATION
    assert abstractive.source_ref is None
    assert abstractive.span is None
    assert abstractive.text == ABSTRACTIVE_TEXT


def test_counterfeit_row_is_not_derivable(tmp_path: Path):
    session, memory = write_fixture(tmp_path)
    transcript = load_transcript(session)
    rows = load_memory_rows(memory)
    verdicts = {item.row_id: item for item in challenge(transcript, rows)}
    counterfeit = verdicts["fixture_counterfeit"]
    assert counterfeit.verdict is Verdict.NOT_DERIVABLE
    assert counterfeit.text == COUNTERFEIT_TEXT
    assert counterfeit.source_ref is None


def test_extractive_fixture_row_is_derivable(tmp_path: Path):
    session, memory = write_fixture(tmp_path)
    transcript = load_transcript(session)
    rows = load_memory_rows(memory)
    verdicts = {item.row_id: item for item in challenge(transcript, rows)}
    assert verdicts["fixture_derived"].verdict is Verdict.DERIVED
    assert verdicts["fixture_derived"].text == EXTRACTIVE_TEXT


def test_evidence_in_an_excluded_block_is_unsupported_not_guessed(tmp_path: Path):
    """A thinking block is not a memory-bearing event: say so, do not guess."""
    session = tmp_path / "session.jsonl"
    session.write_text(
        json.dumps(
            {
                "parentUuid": None,
                "type": "assistant",
                "uuid": "aaaa1111-0000-4000-8000-000000000001",
                "timestamp": "2026-10-19T09:00:00.000Z",
                "sessionId": "aaaa1111-2222-4333-8444-555566667777",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "the deploy target is eu-west-1"}
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps({"row_id": "r1", "text": "the deploy target is eu-west-1"}) + "\n",
        encoding="utf-8",
    )
    verdicts = challenge(load_transcript(session), load_memory_rows(memory))
    assert verdicts[0].verdict is Verdict.UNSUPPORTED_DERIVATION
    assert "excluded" in verdicts[0].reason


def test_pinned_index_reports_a_row_edited_after_indexing(transcript):
    """A row whose text was changed after indexing must fail, not silently match."""
    row = load_memory_rows(MEMORY)[0]
    records = build_index(transcript, [row])
    assert records[0].source_ref is not None

    tampered = row.model_copy(update={"text": "One transaction covers the enqueue path only"})
    verdicts = challenge(transcript, [tampered], records)
    assert verdicts[0].verdict is Verdict.NOT_DERIVABLE
    assert verdicts[0].pinned_by == "index"
    assert verdicts[0].source_ref is not None


def test_rederive_refuses_empty_expected_text(transcript, derived_ref):
    _, source_ref = derived_ref
    zero_span = source_ref.model_copy(update={"span": (0, 0)})

    derivation = rederive(transcript.events, zero_span, "")

    assert derivation.verdict is Verdict.NOT_DERIVABLE
    assert "nothing to compare" in derivation.reason


def test_blank_row_is_never_pinned(transcript):
    blank = MemoryRow.model_construct(
        row_id="r_empty", text="", derivation="extractive", source_ref=None
    )

    assert pin(transcript, blank) is None
    assert transcript.span_of(blank.text) is None


def test_non_empty_extractive_and_counterfeit_controls(tmp_path: Path):
    session = tmp_path / "session.jsonl"
    session.write_text(
        json.dumps(
            {
                "parentUuid": None,
                "type": "user",
                "uuid": "aaaa1111-0000-4000-8000-000000000001",
                "timestamp": "2026-11-26T09:00:00.000Z",
                "sessionId": "aaaa1111-2222-4333-8444-555566667777",
                "message": {
                    "role": "user",
                    "content": "Decision: the job queue moves to Postgres.",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    memory = tmp_path / "rows.jsonl"
    memory.write_text(
        json.dumps({"row_id": "r_ok", "text": "the job queue moves to Postgres"})
        + "\n"
        + json.dumps({"row_id": "r_fake", "text": "We agreed to keep Redis Streams."})
        + "\n",
        encoding="utf-8",
    )

    transcript = load_transcript(session)
    rows = load_memory_rows(memory)
    verdicts = {item.row_id: item for item in challenge(transcript, rows)}

    derived = verdicts["r_ok"]
    assert derived.verdict is Verdict.DERIVED
    assert derived.span == (10, 41)
    assert derived.event is not None
    assert derived.event.text[10:41] == derived.text

    counterfeit = verdicts["r_fake"]
    assert counterfeit.verdict is Verdict.NOT_DERIVABLE
    assert counterfeit.span is None
