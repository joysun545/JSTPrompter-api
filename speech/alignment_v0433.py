"""A narrow three-character transition fallback beside verified live context.

The historical matcher retains priority and performs every commit.  Only a
fully observed short semantic row followed by a real next-row prefix can add a
candidate; physical window events and the preceding committed ending must all
remain accountable.  ASR text and controller thresholds are never changed.
"""
from __future__ import annotations

import json
import unicodedata

from speech.alignment_v043 import WebTextAlignmentV043
from speech.alignment_v0423 import _alignment
from speech.reading_progress_v0423 import _LineMap


class WebTextAlignmentV0433(WebTextAlignmentV043):
    MARKER = "three_character_context_v0433"

    def __init__(self, lines, **kwargs):
        self._short_transition_active = False
        self._short_transition_source = None
        self._short_transition_sources = set()
        self._short_transition_applied = False
        self._short_transition_count = 0
        self._short_transition_last = None
        super().__init__(lines, **kwargs)
        self._short_transition_script_ordinary = [ordinary
            for line in self.raw_lines for ordinary in self._ordinary_positions(_LineMap(line))]

    @staticmethod
    def _window_identity(event_id):
        """Recognize the existing native, public and captured window identities."""
        if not isinstance(event_id, (tuple, list)) or not event_id or event_id[-1] != "window":
            return False
        integer = lambda value: type(value) is int and value >= 0
        if len(event_id) == 4:
            return all(integer(value) for value in event_id[:3])
        if len(event_id) == 5:
            return isinstance(event_id[0], str) and bool(event_id[0]) and all(
                integer(value) for value in event_id[1:4])
        return (len(event_id) == 3 and event_id[0] == "captured"
                and integer(event_id[1]))

    @staticmethod
    def _ordinary_positions(mapping):
        positions = [False] * len(mapping.canonical)
        for start, end, raw_start, raw_end, value in mapping.groups:
            raw = mapping.raw[raw_start:raw_end]
            ordinary = (end-start == 1 and len(raw) == 1 and len(value) == 1
                        and unicodedata.category(raw).startswith("L")
                        and not value.isdigit())
            if ordinary:
                positions[start] = True
        return positions

    def seek(self, index):
        super().seek(index)
        self._short_transition_active = False
        self._short_transition_source = None
        self._short_transition_sources = set()
        self._short_transition_applied = False
        self._short_transition_count = 0
        self._short_transition_last = None

    def endpoint_boundary(self):
        super().endpoint_boundary()
        self._short_transition_sources.clear()
        self._short_transition_applied = False

    def short_transition_diagnostics(self):
        """Metadata only; a rejected candidate is never an application."""
        return {"applied": self._short_transition_applied,
                "applied_count": self._short_transition_count,
                "last_application": ({key: (list(value) if isinstance(value, list) else value)
                                      for key, value in self._short_transition_last.items()}
                                     if self._short_transition_last else None)}

    def add_event(self, text, mode="delta", event_id=None):
        old = self.transcript
        active = mode == "delta" and self._window_identity(event_id)
        identity = (json.dumps(event_id, ensure_ascii=False, sort_keys=True, default=str)
                    if active else None)
        self._short_transition_active = active
        self._short_transition_source = identity
        self._short_transition_applied = False
        try:
            result = super().add_event(text, mode=mode, event_id=event_id)
            if (active and self.last_event_fresh_chars > 0 and result.reason != "duplicate_event"
                    and self.transcript.startswith(old)):
                self._short_transition_sources.add(identity)
            retained = {source for _, _, source in self._source_event_spans}
            self._short_transition_sources.intersection_update(retained)
            candidate = getattr(result, "recovery_candidate", None)
            if (result.advanced and candidate
                    and candidate.get("short_transition") == self.MARKER):
                self._short_transition_applied = True
                self._short_transition_count += 1
                self._short_transition_last = {
                    key: (list(candidate[key]) if isinstance(candidate[key], list) else candidate[key])
                    for key in (
                        "short_transition", "short_transition_reason", "start", "end",
                        "transition_rows", "next_prefix_chars", "duplicate_prefix_chars",
                        "physical_witnesses", "query_start")}
            return result
        finally:
            self._short_transition_active = False
            self._short_transition_source = None

    def _window_witnesses(self, support):
        allowed = self._short_transition_sources | {self._short_transition_source}
        witnesses = set()
        for query, target in support:
            if (not 0 <= query < len(self.transcript) or not 0 <= target < len(self.script)
                    or self.transcript[query] != self.script[target]):
                return None
            spans = [(start, end, source) for start, end, source in self._source_event_spans
                     if start <= query < end]
            if any(not 0 <= start < end <= len(self.transcript) for start, end, _ in spans):
                return None
            owners = {source for _, _, source in spans}
            if not owners or not owners <= allowed:
                return None
            # Stored identities also have to retain the real window shape.
            for source in owners:
                try:
                    valid = self._window_identity(json.loads(source))
                except (TypeError, ValueError):
                    valid = False
                if not valid:
                    return None
            witnesses.update(owners)
        return witnesses

    def _short_transition_competitor(self, item, current):
        """Veto comparable 5/6-character explanations without the old min8 gate."""
        query_start = item["query_start"]
        query = self.transcript[query_start:]
        size = len(query)
        # A competing phrase may straddle the local window's outer row edge.
        # Complete those intersecting spans without widening authorization.
        lower = max(0, self.starts[max(0, current-2)]-(size-1))
        upper = min(len(self.script), self.ends[min(len(self.norm_lines)-1, current+4)]+size-1)
        # Identical overlapping phrases are ambiguous even when their endpoints
        # are nearer than the historical three-position comparison margin.
        for start in range(lower, upper-size+1):
            if start != item["start"] and self.script[start:start+size] == query:
                return True
        for cost, start, end, path in _alignment(query, self.script[lower:upper]):
            start, end = start+lower, end+lower
            if (abs(end-item["end"]) <= 3 or cost > .850000001
                    or not self._whole_numeric_span(self.script, start, end)):
                continue
            operations = [(query_start+q0, query_start+q1, lower+t0, lower+t1, exact)
                          for q0, q1, t0, t1, exact in path]
            support, conflicts = self._supported(operations)
            targets = {target for _, target in support}
            numbers = {position for position in range(start, end)
                       if self.script[position].isdigit()}
            if conflicts or not numbers <= targets or len(targets) < size-1:
                continue
            quality = 1-cost/max(size, end-start, 1)
            score = len(targets)-cost*1.3+quality*2
            if score >= item["evidence_score"]-.8:
                return True
        return False

    def _short_transition_candidates(self, before):
        if not self._short_transition_active or not self._path or not self.norm_lines:
            return []
        current = self._line_for(before)
        if (current <= 0 or current+1 >= len(self.norm_lines)
                or before != self.starts[current] or len(self.norm_lines[current]) != 3
                or len(self.norm_lines[current+1]) < 2):
            return []
        previous = self._path[-1]
        if (not previous[4] or previous[1]-previous[0] != 1
                or previous[3]-previous[2] != 1 or previous[3] != before):
            return []
        floor = max(self._evidence_floor, self._prefix_evidence_floor,
                    self._context_evidence_floor)
        tail_start = before-4
        if tail_start < self.starts[current-1]:
            return []
        prior = [op for op in self._path if tail_start <= op[2] < before
                 and op[3] <= before and op[0] >= floor]
        prior_support, conflicts = self._supported(prior)
        if conflicts or {target for _, target in prior_support} != set(range(tail_start, before)):
            return []
        prior_witnesses = self._window_witnesses(prior_support)
        if prior_witnesses is None or len(prior_witnesses) < 2:
            return []
        ordinary = self._ordinary_positions(_LineMap(self.raw_transcript))
        if (len(ordinary) != len(self.transcript)
                or not all(self._short_transition_script_ordinary[tail_start:before])
                or not all(ordinary[q] for q, _ in prior_support)):
            return []
        candidates = []
        for prefix in (2, 3):
            if len(self.norm_lines[current+1]) < prefix:
                continue
            end = self.starts[current+1]+prefix
            size = end-before
            qstart = len(self.transcript)-size
            gap = qstart-previous[1]
            if (qstart < floor or gap not in (0, 1)
                    or self.transcript[qstart:] != self.script[before:end]
                    or not all(self._short_transition_script_ordinary[before:end])
                    or not all(ordinary[qstart:])
                    or not self._whole_numeric_span(self.script, tail_start, end)
                    or not self._whole_numeric_span(self.transcript, qstart, len(self.transcript))):
                continue
            if gap and (not ordinary[previous[1]]
                        or self.transcript[previous[1]] != self.script[before-1]):
                continue
            operations = ([(previous[1], qstart, before, before, False)] if gap else [])
            operations += [(qstart+i, qstart+i+1, before+i, before+i+1, True)
                           for i in range(size)]
            support, conflicts = self._supported(operations)
            witnesses = self._window_witnesses(support)
            fresh_start = len(self.transcript)-self.last_event_fresh_chars
            if (conflicts or len(support) != size or witnesses is None or len(witnesses) < 2
                    or not any(q >= fresh_start and target == end-1
                               and any(lo <= q < hi and source == self._short_transition_source
                                       for lo, hi, source in self._source_event_spans)
                               for q, target in support)):
                continue
            cost = gap*.85
            quality = size/(size+gap)
            score = size-cost*1.3+quality*2
            item = {"row": current+1, "start": before, "end": end,
                    "query_start": qstart, "support": size, "quality": quality,
                    "cost": cost, "evidence_score": score, "score": score-.8,
                    "operations": operations, "conflicts": [], "anchored_current_row": False,
                    "short_transition": self.MARKER,
                    "short_transition_reason": "verified_exact_transition_next_prefix",
                    "transition_rows": [current, current+1], "next_prefix_chars": prefix,
                    "duplicate_prefix_chars": gap, "physical_witnesses": len(witnesses)}
            if not self._short_transition_competitor(item, current):
                candidates.append(item)
        return sorted(candidates, key=lambda item: item["score"], reverse=True)

    def _recovery_candidates(self, before):
        candidates = super()._recovery_candidates(before)
        if candidates:
            return candidates
        return self._short_transition_candidates(before)
