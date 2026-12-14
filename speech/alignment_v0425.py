"""V0.4.2.5: retain real current-row prefixes beside a one-letter ASR error.

The V0.4.2.3 matcher still chooses and commits the position.  This adapter can
only extend that chosen exact path backwards by one or two positions inside
the same short current row.  An edit is never supporting evidence; original
ASR text, cursor decisions and the controller's trust thresholds are retained.
"""
from __future__ import annotations

from speech.alignment_v0423 import WebTextAlignmentV0423, _alignment


class WebTextAlignmentV0425(WebTextAlignmentV0423):
    def __init__(self, lines, **kwargs):
        self._prefix_before = 0
        self._prefix_evidence_floor = 0
        self.last_prefix_repair = {"applied": False, "reason": "no_qualifying_current_row_prefix"}
        super().__init__(lines, **kwargs)

    def seek(self, index):
        super().seek(index)
        self._prefix_before = self.cursor
        self._prefix_evidence_floor = 0
        self.last_prefix_repair = {"applied": False, "reason": "no_qualifying_current_row_prefix"}

    def endpoint_boundary(self):
        super().endpoint_boundary()
        self._prefix_evidence_floor = len(self.transcript)
        self.last_prefix_repair = {"applied": False, "reason": "no_qualifying_current_row_prefix"}

    def add_event(self, text, mode="delta", event_id=None):
        self._prefix_before = self.cursor
        self.last_prefix_repair = {"applied": False, "reason": "no_qualifying_current_row_prefix"}
        old_transcript = self.transcript
        result = super().add_event(text, mode=mode, event_id=event_id)
        if (result.reason != "duplicate_event" and (mode == "tail_revision"
                or (old_transcript and not self.transcript.startswith(old_transcript)))):
            # Even an identical explicit revision is an evidence boundary.
            # This floor affects only this additive prefix extension.
            self._prefix_evidence_floor = len(self.transcript)
        # Diagnostic only: a caller must still use the ordinary fresh/evidence
        # and row-proof interfaces.  No new authorization flag is introduced.
        result.prefix_evidence = dict(self.last_prefix_repair)
        return result

    def _complete_prefix_path(self, query, query_start, target_start, target_end):
        target = self.script[target_start:target_end]
        if len(query) != len(target):
            return None
        for cost, start, end, relative in _alignment(query, target):
            if start != 0 or end != len(target) or cost > 1.0:
                continue
            operations = [(query_start + q0, query_start + q1,
                           target_start + t0, target_start + t1, exact)
                          for q0, q1, t0, t1, exact in relative]
            # Equal-length alignment plus this bound permits at most one
            # ordinary substitution.  Insertions/deletions and numerical
            # substitutions cannot hide inside this evidence extension.
            if any(q1 - q0 != 1 or t1 - t0 != 1
                   for q0, q1, t0, t1, _ in operations):
                continue
            if any(not exact and (self.transcript[q0].isdigit() or self.script[t0].isdigit())
                   for q0, _, t0, _, exact in operations):
                continue
            if sum(not exact for *_, exact in operations) > 1:
                continue
            support, conflicts = self._supported(operations)
            targets = {t for _, t in support}
            numbers = {position for position in range(target_start, target_end)
                       if self.script[position].isdigit()}
            if (conflicts or not numbers <= targets or len(targets) < 5
                    or len(targets) / max(1, len(target)) < 0.75):
                continue
            return cost, operations, support
        return None

    def _ambiguous_prefix(self, query, query_start, row, end, cost):
        """Do not add trust when another nearby row explains the prefix equally."""
        size = end - self.starts[row]
        for other in range(row + 1, min(len(self.norm_lines), row + 3)):
            if len(self.norm_lines[other]) < size:
                continue
            alternative = self._complete_prefix_path(
                query, query_start, self.starts[other], self.starts[other] + size)
            if alternative is not None and alternative[0] <= cost:
                return True
        return False

    def _exact_operations(self, result):
        operations = super()._exact_operations(result)
        if not operations or not self.norm_lines:
            return operations
        row = self._line_for(self._prefix_before)
        start, end = self.starts[row], result.cursor
        gap = operations[0][2] - start
        if (not 5 <= len(self.norm_lines[row]) <= 12 or not 1 <= gap <= 2
                or result.candidate_line_index != row
                or not start <= self._prefix_before <= start + 1
                or end > self.ends[row]):
            return operations
        query_start = operations[0][0] - gap
        if query_start < max(self._evidence_floor, self._prefix_evidence_floor):
            return operations
        query = self.transcript[query_start:]
        completed = self._complete_prefix_path(query, query_start, start, end)
        if completed is None:
            return operations
        cost, extended, support = completed
        # This is the same chosen exact suffix, operation for operation.  It
        # cannot be relocated, stretched or replaced by a new hypothesis.
        if extended[-len(operations):] != operations:
            return operations
        witnesses = self._physical_witnesses(support)
        covered = all(any(lo <= q < hi for lo, hi, _ in self._source_event_spans)
                      for q, _ in support)
        if (not covered or len(witnesses) < 2
                or self._ambiguous_prefix(query, query_start, row, end, cost)):
            return operations
        fresh_start = len(self.transcript) - self.last_event_fresh_chars
        if not any(q >= fresh_start for q, _ in support):
            return operations
        self.last_prefix_repair = {
            "applied": True,
            "reason": "verified_current_row_prefix_v0425", "row": row,
            "query_span": [query_start, len(self.transcript)],
            "target_span": [start, end], "exact_suffix_start": operations[0][2],
            "support_chars": len({t for _, t in support}),
            "quality": len(support) / len(query), "edit_cost": cost,
            "witness_count": len(witnesses),
            "support_positions": sorted({t for _, t in support}),
            "edits": [[q0, q1, t0, t1] for q0, q1, t0, t1, exact in extended if not exact],
        }
        return extended
