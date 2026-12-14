"""
Text Alignment Engine V2.1 — isolated row-aware matcher experiment.
Additive only: does not modify/import legacy matcher or cue controller.
Key changes from V2:
- robust delta/snapshot/overlap accumulation;
- suffix-anchored, row-local matching;
- monotonic row-aware cursor and explicit candidate diagnostics;
- fresh per-update confidence/evidence (no stale confidence leakage).
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
from difflib import SequenceMatcher
import unicodedata

def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(c for c in text if c.isalnum() or "\u3400" <= c <= "\u9fff")

def _prefix_cut_for_normalized_chars(raw: str, count: int) -> int:
    seen = 0
    for i, ch in enumerate(raw, 1):
        if ch.isalnum() or "\u3400" <= ch <= "\u9fff":
            seen += 1
        if seen >= count:
            return i
    return len(raw)

def append_delta(existing: str, incoming: str, max_overlap: int = 48) -> str:
    """Append a FunASR delta, cumulative snapshot, or overlapping chunk safely."""
    a, b = normalize(existing), normalize(incoming)
    if not b:
        return existing
    if not a:
        return incoming
    # A cumulative snapshot starts with the complete accumulated transcript.
    if b.startswith(a):
        return incoming
    # Repeated/stale snapshot or fully repeated delta.
    if a.endswith(b):
        return existing
    # A newer snapshot can revise a short tail; do not replace the whole transcript
    # unless it actually contains a substantial suffix of the old transcript.
    overlap_limit = min(max_overlap, len(a), len(b))
    for n in range(overlap_limit, 2, -1):
        if a[-n:] == b[:n]:
            return existing + incoming[_prefix_cut_for_normalized_chars(incoming, n):]
    # If the incoming text is a short correction to the current tail, retain both
    # rather than silently discarding previously recognized words.
    return existing + incoming

@dataclass
class MatchResult:
    cursor: int
    line_index: int
    line_progress: float
    confidence: float
    evidence_chars: int
    matched_text: str
    advanced: bool
    reason: str
    transcript_length: int
    candidate_line_index: int = -1
    candidate_progress: float = 0.0
    row_boundary_preserved: bool = True
    candidate_confidence: float = 0.0
    candidate_evidence_chars: int = 0
    candidate_score: float = 0.0
    candidate_start: int = -1
    candidate_end: int = -1
    candidate_rejection: str = ""
    delta_mode: str = "append"

class TextAlignmentEngineV2_1:
    def __init__(self, lines, lookbehind=8, min_evidence=4,
                 forward_rows=2, max_jump_base=10, suffix_window=28):
        self.lines = [str(x).strip() for x in lines if str(x).strip()]
        self.norm_lines = [normalize(x) for x in self.lines]
        self.starts, self.ends = [], []
        pos = 0
        for line in self.norm_lines:
            self.starts.append(pos)
            pos += len(line)
            self.ends.append(pos)
        # Kept only for compatibility with existing diagnostics; never searched.
        self.script = "".join(self.norm_lines)
        self.cursor = 0
        self.transcript = ""
        self.lookbehind = max(0, int(lookbehind))
        self.min_evidence = max(3, int(min_evidence))
        self.forward_rows = max(1, int(forward_rows))
        self.max_jump_base = max(4, int(max_jump_base))
        self.suffix_window = max(8, int(suffix_window))
        self.last_confidence = 0.0
        self.last_match = ""
        self.last_evidence = 0
        self.last_reason = "initial"
        self.last_candidate_line = -1
        self.last_candidate_progress = 0.0
        self.last_candidate_diagnostics = []

    def _line_for(self, pos):
        if not self.lines:
            return 0
        for i, end in enumerate(self.ends):
            if pos < end:
                return i
        return len(self.lines) - 1

    def _candidate_rows(self):
        if not self.lines:
            return []
        current = self._line_for(self.cursor)
        return list(range(current, min(len(self.lines), current + self.forward_rows + 1)))

    def _row_local_candidates(self, query):
        """Find suffix-anchored matches inside one row at a time."""
        current = self._line_for(self.cursor)
        candidates = []
        diagnostics = []
        sizes = [n for n in (4, 5, 6, 8, 10, 12, 16, 20, self.suffix_window)
                 if self.min_evidence <= n <= len(query)]
        if not sizes and len(query) >= self.min_evidence:
            sizes = [len(query)]
        for row in self._candidate_rows():
            row_text = self.norm_lines[row]
            if not row_text:
                continue
            row_start = self.starts[row]
            if row == current:
                local_lo = max(0, self.cursor - row_start - self.lookbehind)
                local_hi = len(row_text)
            else:
                local_lo, local_hi = 0, len(row_text)
            region = row_text[local_lo:local_hi]
            row_candidates = []
            for size in sorted(set(sizes), reverse=True):
                needle = query[-size:]
                matcher = SequenceMatcher(None, needle, region, autojunk=False)
                for block in matcher.get_matching_blocks():
                    # Only a match that reaches the newest recognized character
                    # can move the alignment forward.
                    if block.size < self.min_evidence:
                        continue
                    if block.a + block.size != len(needle):
                        continue
                    local_start = local_lo + block.b
                    local_end = local_start + block.size
                    abs_start = row_start + local_start
                    abs_end = row_start + local_end
                    if abs_end <= self.cursor:
                        continue
                    if row == current and abs_start > self.cursor + 2:
                        # A forward leap within the same row needs a plausible
                        # contiguous continuation, not an unrelated later repeat.
                        continue
                    if row > current:
                        # A next-row candidate must be near the beginning of that
                        # row; matching a common phrase late in a future row is unsafe.
                        if local_start > max(12, int(len(row_text) * 0.35)):
                            continue
                    distance = max(0, abs_start - self.cursor)
                    row_hop = row - current
                    # Confidence reflects evidence quality, not arbitrary 28-char
                    # window length. Full 8-char evidence reaches 1.0.
                    confidence = min(1.0, block.size / 8.0)
                    coverage = block.size / max(1, min(size, 16))
                    score = (block.size * 1.0 + coverage * 2.0
                             - distance * 0.12 - row_hop * 1.25)
                    item = {
                        "row": row, "start": abs_start, "end": abs_end,
                        "evidence": block.size, "window": size,
                        "confidence": confidence, "coverage": coverage,
                        "score": score, "matched": needle[-block.size:]
                    }
                    row_candidates.append(item)
            if row_candidates:
                best_row = max(row_candidates, key=lambda x: x["score"])
                candidates.append(best_row)
                diagnostics.append({
                    "row": row, "score": round(best_row["score"], 4),
                    "evidence": best_row["evidence"],
                    "confidence": round(best_row["confidence"], 4),
                    "start": best_row["start"], "end": best_row["end"],
                    "matched": best_row["matched"]
                })
        return candidates, diagnostics

    def add_delta(self, delta):
        before = self.cursor
        before_transcript = self.transcript
        self.transcript = append_delta(self.transcript, str(delta or ""))
        norm_transcript = normalize(self.transcript)
        query = norm_transcript[-self.suffix_window:]
        candidates, diagnostics = self._row_local_candidates(query) if query else ([], [])
        self.last_candidate_diagnostics = diagnostics
        chosen = None
        rejection = ""
        reason = "insufficient_evidence"
        if candidates:
            # Prefer a later row only when it has materially stronger evidence.
            # This prevents the current row's repeated/common tail from pinning
            # the cursor after the speaker has genuinely entered the next row.
            candidates.sort(key=lambda x: x["score"], reverse=True)
            chosen = candidates[0]
            current = self._line_for(self.cursor)
            current_candidate = next((c for c in candidates if c["row"] == current), None)
            if chosen["row"] > current and current_candidate is not None:
                if chosen["evidence"] < current_candidate["evidence"] + 2:
                    chosen = current_candidate
                    rejection = "next_row_not_materially_stronger"
            if chosen["evidence"] < self.min_evidence:
                rejection = "insufficient_evidence"
                chosen = None
        else:
            rejection = "no_row_local_suffix_match"

        candidate_line = chosen["row"] if chosen else (
            max(diagnostics, key=lambda x: x["score"])["row"] if diagnostics else -1
        )
        candidate_confidence = chosen["confidence"] if chosen else 0.0
        candidate_evidence = chosen["evidence"] if chosen else 0
        candidate_score = chosen["score"] if chosen else 0.0
        candidate_start = chosen["start"] if chosen else -1
        candidate_end = chosen["end"] if chosen else -1
        candidate_progress = 0.0
        if candidate_line >= 0:
            row_len = max(1, self.ends[candidate_line] - self.starts[candidate_line])
            candidate_progress = max(0.0, min(
                1.0, (candidate_end - self.starts[candidate_line]) / row_len
            )) if candidate_end >= 0 else 0.0

        if chosen:
            current = self._line_for(self.cursor)
            # Row-local end is absolute. Limit same-row movement to prevent a
            # single noisy ASR delta from jumping far ahead; row transitions are
            # allowed only with the full minimum evidence requirement.
            max_jump = max(self.max_jump_base, len(normalize(delta)) * 2 + 3)
            proposed = chosen["end"]
            if chosen["row"] > current and chosen["evidence"] < self.min_evidence:
                rejection = "cross_row_evidence_too_short"
            else:
                new_cursor = min(proposed, self.cursor + max_jump, self.ends[-1])
                if new_cursor > self.cursor:
                    self.cursor = new_cursor
                    self.last_confidence = chosen["confidence"]
                    self.last_evidence = chosen["evidence"]
                    self.last_match = chosen["matched"]
                    self.last_candidate_line = chosen["row"]
                    self.last_candidate_progress = candidate_progress
                    reason = "row_suffix_match_v21"
                else:
                    reason = "matched_no_advance"
        if not chosen or self.cursor == before:
            # Never leak stale confidence from a previous successful update.
            self.last_confidence = 0.0
            self.last_evidence = 0
            self.last_match = ""
            if rejection:
                reason = rejection

        line = self._line_for(self.cursor)
        row_start = self.starts[line] if self.lines else 0
        row_len = max(1, self.ends[line] - row_start) if self.lines else 1
        progress = max(0.0, min(1.0, (self.cursor - row_start) / row_len))
        self.last_reason = reason
        delta_mode = "snapshot" if normalize(delta).startswith(normalize(before_transcript)) and before_transcript else "append"
        if normalize(before_transcript).endswith(normalize(delta)) and normalize(delta):
            delta_mode = "duplicate"
        elif len(normalize(before_transcript)) and len(normalize(delta)):
            a, b = normalize(before_transcript), normalize(delta)
            if any(a.endswith(b[:n]) for n in range(3, min(48, len(a), len(b)) + 1)):
                delta_mode = "overlap"

        return MatchResult(
            cursor=self.cursor, line_index=line, line_progress=progress,
            confidence=self.last_confidence, evidence_chars=self.last_evidence,
            matched_text=self.last_match, advanced=self.cursor > before,
            reason=reason, transcript_length=len(norm_transcript),
            candidate_line_index=candidate_line,
            candidate_progress=candidate_progress,
            row_boundary_preserved=True,
            candidate_confidence=candidate_confidence,
            candidate_evidence_chars=candidate_evidence,
            candidate_score=candidate_score,
            candidate_start=candidate_start,
            candidate_end=candidate_end,
            candidate_rejection=rejection,
            delta_mode=delta_mode
        )

    def diagnostics(self):
        return {
            "cursor": self.cursor,
            "line_index": self._line_for(self.cursor),
            "transcript_length": len(normalize(self.transcript)),
            "candidate_rows": list(self.last_candidate_diagnostics),
            "last_reason": self.last_reason
        }

IndependentTextMatcherV2_1 = TextAlignmentEngineV2_1
