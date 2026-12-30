"""The product surface: the verdict table's data, the JSON contract, the exits."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from recallproof import (
    PointerRecord,
    Verdict,
    build_index,
    challenge,
    exit_code,
    load_index,
    load_memory_rows,
    load_transcript,
    verdicts_payload,
    write_index,
)
from recallproof.cli import app, main
from recallproof.transcript import TranscriptError
from recallproof.transcript import load_transcript as load

REPO_ROOT = Path(__file__).resolve().parents[1]
SESSION = REPO_ROOT / "examples" / "session.jsonl"
MEMORY = REPO_ROOT / "examples" / "memory_rows.jsonl"
POINTERS = REPO_ROOT / "examples" / "pointers.jsonl"

runner = CliRunner()


def _flat(text: str) -> str:
    """One line, so an assertion does not depend on the terminal width.

    rich wraps a long error or check line at the console width; the sentence is
    still there, just split across lines.
    """
    return " ".join(text.split())


def _run_cli(monkeypatch, capsys, *args: str) -> tuple[int, str]:
    """Invoke the CLI entry point, which owns the short-error exit-2 boundary."""
    monkeypatch.setattr(sys, "argv", ["recallproof", *args])
    with pytest.raises(SystemExit) as raised:
        main()
    captured = capsys.readouterr()
    return raised.value.code, captured.out + captured.err


@pytest.fixture(scope="module")
def verdicts():
    return challenge(load_transcript(SESSION), load_memory_rows(MEMORY))


def _index_into(tmp_path: Path) -> Path:
    """Write the shipped rows into a pointer index in ``tmp_path``."""
    out = tmp_path / "pointers.jsonl"
    runner.invoke(app, ["index", "-s", str(SESSION), "-m", str(MEMORY), "-o", str(out)])
    return out


def test_sample_session_has_one_derived_and_one_not_derivable(verdicts):
    by_id = {item.row_id: item for item in verdicts}
    assert by_id["row_0001"].verdict is Verdict.DERIVED
    assert by_id["row_0002"].verdict is Verdict.NOT_DERIVABLE
    assert by_id["row_0003"].verdict is Verdict.UNSUPPORTED_DERIVATION


def test_derived_row_carries_its_event_and_span(verdicts):
    derived = next(item for item in verdicts if item.verdict is Verdict.DERIVED)
    assert derived.source_ref is not None
    assert derived.event is not None
    assert derived.span is not None
    assert derived.pin_label != "-"
    start, end = derived.span
    assert derived.event.text[start:end] == derived.text


def test_not_derivable_row_claims_no_source(verdicts):
    flagged = next(item for item in verdicts if item.verdict is Verdict.NOT_DERIVABLE)
    assert flagged.source_ref is None
    assert flagged.span is None
    assert flagged.pin_label == "-"


def test_exit_code_is_non_zero_when_a_row_is_flagged(verdicts):
    assert exit_code(verdicts) == 1
    assert exit_code([item for item in verdicts if item.ok]) == 0


def test_json_payload_is_a_stable_contract(verdicts):
    payload = verdicts_payload(verdicts, SESSION, MEMORY)
    assert payload["schema_version"] == 1
    assert payload["counts"] == {
        "DERIVED": 1,
        "NOT_DERIVABLE": 1,
        "UNSUPPORTED_DERIVATION": 1,
        "UNPINNED": 0,
    }
    assert json.loads(json.dumps(payload)) == payload
    derived = next(row for row in payload["rows"] if row["verdict"] == "DERIVED")
    assert derived["source_ref"]["span"] == list(derived["span"])
    assert derived["source_event"]["line_index"] == derived["source_ref"]["line_index"]
    assert len(derived["source_ref"]["event_sha256"]) == 64


def test_pointer_index_round_trips(tmp_path: Path):
    transcript = load_transcript(SESSION)
    rows = load_memory_rows(MEMORY)
    out = tmp_path / "pointers.jsonl"
    written = write_index(out, build_index(transcript, rows))
    assert written == len(rows)

    records = load_index(out)
    assert [record.row_id for record in records] == [row.row_id for row in rows]
    assert records[0].source_ref is not None
    assert records[1].source_ref is None
    assert records[2].source_ref is None

    # A pinned index reports an unpinned row as UNPINNED; fresh resolution
    # still reports that row as NOT_DERIVABLE.
    pinned = challenge(transcript, rows, records)
    fresh = challenge(transcript, rows)
    assert [item.verdict for item in pinned] == [
        Verdict.DERIVED,
        Verdict.UNPINNED,
        Verdict.UNSUPPORTED_DERIVATION,
    ]
    assert [item.verdict for item in fresh] == [
        Verdict.DERIVED,
        Verdict.NOT_DERIVABLE,
        Verdict.UNSUPPORTED_DERIVATION,
    ]


def test_shipped_pointer_index_matches_the_shipped_examples():
    transcript = load_transcript(SESSION)
    rows = load_memory_rows(MEMORY)
    shipped = load_index(POINTERS)
    assert [record.model_dump() for record in shipped] == [
        record.model_dump() for record in build_index(transcript, rows)
    ]


def test_cli_challenge_prints_the_table_and_exits_one():
    result = runner.invoke(app, ["challenge", "-s", str(SESSION), "-m", str(MEMORY)])
    assert result.exit_code == 1
    assert "DERIVED" in result.stdout
    assert "NOT_DERIVABLE" in result.stdout
    assert "UNSUPPORTED_DERIVATION" in result.stdout


def test_cli_challenge_json_is_parseable():
    result = runner.invoke(
        app, ["challenge", "-s", str(SESSION), "-m", str(MEMORY), "--json"]
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["counts"]["DERIVED"] == 1
    assert [row["row_id"] for row in payload["rows"]] == ["row_0001", "row_0002", "row_0003"]


def test_cli_index_then_rederive(tmp_path: Path):
    out = tmp_path / "pointers.jsonl"
    indexed = runner.invoke(
        app, ["index", "-s", str(SESSION), "-m", str(MEMORY), "-o", str(out)]
    )
    assert indexed.exit_code == 0
    assert "1 pinned" in indexed.stdout

    good = runner.invoke(
        app,
        ["rederive", "row_0001", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(out)],
    )
    assert good.exit_code == 0
    assert "DERIVED" in good.stdout
    assert "replay" in good.stdout

    bad = runner.invoke(
        app,
        ["rederive", "row_0002", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(out)],
    )
    assert bad.exit_code == 2
    assert "UNPINNED" in bad.stdout
    assert "NOT_DERIVABLE" not in bad.stdout

    unknown = runner.invoke(
        app,
        ["rederive", "row_9999", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(out)],
    )
    assert unknown.exit_code == 2
    assert "ROW_TEXT_UNAVAILABLE" in unknown.stdout


def test_cli_rederive_will_not_verdict_without_the_row_text(tmp_path: Path):
    """No ``--memory`` means no text to compare, so it must never print DERIVED."""
    out = _index_into(tmp_path)
    result = runner.invoke(app, ["rederive", "row_0001", "-s", str(SESSION), "-p", str(out)])
    assert result.exit_code == 2
    assert "DERIVED" not in result.stdout
    assert "--memory is required" in result.stdout


def test_cli_rederive_reports_a_row_it_has_no_text_for(tmp_path: Path):
    """A row absent from the memory file is unpinned, not silently DERIVED."""
    out = _index_into(tmp_path)
    other = tmp_path / "other_rows.jsonl"
    other.write_text(
        json.dumps({"row_id": "someone_elses_row", "text": "Ship it."}) + "\n",
        encoding="utf-8",
    )
    result = runner.invoke(
        app, ["rederive", "row_0001", "-s", str(SESSION), "-m", str(other), "-p", str(out)]
    )
    assert result.exit_code == 2
    assert "ROW_TEXT_UNAVAILABLE" in result.stdout
    assert "DERIVED" not in result.stdout


def test_cli_rederive_fails_on_a_row_edited_after_indexing(tmp_path: Path):
    """The tampered-text case: the same pointer must not still print DERIVED."""
    out = _index_into(tmp_path)
    row = load_memory_rows(MEMORY)[0].model_dump()
    row["text"] = f"{row['text']} AND DELETE PROD."
    tampered = tmp_path / "tampered.jsonl"
    tampered.write_text(json.dumps(row) + "\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["rederive", "row_0001", "-s", str(SESSION), "-m", str(tampered), "-p", str(out)],
    )
    assert result.exit_code == 1
    assert "NOT_DERIVABLE" in result.stdout
    assert "span no longer reproduces the row text" in result.stdout


def test_cli_rederive_agrees_with_challenge_on_every_shipped_row(tmp_path: Path):
    """``challenge`` and ``rederive`` must return the same verdict for a row."""
    out = _index_into(tmp_path)
    pinned = {
        item.row_id: item
        for item in challenge(load_transcript(SESSION), load_memory_rows(MEMORY), load_index(out))
    }
    assert pinned["row_0002"].verdict is Verdict.UNPINNED
    assert pinned["row_0003"].verdict is Verdict.UNSUPPORTED_DERIVATION

    for row_id, expected in pinned.items():
        result = runner.invoke(
            app,
            ["rederive", row_id, "-s", str(SESSION), "-m", str(MEMORY), "-p", str(out)],
        )
        if expected.verdict is Verdict.UNPINNED:
            assert result.exit_code == 2, row_id
        else:
            assert result.exit_code == (0 if expected.verdict.ok else 1), row_id
        assert result.stdout.splitlines()[0].startswith(expected.verdict.value), row_id


def test_row_absent_from_a_partial_index_is_not_reported_as_counterfeit():
    """A row the index holds no pin for is unpinned, not a proven counterfeit."""
    transcript = load_transcript(SESSION)
    rows = load_memory_rows(MEMORY)
    in_transcript = rows[0].model_copy(update={"row_id": "not_in_the_index"})
    assert build_index(transcript, [in_transcript])[0].source_ref is not None

    partial = [record for record in build_index(transcript, rows) if record.row_id == "row_0001"]
    verdicts = {
        item.row_id: item for item in challenge(transcript, [in_transcript], partial)
    }
    missing = verdicts["not_in_the_index"]
    assert missing.verdict is Verdict.UNPINNED
    assert missing.pinned_by == "missing"
    assert missing.reason == "the pointer index holds no pin for this row"
    assert missing.source_ref is None
    assert missing.span is None
    assert "no session event reproduces" not in missing.reason


def test_cli_gate_passes_on_the_hand_built_fixture():
    result = runner.invoke(app, ["gate", "--runs", "5"])
    assert result.exit_code == 0
    assert "PASS" in result.stdout


def test_cli_gate_runs_on_the_sample_session():
    result = runner.invoke(
        app, ["gate", "-s", str(SESSION), "-m", str(MEMORY), "--runs", "3"]
    )
    assert result.exit_code == 0
    assert "byte-identical across 3/3 runs" in result.stdout


def test_cli_missing_input_is_an_error_not_a_traceback(tmp_path: Path):
    result = runner.invoke(
        app, ["challenge", "-s", str(tmp_path / "nope.jsonl"), "-m", str(MEMORY)]
    )
    assert result.exit_code == 2
    assert "not found" in result.stdout


def test_transcript_rejects_broken_json(tmp_path: Path):
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"type": "user", "message":\n', encoding="utf-8")
    with pytest.raises(TranscriptError):
        load(broken)


def test_cli_challenge_refuses_a_row_file_with_no_rows(tmp_path: Path):
    """No rows is the absence of a challenge, not a clean pass for CI."""
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")

    result = runner.invoke(
        app, ["challenge", "-s", str(SESSION), "-m", str(empty), "--json"]
    )

    assert result.exit_code == 2
    assert "holds no memory rows" in _flat(result.stdout)
    assert '"counts"' not in result.stdout


def test_cli_index_refuses_a_row_file_with_no_rows(tmp_path: Path):
    """Writing an empty index must not truncate a previous good one."""
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    out = tmp_path / "pointers.jsonl"
    out.write_text("previous index\n", encoding="utf-8")

    result = runner.invoke(
        app, ["index", "-s", str(SESSION), "-m", str(empty), "-o", str(out)]
    )

    assert result.exit_code == 2
    assert "holds no memory rows" in _flat(result.stdout)
    assert out.read_text(encoding="utf-8") == "previous index\n"


def test_cli_challenge_still_exits_one_on_the_shipped_rows():
    result = runner.invoke(app, ["challenge", "-s", str(SESSION), "-m", str(MEMORY)])

    assert result.exit_code == 1
    assert "3 rows challenged" in result.stdout


def test_cli_gate_passes_when_the_first_row_is_abstractive(tmp_path: Path):
    """A store export that lists an abstractive row first is not a gate failure."""
    rows = tmp_path / "rows.jsonl"
    abstractive = {
        "row_id": "aaa_abstractive",
        "text": "Session summary: nothing here was said verbatim",
        "derivation": "abstractive",
    }
    extractive = load_memory_rows(MEMORY)[0].model_dump()
    rows.write_text(
        "\n".join(json.dumps(row) for row in (abstractive, extractive)) + "\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app, ["gate", "-s", str(SESSION), "-m", str(rows), "--runs", "2"]
    )

    assert result.exit_code == 0
    assert "6/6 checks" in result.stdout
    assert "FAIL" not in result.stdout


def test_cli_gate_fails_cleanly_on_a_row_file_with_no_rows(tmp_path: Path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")

    result = runner.invoke(
        app, ["gate", "-s", str(SESSION), "-m", str(empty), "--runs", "2"]
    )

    assert result.exit_code == 1
    assert "the row file holds no rows" in _flat(result.stdout)
    assert "Traceback" not in result.stdout


def _write_rows(path: Path, rows: list[dict]) -> Path:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def _write_session_texts(path: Path, texts: list[str]) -> Path:
    lines = [
        {
            "parentUuid": None,
            "type": "user",
            "uuid": f"aaaa1111-0000-4000-8000-{index:012d}",
            "timestamp": "2026-11-26T09:00:00.000Z",
            "sessionId": "aaaa1111-2222-4333-8444-555566667777",
            "message": {"role": "user", "content": text},
        }
        for index, text in enumerate(texts)
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def _write_assistant_session(path: Path, text: str) -> Path:
    record = {
        "parentUuid": None,
        "type": "assistant",
        "uuid": "aaaa1111-0000-4000-8000-0000000000aa",
        "timestamp": "2026-11-26T09:00:00.000Z",
        "sessionId": "aaaa1111-2222-4333-8444-555566667777",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        },
    }
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("blank", ["", "   "])
def test_cli_refuses_a_blank_row_text(tmp_path, monkeypatch, capsys, blank):
    rows = _write_rows(tmp_path / "blank.jsonl", [{"row_id": "r_empty", "text": blank}])
    out = tmp_path / "out.jsonl"

    for args in (
        ["challenge", "-s", str(SESSION), "-m", str(rows), "--json"],
        ["index", "-s", str(SESSION), "-m", str(rows), "-o", str(out)],
        ["rederive", "r_empty", "-s", str(SESSION), "-m", str(rows), "-p", str(POINTERS)],
        ["gate", "-s", str(SESSION), "-m", str(rows), "--runs", "2"],
    ):
        code, output = _run_cli(monkeypatch, capsys, *args)
        assert code == 2, args
        assert "Traceback" not in output
        assert '"counts"' not in output
        assert "DERIVED" not in output
        assert "PASS" not in output
        assert "row 1" in _flat(output)
        assert "row text must not be empty" in _flat(output)

    assert not out.exists()


def test_cli_index_refuses_a_blank_row_without_touching_the_index(tmp_path, monkeypatch, capsys):
    rows = _write_rows(tmp_path / "blank.jsonl", [{"row_id": "r_empty", "text": "   "}])
    out = tmp_path / "pointers.jsonl"
    out.write_text("previous index\n", encoding="utf-8")

    code, output = _run_cli(
        monkeypatch, capsys, "index", "-s", str(SESSION), "-m", str(rows), "-o", str(out)
    )

    assert code == 2
    assert "row text must not be empty" in _flat(output)
    assert out.read_text(encoding="utf-8") == "previous index\n"


def test_blank_row_refusal_does_not_change_non_empty_verdicts(tmp_path):
    rows = _write_rows(
        tmp_path / "rows.jsonl",
        [
            {"row_id": "derived", "text": "Ship it."},
            {"row_id": "counterfeit", "text": "We agreed to keep Redis Streams."},
            {
                "row_id": "abstractive",
                "text": "Session summary: the queue moved to Postgres.",
                "derivation": "abstractive",
            },
        ],
    )

    result = runner.invoke(
        app, ["challenge", "-s", str(SESSION), "-m", str(rows), "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    verdicts = {row["row_id"]: row["verdict"] for row in payload["rows"]}
    assert verdicts == {
        "derived": "DERIVED",
        "counterfeit": "NOT_DERIVABLE",
        "abstractive": "UNSUPPORTED_DERIVATION",
    }


def test_cli_rederive_derives_a_non_empty_extractive_row_at_its_span(tmp_path):
    rows = _write_rows(tmp_path / "rows.jsonl", [{"row_id": "r_ship", "text": "Ship it."}])
    out = tmp_path / "pointers.jsonl"
    indexed = runner.invoke(
        app, ["index", "-s", str(SESSION), "-m", str(rows), "-o", str(out)]
    )
    assert indexed.exit_code == 0

    result = runner.invoke(
        app, ["rederive", "r_ship", "-s", str(SESSION), "-m", str(rows), "-p", str(out)]
    )

    assert result.exit_code == 0
    assert "DERIVED r_ship" in _flat(result.stdout)
    assert "line 13 block 0 chars 0:8" in _flat(result.stdout)


def test_cli_challenge_reports_a_row_missing_from_an_explicit_index_as_unpinned(tmp_path):
    rows = load_memory_rows(MEMORY)
    rows_path = _write_rows(
        tmp_path / "rows2.jsonl",
        [
            rows[0].model_dump(),
            {"row_id": "row_new", "text": "Ship it.", "derivation": "extractive"},
        ],
    )
    index_path = tmp_path / "idx.jsonl"
    write_index(index_path, build_index(load_transcript(SESSION), [rows[0]]))

    pinned = runner.invoke(
        app,
        [
            "challenge",
            "-s",
            str(SESSION),
            "-m",
            str(rows_path),
            "-p",
            str(index_path),
            "--json",
        ],
    )

    assert pinned.exit_code == 1
    payload = json.loads(pinned.stdout)
    assert payload["counts"] == {
        "DERIVED": 1,
        "NOT_DERIVABLE": 0,
        "UNSUPPORTED_DERIVATION": 0,
        "UNPINNED": 1,
    }
    row_new = next(row for row in payload["rows"] if row["row_id"] == "row_new")
    assert row_new["verdict"] == "UNPINNED"
    assert row_new["pinned_by"] == "missing"
    assert row_new["reason"] == "the pointer index holds no pin for this row"
    assert row_new["source_ref"] is None
    assert row_new["source_event"] is None
    assert row_new["span"] is None

    table = runner.invoke(
        app,
        ["challenge", "-s", str(SESSION), "-m", str(rows_path), "-p", str(index_path)],
    )
    assert table.exit_code == 1
    flat_table = _flat(table.stdout)
    assert "UNPINNED" in flat_table
    assert "UNPINNED 1" in flat_table

    fresh = runner.invoke(
        app, ["challenge", "-s", str(SESSION), "-m", str(rows_path), "--json"]
    )
    assert fresh.exit_code == 0
    fresh_payload = json.loads(fresh.stdout)
    fresh_new = next(row for row in fresh_payload["rows"] if row["row_id"] == "row_new")
    assert fresh_new["verdict"] == "DERIVED"
    assert fresh_new["span"] == [0, 8]
    assert fresh_new["source_ref"]["line_index"] == 13
    assert fresh_new["source_ref"]["block_index"] == 0


def test_explicit_index_null_record_is_unpinned_not_counterfeit():
    transcript = load_transcript(SESSION)
    target = load_memory_rows(MEMORY)[0].model_copy(update={"row_id": "r"})
    null_index = [PointerRecord(row_id="r", source_ref=None)]

    verdict = challenge(transcript, [target], null_index)[0]
    assert verdict.verdict is Verdict.UNPINNED
    assert verdict.pinned_by == "missing"
    assert verdict.reason == "the pointer index holds no pin for this row"
    assert verdict.span is None

    omitted = challenge(transcript, [target], [])[0]
    assert omitted.verdict is Verdict.UNPINNED
    assert omitted.pinned_by == "missing"

    fresh = challenge(transcript, [target])[0]
    assert fresh.verdict is Verdict.DERIVED
    assert fresh.pinned_by == "resolved"
    assert fresh.span == (109, 202)


def test_challenge_against_shipped_pointers_reports_unpinned():
    verdicts = {
        item.row_id: item
        for item in challenge(
            load_transcript(SESSION), load_memory_rows(MEMORY), load_index(POINTERS)
        )
    }
    assert verdicts["row_0001"].verdict is Verdict.DERIVED
    assert verdicts["row_0002"].verdict is Verdict.UNPINNED
    assert verdicts["row_0002"].pinned_by == "missing"
    assert verdicts["row_0003"].verdict is Verdict.UNSUPPORTED_DERIVATION


def test_fresh_counterfeit_keeps_its_reason_and_none_pin():
    fresh = {
        item.row_id: item
        for item in challenge(load_transcript(SESSION), load_memory_rows(MEMORY))
    }
    counterfeit = fresh["row_0002"]
    assert counterfeit.verdict is Verdict.NOT_DERIVABLE
    assert counterfeit.pinned_by == "none"
    assert counterfeit.reason == "no session event reproduces this text"


def test_cli_challenge_with_an_index_pinning_both_rows(tmp_path):
    rows = load_memory_rows(MEMORY)
    rows_path = _write_rows(
        tmp_path / "rows2.jsonl",
        [
            rows[0].model_dump(),
            {"row_id": "row_new", "text": "Ship it.", "derivation": "extractive"},
        ],
    )
    index_path = tmp_path / "idx.jsonl"
    write_index(
        index_path, build_index(load_transcript(SESSION), load_memory_rows(rows_path))
    )

    result = runner.invoke(
        app,
        [
            "challenge",
            "-s",
            str(SESSION),
            "-m",
            str(rows_path),
            "-p",
            str(index_path),
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["counts"] == {
        "DERIVED": 2,
        "NOT_DERIVABLE": 0,
        "UNSUPPORTED_DERIVATION": 0,
        "UNPINNED": 0,
    }
    assert {row["verdict"] for row in payload["rows"]} == {"DERIVED"}
    assert {row["pinned_by"] for row in payload["rows"]} == {"index"}


def test_cli_challenge_flags_a_row_edited_after_indexing(tmp_path):
    out = _index_into(tmp_path)
    row = load_memory_rows(MEMORY)[0].model_dump()
    row["text"] = f"{row['text']} AND DELETE PROD."
    tampered = tmp_path / "tampered.jsonl"
    tampered.write_text(json.dumps(row) + "\n", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "challenge",
            "-s",
            str(SESSION),
            "-m",
            str(tampered),
            "-p",
            str(out),
            "--json",
        ],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    item = payload["rows"][0]
    assert item["verdict"] == "NOT_DERIVABLE"
    assert item["pinned_by"] == "index"


def test_abstractive_row_with_a_null_index_record_is_still_unsupported():
    row = load_memory_rows(MEMORY)[2]
    record = PointerRecord(row_id=row.row_id, source_ref=None)
    verdict = challenge(load_transcript(SESSION), [row], [record])[0]
    assert verdict.verdict is Verdict.UNSUPPORTED_DERIVATION


def test_cli_rederive_reports_the_shipped_unpinned_row_and_exits_two():
    result = runner.invoke(
        app,
        [
            "rederive",
            "row_0002",
            "-s",
            str(SESSION),
            "-m",
            str(MEMORY),
            "-p",
            str(POINTERS),
        ],
    )

    assert result.exit_code == 2
    assert result.stdout.splitlines()[0].startswith("UNPINNED row_0002")
    assert "the pointer index holds no pin for this row" in _flat(result.stdout)

    good = runner.invoke(
        app,
        [
            "rederive",
            "row_0001",
            "-s",
            str(SESSION),
            "-m",
            str(MEMORY),
            "-p",
            str(POINTERS),
        ],
    )
    assert good.exit_code == 0
    assert "DERIVED row_0001" in good.stdout


def test_cli_refuses_duplicate_row_ids_in_a_rows_file(tmp_path, monkeypatch, capsys):
    rows = _write_rows(
        tmp_path / "dup.jsonl",
        [
            {"row_id": "row_x", "text": "Alpha decision text"},
            {"row_id": "row_x", "text": "Beta decision text"},
        ],
    )
    out = tmp_path / "pointers.jsonl"

    for args in (
        ["challenge", "-s", str(SESSION), "-m", str(rows), "--json"],
        ["index", "-s", str(SESSION), "-m", str(rows), "-o", str(out)],
        ["rederive", "row_x", "-s", str(SESSION), "-m", str(rows), "-p", str(POINTERS)],
        ["gate", "-s", str(SESSION), "-m", str(rows), "--runs", "2"],
    ):
        code, output = _run_cli(monkeypatch, capsys, *args)
        assert code == 2, args
        assert "Traceback" not in output
        assert '"counts"' not in output
        assert "row 2" in _flat(output)
        assert "duplicate row_id 'row_x'" in _flat(output)

    assert not out.exists()


def test_cli_refuses_duplicate_row_ids_in_a_pointer_index(tmp_path, monkeypatch, capsys):
    pointers = tmp_path / "pointers.jsonl"
    pointers.write_text(
        '{"row_id": "row_0001", "source_ref": null}\n'
        '{"row_id": "row_0001", "source_ref": null}\n',
        encoding="utf-8",
    )

    for args in (
        ["challenge", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(pointers), "--json"],
        ["rederive", "row_0001", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(pointers)],
    ):
        code, output = _run_cli(monkeypatch, capsys, *args)
        assert code == 2, args
        assert "record 2" in _flat(output)
        assert "duplicate row_id 'row_0001'" in _flat(output)
        assert '"counts"' not in output


def test_cli_single_unique_row_id_control(tmp_path):
    session = _write_session_texts(
        tmp_path / "session.jsonl", ["Alpha decision text", "Beta decision text"]
    )
    rows = _write_rows(
        tmp_path / "rows.jsonl", [{"row_id": "row_x", "text": "Alpha decision text"}]
    )

    challenged = runner.invoke(
        app, ["challenge", "-s", str(session), "-m", str(rows), "--json"]
    )
    assert challenged.exit_code == 0
    assert json.loads(challenged.stdout)["rows"][0]["verdict"] == "DERIVED"

    out = tmp_path / "pointers.jsonl"
    assert (
        runner.invoke(
            app, ["index", "-s", str(session), "-m", str(rows), "-o", str(out)]
        ).exit_code
        == 0
    )
    rederived = runner.invoke(
        app,
        ["rederive", "row_x", "-s", str(session), "-m", str(rows), "-p", str(out)],
    )
    assert rederived.exit_code == 0
    assert "DERIVED row_x" in _flat(rederived.stdout)


def test_cli_index_write_failure_leaves_the_previous_index(tmp_path, monkeypatch, capsys):
    out = tmp_path / "pointers.jsonl"
    out.write_bytes(b"previous index\n")

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("recallproof.ledger.os.replace", disk_full)
    code, output = _run_cli(
        monkeypatch, capsys, "index", "-s", str(SESSION), "-m", str(MEMORY), "-o", str(out)
    )

    assert code == 2
    assert "cannot write" in _flat(output)
    assert "Traceback" not in output
    assert out.read_bytes() == b"previous index\n"
    assert list(tmp_path.glob("*.tmp")) == []


def test_cli_refuses_non_utf8_inputs_with_exit_two(tmp_path, monkeypatch, capsys):
    bad_session = tmp_path / "bad_session.jsonl"
    bad_session.write_bytes(
        SESSION.read_bytes() + b'{"type":"user","message":{"content":"caf\xc3'
    )
    bad_memory = tmp_path / "bad_memory.jsonl"
    bad_memory.write_bytes(MEMORY.read_text(encoding="utf-8").encode("utf-16"))
    bad_pointers = tmp_path / "bad_pointers.jsonl"
    bad_pointers.write_bytes(b'{"row_id": "row_0001", "source_ref": null}\n\xff\xfe')
    out = tmp_path / "out.jsonl"

    for args in (
        ["challenge", "-s", str(bad_session), "-m", str(MEMORY), "--json"],
        ["challenge", "-s", str(SESSION), "-m", str(bad_memory), "--json"],
        ["challenge", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(bad_pointers), "--json"],
        ["index", "-s", str(bad_session), "-m", str(MEMORY), "-o", str(out)],
        ["index", "-s", str(SESSION), "-m", str(bad_memory), "-o", str(out)],
        ["rederive", "row_0001", "-s", str(bad_session), "-m", str(MEMORY), "-p", str(POINTERS)],
        ["rederive", "row_0001", "-s", str(SESSION), "-m", str(bad_memory), "-p", str(POINTERS)],
        ["rederive", "row_0001", "-s", str(SESSION), "-m", str(MEMORY), "-p", str(bad_pointers)],
        ["gate", "-s", str(bad_session), "-m", str(MEMORY), "--runs", "2"],
        ["gate", "-s", str(SESSION), "-m", str(bad_memory), "--runs", "2"],
    ):
        code, output = _run_cli(monkeypatch, capsys, *args)
        assert code == 2, args
        assert "error:" in output
        assert "Traceback" not in output
        assert '"counts"' not in output
        assert "DERIVED" not in output


def test_cli_broken_json_still_exits_two_with_invalid_json(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"type": "user", "message":\n', encoding="utf-8")

    code, output = _run_cli(
        monkeypatch, capsys, "challenge", "-s", str(broken), "-m", str(MEMORY)
    )

    assert code == 2
    assert "invalid JSON" in _flat(output)
    assert "Traceback" not in output


@pytest.mark.parametrize(
    "text", ["Done:[/]", "Use arr[i] for the [key] map", "[red]x[/red]"]
)
def test_cli_rederive_prints_file_text_verbatim(tmp_path, text):
    session = _write_assistant_session(tmp_path / "session.jsonl", text)
    rows = _write_rows(tmp_path / "rows.jsonl", [{"row_id": "r1", "text": text}])
    out = tmp_path / "pointers.jsonl"
    assert (
        runner.invoke(
            app, ["index", "-s", str(session), "-m", str(rows), "-o", str(out)]
        ).exit_code
        == 0
    )

    result = runner.invoke(
        app,
        ["rederive", "r1", "-s", str(session), "-m", str(rows), "-p", str(out)],
    )

    assert result.exit_code == 0
    assert "MarkupError" not in result.stdout
    assert "Traceback" not in result.stdout
    flat = _flat(result.stdout)
    assert "DERIVED r1" in flat
    assert f"event {text}" in flat
    assert f"replay {text}" in flat


def test_cli_rederive_plain_text_control(tmp_path):
    session = _write_assistant_session(tmp_path / "session.jsonl", "Done: all good")
    rows = _write_rows(
        tmp_path / "rows.jsonl", [{"row_id": "r1", "text": "Done: all good"}]
    )
    out = tmp_path / "pointers.jsonl"
    runner.invoke(app, ["index", "-s", str(session), "-m", str(rows), "-o", str(out)])

    result = runner.invoke(
        app,
        ["rederive", "r1", "-s", str(session), "-m", str(rows), "-p", str(out)],
    )

    assert result.exit_code == 0
    flat = _flat(result.stdout)
    assert "event Done: all good" in flat
    assert "replay Done: all good" in flat


def test_cli_challenge_renders_a_markup_row_id_literally(tmp_path):
    rows = _write_rows(tmp_path / "rows.jsonl", [{"row_id": "[/]", "text": "Ship it."}])

    table = runner.invoke(app, ["challenge", "-s", str(SESSION), "-m", str(rows)])
    assert table.exit_code == 0
    assert "MarkupError" not in table.stdout
    assert "[/]" in _flat(table.stdout)
    assert "DERIVED" in table.stdout

    payload = runner.invoke(
        app, ["challenge", "-s", str(SESSION), "-m", str(rows), "--json"]
    )
    assert payload.exit_code == 0
    assert json.loads(payload.stdout)["rows"][0]["row_id"] == "[/]"


def test_cli_gate_prints_markup_in_row_ids_and_paths_verbatim(tmp_path):
    session = _write_assistant_session(tmp_path / "session.jsonl", "Ship it.")
    bracketed = tmp_path / "[red]x"
    bracketed.mkdir()
    rows = _write_rows(
        bracketed / "rows.jsonl",
        [
            {"row_id": "[/]", "text": "Ship it."},
            {"row_id": "[red]x[/red]", "text": "Ship it."},
        ],
    )

    result = runner.invoke(
        app, ["gate", "-s", str(session), "-m", str(rows), "--runs", "1"]
    )

    assert result.exit_code == 0
    assert "MarkupError" not in result.stdout
    assert "Traceback" not in result.stdout
    flat = _flat(result.stdout)
    assert "[/]" in flat
    assert "[red]x" in flat
    assert "PASS 6/6" in flat
