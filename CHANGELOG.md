# Changelog

All notable changes to this project are documented in this file. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-31

A bug-fix release. A row the pointer index holds no pin for is reported as
`UNPINNED` instead of a counterfeit, a blank row is refused at load, duplicate
row ids fail closed, the index is written atomically, and malformed input fails
with a short error instead of a traceback.

### Added

- `UNPINNED` verdict and the fourth key in the `--json` `counts` document. A
  row challenged against an explicit pointer index that holds no pin for it —
  absent from the index, or present with `source_ref: null` — is now `UNPINNED`
  with `pinned_by: "missing"`. `challenge` exits `1` for it and `rederive`
  exits `2`; it is no longer presented as a `NOT_DERIVABLE` counterfeit.

### Fixed

- A memory row with empty or whitespace-only `text` is refused at load with a
  `LedgerError` naming the path and row number (CLI exit `2`). `Transcript.locate`,
  `span_of`, `has_excluded_evidence` and `pin` treat empty text as non-matching,
  and `rederive()` returns `NOT_DERIVABLE` ("row text is empty — nothing to
  compare") instead of certifying a zero-length slice of an arbitrary event.
- `load_memory_rows` and `load_index` reject duplicate `row_id` values with a
  `LedgerError` naming the path, record number and id (CLI exit `2`), so a
  verdict no longer depends on batch membership.
- `write_index` stages the index in a sibling temporary file, fsyncs it and
  moves it into place with `os.replace`. A failed write unlinks the temporary
  file, raises `LedgerError` (CLI exit `2`) and leaves the previous pointer file
  unchanged.
- `load_transcript` and `read_jsonl` wrap `UnicodeDecodeError` alongside
  `OSError` as `TranscriptError` / `LedgerError`, so a non-UTF-8 session, row or
  pointer file exits `2` with a short error and no traceback.
- Every file-derived value printed by `challenge` and `rederive` — row ids,
  event text, reasons, paths — is escaped before rich renders it, so transcript
  text containing `[...]` markup delimiters prints verbatim instead of losing
  characters or raising `MarkupError`.

[0.3.0]: https://github.com/SuperMarioYL/recallproof/releases/tag/v0.3.0

## [0.2.0] - 2026-11-26

A bug-fix release. The reader no longer breaks on a legal JSON string that
carries an unusual line separator, and the commands that gate a CI job now
refuse a row file with nothing in it instead of reporting success.

### Added

- `tests/test_version_lockstep.py` — `VERSION`, `pyproject.toml`,
  `recallproof.__version__` (what `--version` prints) and the recorded
  `docs/demo-results.json` must all agree, so a release cannot drift from the
  CLI or from the demo artifact.

### Fixed

- Both JSONL readers split a file on `"\n"` only (#1). `str.splitlines()` also
  splits on U+2028, U+2029 and U+0085, which JSON allows unescaped inside string
  values, so a message carrying one was cut in half: the fragment failed to
  parse and the whole load raised `TranscriptError "invalid JSON"`, and when the
  split landed cleanly every later `line_index` was shifted and pinned pointers
  stopped matching. `transcript.py` and `ledger.py` now share one line split (a
  trailing `\r` is still dropped), so `line_index` counts the file's real lines.
- `challenge` and `index` refuse a row file that holds no rows and exit `2`. An
  empty or wrongly exported row file used to print an all-zero JSON document and
  exit `0`, so the documented CI gate passed without challenging anything;
  `index` would also overwrite the pointer file with no records.
- `gate` probes the first row it can actually pin instead of `rows[0]`, so an
  export that lists an abstractive or unpinnable row first no longer fails the
  gate with "no pointer resolved". A row file with no rows now produces a failed
  check and exit `1` instead of an `IndexError`, and the byte-identical check no
  longer passes when zero rows were re-derived.

[0.2.0]: https://github.com/SuperMarioYL/recallproof/releases/tag/v0.2.0

## [0.1.0] - 2026-10-23

The first release. Extractive, turn-level memory rows only.

### Added

- `recallproof challenge` — a `DERIVED` / `NOT_DERIVABLE` /
  `UNSUPPORTED_DERIVATION` verdict for every memory row, with the source event
  and character span behind a `DERIVED`. `--json` emits a versioned document for
  CI, and the command exits non-zero when any row failed to prove itself.
- `recallproof index` — writes the sidecar pointer index that pins each row to
  its source event by `line_index`, `source_uuid` and `event_sha256`. Rows that
  cannot be pinned are recorded with a null pointer rather than a guess, and an
  `abstractive` row is never pinned even when its text appears verbatim in the
  transcript — the index does not carry a pointer for a row the verdict layer
  refuses to judge.
- `recallproof rederive <row_id>` — replays one row's pinned event and prints
  the event, the span and the reproduced slice. It requires `--memory`, because
  the verdict is the byte-for-byte comparison between the row text and the
  sliced span, and the pointer index does not carry the row text; without it the
  command exits `2` rather than reporting a `DERIVED` it never checked, and a
  row id the row file does not hold is reported as `ROW_TEXT_UNAVAILABLE`, also
  with exit `2`. Exits `0` on `DERIVED`, `1` on a verdict that is not `DERIVED`.
  `rederive` decides through the same `judge_row` as `challenge`, so the two
  cannot disagree about a row.
- `recallproof gate` and `python -m recallproof.spike --fixture` — the
  milestone-one gate: re-derivation is byte-identical across 100/100 runs, a
  shortened span and a changed line both fail instead of matching loosely, and an
  abstractive row is never judged.
- `transcript.py` reads a Claude Code session JSONL into an ordered event log.
  It handles `message.content` being polymorphic on both roles (a plain string or
  an array of typed blocks), filters to `user`/`assistant` records and `text`
  blocks, recovers ordering from file line order and the `parentUuid` chain
  instead of an invented sequence number, and records the excluded evidence it
  skipped so a row supported only by a thinking block or tool result is reported
  honestly.
- `pinned_by: "missing"` in the `challenge` verdict and the `--json` document:
  a row an explicit pointer index holds no pin for is reported as unpinned, not
  as a counterfeit whose text no event reproduces.
- `ledger.py` — the `MemoryRow`, `SourceRef` and `PointerRecord` models, plus
  pinning, index read/write and validation.
- `rederive.py` — the pure `(event_log, source_ref) -> Verdict` function. No
  model call, no embedding, no second opinion.
- Bilingual README (`README.md`, `README.zh-CN.md`), four animated figure pairs
  in light and dark, and `assets/demo.svg` recorded from a real run.
- Synthetic fixtures in `examples/`: a session JSONL shaped exactly like a real
  Claude Code transcript, three memory rows covering all three verdicts, and the
  generated pointer index. No real transcript is shipped.

### Notes

- Read-only over both inputs. Nothing is written into a claude-mem, mem0 or
  MemPalace store, and no memory store is opened.
- Abstractive rows return `UNSUPPORTED_DERIVATION` by design. A row that cannot
  be checked is not a row that passed, and the tool refuses to guess rather than
  fall back to the LLM judge it exists to replace. `rederive` and `challenge`
  agree on this because both route through `judge_row`.
- `DERIVED` is only ever emitted after the sliced span was compared with the row
  text byte for byte. There is no code path that returns it from a pointer alone.
- Duplicate matches resolve to the first matching event in file order, and that
  is the event re-derivation replays. The README states the same rather than
  claiming an ambiguity check the code does not perform.
- The demand half of the milestone-one gate is still open: two distinct users in
  120 days describing confabulated memory in their own words. Until that closes,
  this is a working mechanism behind a well-framed hypothesis.

[0.1.0]: https://github.com/SuperMarioYL/recallproof/releases/tag/v0.1.0
