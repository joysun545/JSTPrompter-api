"""Explicit text events for the V0.4.1 Web integration.

The experimental V2.1 matcher remains unchanged.  This adapter owns transcript
semantics and admits an alignment update only when an event adds a new suffix.
FunASR's online model emits deltas; repeated words in separate deltas are real
input, not a reason to silently remove them.  Snapshots and overlap events must
be labelled explicitly by an upstream adapter.
"""
from __future__ import annotations

from speech_lab.alignment.text_alignment_engine_v21 import (
    MatchResult,
    TextAlignmentEngineV2_1,
    normalize,
)


class WebTextAlignmentV041(TextAlignmentEngineV2_1):
    """V2.1 row matching with explicit event identity and fresh-evidence gates."""

    MODES = frozenset(("delta", "snapshot", "overlap", "tail_revision"))

    def __init__(self, lines, **kwargs):
        super().__init__(lines, **kwargs)
        self._event_ids = set()
        self._short_row = -1
        self._short_pending = ""
        self._short_ready = False
        self.last_event_mode = "initial"
        self.last_event_fresh_chars = 0

    def seek(self, index):
        """Begin a fresh alignment at a script row without rewriting the script."""
        index = max(0, min(int(index), max(0, len(self.lines) - 1)))
        self.cursor = self.starts[index] if self.starts else 0
        self.transcript = ""
        self.last_confidence = 0.0
        self.last_match = ""
        self.last_evidence = 0
        self.last_reason = "seek_reset"
        self.last_candidate_line = -1
        self.last_candidate_progress = 0.0
        self.last_candidate_diagnostics = []
        self._event_ids.clear()
        self._short_row = -1
        self._short_pending = ""
        self._short_ready = False
        self.last_event_mode = "seek_reset"
        self.last_event_fresh_chars = 0

    def _hold(self, reason, mode):
        self.last_confidence = 0.0
        self.last_match = ""
        self.last_evidence = 0
        self.last_reason = reason
        self.last_candidate_line = -1
        self.last_candidate_progress = 0.0
        self.last_candidate_diagnostics = []
        self.last_event_mode = mode
        self.last_event_fresh_chars = 0
        line = self._line_for(self.cursor)
        start = self.starts[line] if self.starts else 0
        length = max(1, self.ends[line] - start) if self.ends else 1
        return MatchResult(
            cursor=self.cursor,
            line_index=line,
            line_progress=max(0.0, min(1.0, (self.cursor - start) / length)),
            confidence=0.0,
            evidence_chars=0,
            matched_text="",
            advanced=False,
            reason=reason,
            transcript_length=len(normalize(self.transcript)),
            delta_mode=mode,
        )

    def _prepare_short_row(self, fresh_suffix):
        self._short_ready = False
        row = self._line_for(self.cursor)
        if not self.norm_lines or not 1 <= len(self.norm_lines[row]) <= 3:
            self._short_row = -1
            self._short_pending = ""
            return
        if self.cursor != self.starts[row]:
            self._short_pending = ""
            return
        if row != self._short_row:
            self._short_row = row
            self._short_pending = ""
        target = self.norm_lines[row]
        combined = self._short_pending + fresh_suffix
        if target.startswith(combined):
            self._short_pending = combined
        elif target.startswith(fresh_suffix):
            self._short_pending = fresh_suffix
        else:
            self._short_pending = ""
        # Only an exact, complete current row is permitted.  A common fragment
        # never searches forward for a one/three-character future row.
        self._short_ready = self._short_pending == target

    def _row_local_candidates(self, query):
        if not self._short_ready:
            return super()._row_local_candidates(query)
        candidates, diagnostics = [], []
        row = self._line_for(self.cursor)
        text = self.norm_lines[row]
        if not query.endswith(text):
            return candidates, diagnostics
        short = {
            "row": row,
            "start": self.starts[row],
            "end": self.ends[row],
            "evidence": len(text),
            "window": len(text),
            "confidence": 1.0,
            "coverage": 1.0,
            "score": float(len(text) + 2),
            "matched": text,
        }
        candidates.append(short)
        diagnostics.append({
            "row": row,
            "score": short["score"],
            "evidence": len(text),
            "confidence": 1.0,
            "start": short["start"],
            "end": short["end"],
            "matched": text,
        })
        return candidates, diagnostics

    def add_event(self, text, mode="delta", event_id=None):
        """Return a V2.1 MatchResult from a typed transcript event.

        delta: append exactly once per event ID, even if its words repeat.
        snapshot: replace the cumulative transcript; only a genuine extension
        of the preceding snapshot may supply fresh alignment evidence.
        overlap: append only the non-overlapping normalized suffix.
        tail_revision: replace the snapshot for diagnostics/context, but emit
        zero fresh evidence until a subsequent event supplies new tail text.
        """
        if mode not in self.MODES:
            raise ValueError("Unknown transcript event mode: " + str(mode))
        if event_id is not None:
            key = (type(event_id), event_id)
            try:
                hash(key)
            except TypeError as exc:
                raise ValueError("Transcript event_id must be hashable") from exc
            if key in self._event_ids:
                return self._hold("duplicate_event", mode)
            self._event_ids.add(key)

        incoming = str(text or "")
        old = normalize(self.transcript)
        new = normalize(incoming)
        if not new:
            return self._hold("no_new_normalized_text", mode)

        fresh = ""
        if mode == "delta":
            self.transcript += incoming
            fresh = new
        elif mode == "overlap":
            overlap = 0
            for size in range(min(len(old), len(new)), 0, -1):
                if old.endswith(new[:size]):
                    overlap = size
                    break
            fresh = new[overlap:]
            if not fresh:
                return self._hold("duplicate_overlap", mode)
            # Normalized storage avoids slicing raw compatibility characters
            # using normalized offsets, which would split text incorrectly.
            self.transcript = old + fresh
        elif mode == "tail_revision":
            self.transcript = incoming
            self._short_pending = ""
            return self._hold("tail_revision_wait_new_suffix", mode)
        elif new == old:
            return self._hold("duplicate_snapshot", mode)
        elif old.startswith(new):
            return self._hold("stale_snapshot", mode)
        elif new.startswith(old):
            self.transcript = incoming
            fresh = new[len(old):]
        else:
            self.transcript = incoming
            self._short_pending = ""
            return self._hold("snapshot_revision_wait_new_suffix", mode)

        if not fresh:
            return self._hold("no_new_normalized_text", mode)

        self.last_event_mode = mode
        self.last_event_fresh_chars = len(fresh)
        self._prepare_short_row(fresh)
        original_limit = self.max_jump_base
        original_floor = self.min_evidence
        # The inherited matcher sees the already assembled transcript, so an
        # empty argument deliberately bypasses its heuristic append_delta.
        # Preserve its original per-update travel limit using only new text.
        self.max_jump_base = max(original_limit, len(fresh) * 2 + 3)
        if self._short_ready:
            # The candidate override returns only the complete current short
            # row in this case; no weak future-row candidates are searched.
            self.min_evidence = len(self.norm_lines[self._line_for(self.cursor)])
        try:
            result = super().add_delta("")
        finally:
            self.max_jump_base = original_limit
            self.min_evidence = original_floor
        result.delta_mode = mode
        if result.advanced and result.candidate_end > result.cursor:
            # A clipped cursor may be inside a real contiguous matching block,
            # or still before that block entirely.  Only the matching prefix
            # actually reaching the committed position can supply evidence.
            committed_evidence = max(0, result.cursor - result.candidate_start)
            if committed_evidence >= self.min_evidence:
                result.evidence_chars = min(result.evidence_chars, committed_evidence)
                result.confidence = min(1.0, result.evidence_chars / 8.0)
                result.matched_text = result.matched_text[:committed_evidence]
                self.last_confidence = result.confidence
                self.last_evidence = result.evidence_chars
                self.last_match = result.matched_text
            else:
                # Keep V2.1's bounded recovery movement, but do not pretend its
                # cursor has already reached the real matching block.  P2.6
                # receives zero evidence and cannot trust that movement.
                result.confidence = 0.0
                result.evidence_chars = 0
                result.matched_text = ""
                result.reason = "candidate_beyond_commit_limit"
                result.candidate_rejection = "candidate_beyond_commit_limit"
                self.last_confidence = 0.0
                self.last_evidence = 0
                self.last_match = ""
                self.last_reason = result.reason
        return result

    def add_delta(self, text, event_id=None):
        """Compatibility spelling with explicit delta semantics."""
        return self.add_event(text, mode="delta", event_id=event_id)
