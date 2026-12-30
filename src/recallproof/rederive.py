"""Re-derivation: the one pure function the product rests on.

``rederive(event_log, source_ref, expected_text)`` re-reads the pinned event,
slices the pinned character span out of the selected ``text`` block and compares
the slice with the row text byte-for-byte. No model call, no embedding, no
second opinion — the verdict is a property of the files, so it is the same on
every run and on every machine.

``expected_text`` is required, and that is deliberate: the row text is the one
thing the verdict is about. Without it there is nothing to compare the slice
with, so a caller that does not have it must say so instead of receiving a
``DERIVED`` it cannot back up.

The verdict is one of three honest states:

``DERIVED``
    The pinned line still hashes to ``event_sha256`` and the span reproduces the
    row text byte-for-byte.
``NOT_DERIVABLE``
    The pinned event is gone, changed, or the span no longer reproduces the row
    text. This is the verdict for a counterfeit recall.
``UNSUPPORTED_DERIVATION``
    The row is not an extractive slice of any event (an AI-compressed summary,
    an embedding, a merge), or its only evidence sits in an excluded block. The
    tool refuses to guess rather than fall back to a judge.

``UNPINNED``
    The batch layer's no-pin outcome: an explicit pointer index holds no
    pointer for the row, so nothing was replayed. ``rederive()`` itself never
    returns it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from .ledger import SourceRef
from .transcript import TranscriptEvent


class Verdict(str, Enum):
    """The outcome of challenging one row.

    ``UNPINNED`` is produced only by the batch layer (``challenge`` /
    ``judge_row``) when an explicit pointer index holds no pin for a row; the
    pure ``rederive()`` never returns it.
    """

    DERIVED = "DERIVED"
    NOT_DERIVABLE = "NOT_DERIVABLE"
    UNSUPPORTED_DERIVATION = "UNSUPPORTED_DERIVATION"
    UNPINNED = "UNPINNED"

    @property
    def ok(self) -> bool:
        return self is Verdict.DERIVED


@dataclass(frozen=True, slots=True)
class Derivation:
    """The verdict plus everything a reader needs to check it by hand."""

    verdict: Verdict
    reason: str
    event: TranscriptEvent | None = None
    span: tuple[int, int] | None = None
    reproduced: str | None = None

    @property
    def ok(self) -> bool:
        return self.verdict.ok


def unsupported(reason: str) -> Derivation:
    return Derivation(verdict=Verdict.UNSUPPORTED_DERIVATION, reason=reason)


def rederive(
    event_log: Sequence[TranscriptEvent],
    source_ref: SourceRef,
    expected_text: str,
) -> Derivation:
    """Replay ``source_ref`` against ``event_log`` and return a verdict.

    Pure: the same ``event_log``, ``source_ref`` and ``expected_text`` always
    produce the same :class:`Derivation`. ``DERIVED`` is only ever returned
    after the sliced span was compared with ``expected_text`` byte-for-byte.
    """
    if not expected_text:
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason="row text is empty — nothing to compare",
            span=source_ref.span,
        )

    event = next(
        (
            candidate
            for candidate in event_log
            if candidate.line_index == source_ref.line_index
            and candidate.block_index == source_ref.block_index
        ),
        None,
    )
    if event is None:
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason=(
                f"no event at line {source_ref.line_index} "
                f"block {source_ref.block_index}"
            ),
            span=source_ref.span,
        )

    if event.sha256 != source_ref.event_sha256:
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason=f"line {source_ref.line_index} changed since it was pinned",
            event=event,
            span=source_ref.span,
        )

    if source_ref.source_uuid and event.uuid != source_ref.source_uuid:
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason=(
                f"line {source_ref.line_index} is now {event.uuid[:8]}, "
                f"pinned as {source_ref.source_uuid[:8]}"
            ),
            event=event,
            span=source_ref.span,
        )

    start, end = source_ref.span
    if start < 0 or end < start or end > len(event.text):
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason=f"span {start}:{end} outside a {len(event.text)}-char block",
            event=event,
            span=source_ref.span,
        )

    reproduced = event.text[start:end]
    if reproduced != expected_text:
        return Derivation(
            verdict=Verdict.NOT_DERIVABLE,
            reason="span no longer reproduces the row text",
            event=event,
            span=source_ref.span,
            reproduced=reproduced,
        )

    return Derivation(
        verdict=Verdict.DERIVED,
        reason=(
            f"line {event.line_index} block {event.block_index} "
            f"chars {start}:{end} reproduce the row text"
        ),
        event=event,
        span=source_ref.span,
        reproduced=reproduced,
    )
