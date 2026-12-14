"""Bounded adjacent-phrase recovery beside an already witnessed row ending.

The preserved matcher still chooses and confirms recovery candidates.  This
adapter adds only a two-phrase path with an exact short second prefix and a
strong, independently observed first phrase.  ASR text is never rewritten;
ordinary substitutions remain edits rather than supporting characters.
"""
from __future__ import annotations

import re
import unicodedata

from speech.alignment_v0425 import WebTextAlignmentV0425
from speech.alignment_v0423 import _NUMBER
from speech.alignment_v0411 import normalize_alignment


class WebTextAlignmentV043(WebTextAlignmentV0425):
    def __init__(self, lines, **kwargs):
        self._context_evidence_floor = 0
        super().__init__(lines, **kwargs)

    def seek(self, index):
        super().seek(index)
        self._context_evidence_floor = 0

    def endpoint_boundary(self):
        super().endpoint_boundary()
        self._context_evidence_floor = len(self.transcript)

    def add_event(self, text, mode="delta", event_id=None):
        old = self.transcript
        result = super().add_event(text, mode=mode, event_id=event_id)
        if result.reason != "duplicate_event" and (mode == "tail_revision"
                or (old and not self.transcript.startswith(old))):
            self._context_evidence_floor = len(self.transcript)
        return result

    @staticmethod
    def _whole_numeric_span(text, start, end):
        # A colloquial leading decimal ("点五") normalizes to "点5".
        # The historical integer/decimal tokenizer does not include that
        # leading separator; never discard it as an ordinary query gap.
        if start and start < len(text) and text[start].isdigit() and text[start-1] == "点":
            return False
        return all(start <= match.start() and match.end() <= end
                   for match in _NUMBER.finditer(text)
                   if match.start() < end and match.end() > start)

    @staticmethod
    def _has_lossy_decimal(raw, start, end):
        # The preserved normalizer keeps ASCII digit.digit and spoken 点,
        # but drops leading/mixed-script decimal dots.  Such a spelling may
        # not authorize this new recovery as its canonical value is lossy.
        value = unicodedata.normalize("NFKC", raw)
        for match in re.finditer(r"\.(?=[0-9零〇○一二两三四五六七八九十百千万亿])", value):
            i = match.start()
            if i and value[i-1] in "0123456789" and value[i+1] in "0123456789":
                continue
            position = len(normalize_alignment(value[:i]))
            if start <= position < end:
                return True
        return False

    def _pair_path(self, first, second, prefix, floor):
        """A same-length observation with ordinary edits in the first row only."""
        start, boundary = self.starts[first], self.starts[second]
        end = boundary + prefix
        target = self.script[start:end]
        qstart = len(self.transcript) - len(target)
        if (qstart < floor or qstart < 0 or len(target) > self.suffix_window
                or not self._whole_numeric_span(self.script, start, end)
                or not self._whole_numeric_span(self.transcript, qstart, len(self.transcript))
                or self._has_lossy_decimal(self.raw_transcript, qstart, len(self.transcript))
                or self._has_lossy_decimal(self.raw_lines[first]+self.raw_lines[second], 0, len(target))):
            return None
        query = self.transcript[qstart:]
        first_size = boundary - start
        # Full first-phrase length and a fully exact short second prefix avoid
        # turning an isolated common phrase into a distant search anchor.
        if query[first_size:] != target[first_size:]:
            return None
        edits = [i for i, (left, right) in enumerate(zip(query, target)) if left != right]
        if (len(edits) > 2 or any(i >= first_size for i in edits)
                or any(query[i].isdigit() or target[i].isdigit() for i in edits)):
            return None
        operations = [(qstart+i, qstart+i+1, start+i, start+i+1, left == right)
                      for i, (left, right) in enumerate(zip(query, target))]
        support, conflicts = self._supported(operations)
        targets = {t for _, t in support}
        first_support = {t for t in targets if t < boundary}
        first_edges = {start, start+1, boundary-2, boundary-1}
        if (conflicts or len(first_support) < 6
                or len(first_support) / first_size < .75
                or not first_edges <= first_support
                or not set(range(boundary, end)) <= targets
                or len(targets) < 8):
            return None
        numeric = {i for i in range(start, end) if self.script[i].isdigit()}
        if not numeric <= targets:
            return None
        fresh = len(self.transcript) - self.last_event_fresh_chars
        if not any(q >= fresh and t == end-1 for q, t in support):
            return None
        return {"start": start, "end": end, "query_start": qstart, "support": len(targets),
                "quality": len(targets) / len(target), "cost": float(len(edits)),
                "operations": operations, "conflicts": [],
                "evidence_score": len(targets)-len(edits)*1.3+2*len(targets)/len(target)}

    def _adjacent_phrase_candidates(self, before):
        current = self._line_for(before)
        advancing_path = [op for op in self._path if op[3] > op[2]]
        if (current+2 >= len(self.norm_lines) or self.last_event_mode not in ("delta", "snapshot", "overlap")
                or not 0 < self.ends[current]-before <= 2
                or any(ch.isdigit() for ch in self.script[before:self.ends[current]])
                or not advancing_path or advancing_path[-1][3] != before or not advancing_path[-1][4]):
            return []
        floor = max(self._evidence_floor, self._context_evidence_floor)
        prior = [op for op in self._path
                 if self.starts[current] <= op[2] < before and op[3] <= before and op[0] >= floor]
        support, conflicts = self._supported(prior)
        prior_targets = {t for _, t in support}
        if (conflicts or len(prior_targets) < 4 or not {before-2, before-1} <= prior_targets
                or not all(any(lo <= q < hi for lo, hi, _ in self._source_event_spans)
                           for q, _ in support)):
            return []
        first, second = current+1, current+2
        if not 6 <= len(self.norm_lines[first]) <= 12 or not 4 <= len(self.norm_lines[second]) <= 8:
            return []
        candidates = []
        for prefix in range(4, len(self.norm_lines[second])+1):
            item = self._pair_path(first, second, prefix, floor)
            if item is None or item["end"]-before > 28:
                continue
            query_gap_start = advancing_path[-1][1]
            query_gap = self.transcript[query_gap_start:item["query_start"]]
            if (not 0 <= item["query_start"]-query_gap_start <= 3
                    or any(char.isdigit() for char in query_gap)):
                continue
            pair_support = self._supported(item["operations"])[0]
            physical = self._physical_witnesses(pair_support)
            if (len(physical) < 2
                    or not all(any(lo <= q < hi for lo, hi, _ in self._source_event_spans)
                               for q, _ in pair_support)):
                continue
            if self._context_has_competitor(item, current):
                continue
            item.update(row=second, score=item["evidence_score"]-(item["start"]-before)*.07-1.6,
                        anchored_current_row=False, contextual_rows=[first, second],
                        contextual_recovery="adjacent_phrase_prefix_v043",
                        physical_witnesses=len(physical))
            candidates.append(item)
        return candidates

    def _context_has_competitor(self, item, current):
        """Veto a comparable local explanation regardless of phrase layout.

        Refusing an ambiguous observation must not require a competitor to
        satisfy the stricter two-phrase *authorization* shape.  Its text may
        occupy one long row, a different boundary, or part of either row.
        """
        query = self.transcript[item["query_start"]:]
        size = len(query)
        lower = self.starts[max(0, current-2)]
        upper = self.ends[min(len(self.norm_lines)-1, current+4)]
        for start in range(lower, upper-size+1):
            end = start+size
            if abs(end-item["end"]) <= 3 or not self._whole_numeric_span(self.script, start, end):
                continue
            target = self.script[start:end]
            edits = [i for i, (left, right) in enumerate(zip(query, target)) if left != right]
            if (len(edits) > 2
                    or any(query[i].isdigit() or target[i].isdigit() for i in edits)):
                continue
            operations = [(item["query_start"]+i, item["query_start"]+i+1,
                           start+i, start+i+1, left == right)
                          for i, (left, right) in enumerate(zip(query, target))]
            supported, conflicts = self._supported(operations)
            if conflicts:
                continue
            support = len(supported)
            score = support-len(edits)*1.3+2*support/size
            if support >= 8 and score >= item["evidence_score"]-.8:
                return True
        return False

    def _recovery_candidates(self, before):
        candidates = super()._recovery_candidates(before)
        candidates.extend(self._adjacent_phrase_candidates(before))
        return sorted(candidates, key=lambda item: item["score"], reverse=True)
