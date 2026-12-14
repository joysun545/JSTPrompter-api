"""Responsive display coordinates over the preserved semantic matcher.

The original manuscript and canonical matcher script are never reconstructed
from short display fragments. Numbers and compatibility expansions keep their
full semantic-line normalization and their atomic raw-character boundaries.
"""
from __future__ import annotations

import bisect
import copy
import unicodedata

from speech.alignment_v043 import WebTextAlignmentV043
from speech.reading_progress_v0423 import _LineMap, _NUMERIC_TOKEN


def _letters(text):
    return sum(unicodedata.category(char)[:1] in ("L", "N")
               or any(unicodedata.category(value)[:1] in ("L", "N")
                      for value in unicodedata.normalize("NFKC", char))
               for char in text)


class DisplayLayout:
    def __init__(self, alignment_lines, display_lines):
        if (not isinstance(alignment_lines, (list, tuple)) or not alignment_lines
                or not isinstance(display_lines, (list, tuple)) or not display_lines
                or len(alignment_lines) > 1000 or len(display_lines) > 12000
                or any(not isinstance(line, str) for line in [*alignment_lines, *display_lines])):
            raise ValueError("Display and alignment lines must be nonempty text arrays")
        if "".join(alignment_lines) != "".join(display_lines):
            raise ValueError("Display rows must preserve the exact alignment manuscript")
        if any(not 1 <= _letters(line) <= 10 for line in display_lines):
            raise ValueError("Each display row must contain one to ten letters or numbers")
        self.alignment_lines = list(alignment_lines)
        self.display_lines = list(display_lines)
        self.semantic_maps = [_LineMap(line) for line in alignment_lines]
        if any(not item.canonical for item in self.semantic_maps):
            raise ValueError("Each alignment line must contain readable text")
        self.semantic_starts, self.semantic_raw_starts = [], []
        self.groups, self.numeric_groups = [], []
        canonical_offset = raw_offset = 0
        for mapping in self.semantic_maps:
            self.semantic_starts.append(canonical_offset)
            self.semantic_raw_starts.append(raw_offset)
            for c0, c1, r0, r1, value in mapping.groups:
                group = (canonical_offset+c0, canonical_offset+c1,
                         raw_offset+r0, raw_offset+r1, value)
                self.groups.append(group)
                folded = unicodedata.normalize("NFKC", mapping.raw[r0:r1]).lower()
                if value and _NUMERIC_TOKEN.fullmatch(folded):
                    self.numeric_groups.append(group)
            canonical_offset += len(mapping.canonical)
            raw_offset += len(mapping.raw)
        self.script = "".join(item.canonical for item in self.semantic_maps)
        self.total_chars, self.total_raw = canonical_offset, raw_offset
        self._group_raw_ends = [group[3] for group in self.groups]
        self.raw_starts, self.raw_ends, offset = [], [], 0
        for line in display_lines:
            self.raw_starts.append(offset)
            offset += len(line)
            self.raw_ends.append(offset)
        self.starts = [self.canonical_at_raw(offset) for offset in self.raw_starts]
        self.ends = [self.canonical_at_raw(offset) for offset in self.raw_ends]
        self.norm_lines = [self.script[start:end] for start, end in zip(self.starts, self.ends)]
        assert "".join(self.norm_lines) == self.script

    def canonical_at_raw(self, offset):
        offset = max(0, min(int(offset), self.total_raw))
        index = bisect.bisect_right(self._group_raw_ends, offset)
        # A number/NFKC atom is never partially invented. Binary search also
        # keeps long manuscripts linearithmic when their display rows grow.
        return self.groups[index][0] if index < len(self.groups) else self.total_chars

    def semantic_row_for(self, cursor):
        return max(0, min(len(self.semantic_starts)-1,
                          bisect.bisect_right(self.semantic_starts, cursor)-1))

    def row_for(self, cursor):
        exact = bisect.bisect_left(self.starts, cursor)
        if exact < len(self.starts) and self.starts[exact] == cursor:
            return exact  # choose the first visual part of an unread atom
        return max(0, min(len(self.starts)-1, bisect.bisect_right(self.starts, cursor)-1))

    def raw_row_for(self, offset):
        return max(0, min(len(self.raw_starts)-1,
                          bisect.bisect_right(self.raw_starts, offset)-1))

    def raw_frontier(self, semantic_row, raw_count):
        return self.semantic_raw_starts[semantic_row] + raw_count


class DisplayMatcherView:
    def __init__(self, alignment_lines, display_lines, *, layout=None, inner=None):
        self.layout = layout or DisplayLayout(alignment_lines, display_lines)
        self.alignment_lines = self.layout.alignment_lines
        self.display_lines = self.layout.display_lines
        self.raw_lines = self.display_lines
        self.inner = inner or WebTextAlignmentV043(self.alignment_lines)
        self.norm_lines = self.layout.norm_lines
        self.starts, self.ends = self.layout.starts, self.layout.ends
        self.seek_index = 0
        self.seek_anchor = 0
        self._selected_tiny_pending = False

    @property
    def cursor(self):
        return self.inner.cursor

    @cursor.setter
    def cursor(self, value):
        self.inner.cursor = value

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def _line_for(self, cursor):
        return self.layout.row_for(cursor)

    def seek(self, index):
        if type(index) is not int or not 0 <= index < len(self.display_lines):
            raise ValueError("Display seek row is outside the manuscript")
        anchor = self.starts[index]
        self.inner.seek(self.layout.semantic_row_for(anchor))
        self.inner.cursor = anchor
        self.seek_index, self.seek_anchor = index, anchor
        self._selected_tiny_pending = 1 <= self.ends[index]-anchor <= 3

    def project(self, matched):
        result = copy.copy(matched)
        result.semantic_line_index = matched.line_index
        result.semantic_candidate_line_index = matched.candidate_line_index
        result.line_index = self._line_for(result.cursor)
        result.line_progress = ((result.cursor-self.starts[result.line_index]) /
                                max(1, len(self.norm_lines[result.line_index])))
        if result.candidate_end >= 0:
            result.candidate_line_index = self._line_for(max(0, result.candidate_end-1))
            result.candidate_progress = ((result.candidate_end-self.starts[result.candidate_line_index]) /
                                         max(1, len(self.norm_lines[result.candidate_line_index])))
        return result

    def add_event(self, *args, **kwargs):
        before = self.cursor
        matched = self.inner.add_event(*args, **kwargs)
        if not matched.advanced:
            matched = self._selected_tiny_completion(matched, before)
        return self.project(matched)

    def _selected_tiny_completion(self, result, before):
        """A whole explicitly selected residue, never an arbitrary word search."""
        start, end = self.starts[self.seek_index], self.ends[self.seek_index]
        target = self.script[start:end]
        transcript = self.inner.transcript
        query_start = len(transcript)-len(target)
        whole_since_seek = transcript == target
        new_whole_attempt = (self.inner.last_event_fresh_chars == len(target)
                             and transcript.endswith(target))
        if (not self._selected_tiny_pending or before != self.seek_anchor or before != start
                or not 1 <= len(target) <= 3 or not (whole_since_seek or new_whole_attempt)
                or self.inner.last_event_mode not in ("delta", "snapshot", "overlap")
                or self.inner.last_event_fresh_chars <= 0
                or query_start < max(self.inner._evidence_floor, self.inner._prefix_evidence_floor)):
            return result
        r0, r1 = self.layout.raw_starts[self.seek_index], self.layout.raw_ends[self.seek_index]
        if any(not r0 <= a < b <= r1 for _, _, a, b, _ in self.layout.numeric_groups
               if a < r1 and b > r0):
            return result  # never accept one visual piece of a quantity
        # The user selected this exact row. Repeated words elsewhere are not
        # search alternatives: this branch never searches another position.
        operations = [(query_start+i, query_start+i+1, start+i, start+i+1, True)
                      for i in range(len(target))]
        support, conflicts = self.inner._supported(operations)
        if conflicts or len(support) != len(target):
            return result
        if not all(any(lo <= query < hi for lo, hi, _ in self.inner._source_event_spans)
                   for query, _ in support):
            return result
        self.inner.cursor = end
        result.cursor, result.line_index, result.advanced = end, self.inner._line_for(end), True
        result.line_progress = ((end-self.inner.starts[result.line_index]) /
                                max(1, len(self.inner.norm_lines[result.line_index])))
        result.confidence = result.candidate_confidence = 1.0
        result.evidence_chars = result.candidate_evidence_chars = len(target)
        result.matched_text = target
        result.reason = "selected_display_residue_v0427"
        result.candidate_start, result.candidate_end = start, end
        result.candidate_line_index = self.inner._line_for(max(0, end-1))
        result.candidate_rejection = ""
        result.recovery_reason = "whole_selected_display_residue"
        self._selected_tiny_pending = False
        return self.inner._apply_path_evidence(result, operations)

    def add_delta(self, text, event_id=None):
        return self.add_event(text, mode="delta", event_id=event_id)

    def get_layout_diagnostics(self):
        return {"alignment_row_count": len(self.alignment_lines),
                "display_row_count": len(self.display_lines), "canonical_chars": len(self.script),
                "requested_display_index": self.seek_index, "seek_anchor_cursor": self.seek_anchor,
                "semantic_start_index": self.layout.semantic_row_for(self.seek_anchor)}
