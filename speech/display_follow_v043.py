"""Preserved follow guards with display-row maps and semantic reread context."""
from __future__ import annotations

import copy
import json

from speech.alignment_v043 import WebTextAlignmentV043
from speech.alignment_v0423 import _NUMBER
from speech.display_alignment_v043 import DisplayMatcherView
from speech.follow_recovery_v0423 import FollowRecoveryBridge
from speech.reading_progress_v0423 import ReadingProgressTracker
from speech.row_evidence_v0423 import RowEvidenceTracker


class DisplayReadingProgressTracker:
    def __init__(self, matcher, atomic_gate=None):
        self.layout = matcher.layout
        self.tracker = ReadingProgressTracker(matcher.alignment_lines)
        self.requested_row = matcher.seek_index
        self.initial_anchor = matcher.seek_anchor
        self.atomic_gate = atomic_gate
        self.last_frame = None

    def update(self, matcher, matched, reading_cursor, inference_event=None, **kwargs):
        inner = matcher.inner
        epoch = str(kwargs.get("epoch", ""))
        tracker = self.tracker
        fresh_epoch = tracker.epoch != epoch and epoch not in tracker._seen_epochs
        if fresh_epoch:
            # Preserve the requested visual row, including a seek within an
            # atomic quantity, while anchoring matching at a real canonical
            # boundary. Nothing before the requested row is painted as read.
            self.requested_row = matcher.seek_index
            self.initial_anchor = matcher.seek_anchor
            tracker.cursor = tracker.committed_cursor = self.initial_anchor
            tracker.epoch = epoch
            tracker._seen_epochs.add(epoch)
            tracker._segment_raw = tracker._last_raw = ""
            tracker._prefix_row = tracker._row_for(self.initial_anchor)
            tracker._last_basis = id(inner)
        frame = tracker.update(inner, matched, reading_cursor, inference_event, **kwargs)
        raw = self.layout.raw_frontier(frame["line_index"], frame["raw_char_count"])
        gate = self.atomic_gate(matcher) if self.atomic_gate is not None else None
        if gate and raw > gate["raw_span"][0]:
            if self.last_frame is not None and self.last_frame["epoch"] == frame["epoch"]:
                return {**self.last_frame, "advanced": False, "fresh": False,
                        "reset": False, "source": "hold"}
            raw = self.layout.raw_starts[self.requested_row]
            frame = {**frame, "cursor": self.initial_anchor, "advanced": False,
                     "fresh": False, "source": "hold"}
        row = self.layout.raw_row_for(raw)
        if row < self.requested_row:
            row, count = self.requested_row, 0
        else:
            count = max(0, min(len(self.layout.display_lines[row]), raw-self.layout.raw_starts[row]))
        self.last_frame = {**frame, "line_index": row, "raw_char_count": count,
                           "raw_line_length": len(self.layout.display_lines[row]),
                           "reset": bool(frame["reset"] or fresh_epoch)}
        return dict(self.last_frame)


class _BoundedSemanticMatcher(WebTextAlignmentV043):
    def __init__(self, lines, layout):
        self.layout = layout
        self.first_row, self.last_row = 0, len(layout.display_lines)-1
        super().__init__(lines)

    def _candidate_rows(self):
        first = self.layout.semantic_row_for(self.layout.starts[self.first_row])
        last = self.layout.semantic_row_for(self.layout.ends[self.last_row])
        return [row for row in super()._candidate_rows() if first <= row <= last]

    def _recovery_candidates(self, before):
        limit = self.layout.ends[self.last_row]
        return [item for item in super()._recovery_candidates(before) if item["end"] <= limit]

    def add_event(self, *args, **kwargs):
        before, path = self.cursor, list(self._path)
        result = super().add_event(*args, **kwargs)
        if result.cursor > self.layout.ends[self.last_row]:
            self.cursor, self._path = before, path
            result.cursor, result.line_index, result.advanced = before, self._line_for(before), False
            result.controller_confidence = result.confidence = 0.0
            result.controller_evidence_chars = result.evidence_chars = 0
            result.controller_bridge_chars = 0
            result.recovery_reason = "outside_visible_display_neighborhood"
        return result


class _VisibleDisplayObserver(DisplayMatcherView):
    def __init__(self, matcher, first_row, last_row):
        inner = _BoundedSemanticMatcher(matcher.alignment_lines, matcher.layout)
        super().__init__(matcher.alignment_lines, matcher.display_lines, layout=matcher.layout, inner=inner)
        self.first_row, self.last_row = first_row, last_row
        self.seek(first_row)

    def add_event(self, *args, **kwargs):
        self.inner.first_row = max(0, min(self.first_row, len(self.display_lines)-1))
        self.inner.last_row = max(self.inner.first_row, min(self.last_row, len(self.display_lines)-1))
        return super().add_event(*args, **kwargs)


class DisplayFollowRecoveryBridge(FollowRecoveryBridge):
    def __init__(self, lines, matcher, controller, progress_epoch_prefix="reading"):
        super().__init__(lines, matcher, controller, progress_epoch_prefix=progress_epoch_prefix)
        self.row_evidence_tracker = RowEvidenceTracker(lines)
        # These strings are slices of the original canonical script, not a
        # second numerical parsing of the short display fragments.
        self.row_evidence_tracker.lines = list(matcher.norm_lines)
        self.last_atomic_display_span = None
        self.last_atomic_gate = None
        self._verified_numeric = set()
        self._numeric_witnesses = {}
        self._last_atomic_raw = matcher.raw_transcript
        self.reading_progress_tracker = DisplayReadingProgressTracker(matcher, self._missing_atomic_number)
        self.last_reading_progress.update(line_index=matcher.seek_index,
                                         raw_line_length=len(lines[matcher.seek_index]),
                                         raw_char_count=0, cursor=matcher.seek_anchor)

    def _observe(self, text, mode, identity):
        display = self.controller.display_line
        high_row = self.matcher._line_for(self.matcher.cursor)
        if self._observer is None or (not self._following_local and self._observer_display != display):
            self._observer = _VisibleDisplayObserver(self.matcher, display, min(high_row, display+2))
            self._observer_display = display
            self._epoch_rebased = False
        if self._following_local and self._epoch_rebased:
            current = self._observer._line_for(self._observer.cursor)
            self._observer.first_row, self._observer.last_row = current, current+2
        else:
            self._observer.last_row = max(self._observer.first_row, min(high_row, self._observer.first_row+2))
        # Only the compact M1.3 controller can extend an already witnessed
        # local phrase to the next visual fragment of that same sentence.
        limit = getattr(self, '_split_end', None)
        if limit and self._observer.last_row == display+2:
            self._observer.last_row += 1
        local = self._observer.add_event(text, mode=mode, event_id=identity)
        self._candidate = {"row": local.candidate_line_index, "start": local.candidate_start,
                           "end": local.candidate_end, "cursor": local.cursor,
                           "advanced": bool(local.advanced), "support": local.controller_evidence_chars,
                           "confidence": local.controller_confidence,
                           "reason": local.recovery_reason, "source": local.controller_evidence_source}
        return local

    def _complete_numbers(self, matcher):
        support, conflicts = matcher._supported(matcher._path)
        if conflicts:
            return set()
        floor = max(matcher._evidence_floor, matcher._prefix_evidence_floor)
        targets = {target for query, target in support if query >= floor}
        return {(c0, c1) for c0, c1, _, _, _ in self.matcher.layout.numeric_groups
                if set(range(c0, c1)) <= targets}

    def _number_witnesses(self, matcher):
        support, conflicts = matcher._supported(matcher._path)
        if conflicts:
            return {}
        floor = max(matcher._evidence_floor, matcher._prefix_evidence_floor)
        support = [(query, target) for query, target in support if query >= floor]
        witnesses = {}
        for c0, c1, _, _, value in self.matcher.layout.numeric_groups:
            for token in _NUMBER.finditer(matcher.transcript):
                if token.group() != value:
                    continue
                targets = {target for query, target in support
                           if token.start() <= query < token.end() and c0 <= target < c1}
                if set(range(c0, c1)) <= targets:
                    witnesses.setdefault((c0, c1), set()).add((token.start(), token.end(), token.group()))
        return witnesses

    def _missing_atomic_number(self, matcher, *, allow_cached=True):
        proven = self._complete_numbers(matcher)
        if allow_cached:
            proven |= self._verified_numeric
        layout, display = self.matcher.layout, self.controller.display_line
        for c0, c1, r0, r1, _ in layout.numeric_groups:
            first, last = layout.raw_row_for(r0), layout.raw_row_for(max(r0, r1-1))
            if (first < last and display <= last and
                    (first <= display or matcher.cursor > c0) and (c0, c1) not in proven):
                return {"canonical_span": [c0, c1], "raw_span": [r0, r1],
                        "reason": "unverified_display_atomic_quantity"}
        return None

    def _qualifies(self, local):
        if self._observer is not None and self._missing_atomic_number(
                self._observer, allow_cached=self._epoch_rebased):
            return False
        limit = getattr(self, '_split_end', None)
        display = self.controller.display_line
        if limit and local.candidate_line_index == display+3:
            if (local.candidate_end != limit or local.candidate_start != self.matcher.starts[display+2]
                    or local.controller_confidence != 1 or local.controller_evidence_chars < 8):
                return False
            # The projected row is the *end* of the match. Retain the
            # original start-row bound and all original qualification tests.
            local = copy.copy(local)
            local.candidate_line_index = display+2
        return super()._qualifies(local)

    def _rebase(self, now):
        self._verified_numeric.clear()
        self._numeric_witnesses.clear()
        return super()._rebase(now)

    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        event = inference_event if isinstance(inference_event, dict) else {}
        endpoint = bool(endpoint or event.get("is_final") or event.get("kind") in ("endpoint", "stop"))
        raw = self.matcher.raw_transcript
        mode = event.get("text_mode", getattr(matched, "delta_mode", "delta"))
        revised = mode == "tail_revision" or bool(self._last_atomic_raw and not raw.startswith(self._last_atomic_raw))
        self._last_atomic_raw = raw
        if revised:
            self._verified_numeric.clear()
            self._numeric_witnesses.clear()
        # Appending one digit can revise a canonical number without changing
        # the textual prefix (12 -> 123). Cached equality belongs to complete
        # token spans, not merely to an old transcript prefix.
        tokens = {(token.start(), token.end(), token.group())
                  for token in _NUMBER.finditer(self.matcher.transcript)}
        self._numeric_witnesses = {key: values & tokens for key, values in self._numeric_witnesses.items()
                                  if values & tokens}
        self._verified_numeric = set(self._numeric_witnesses)
        if self.matcher._supported(self.matcher._path)[1]:
            self._numeric_witnesses.clear()
            self._verified_numeric.clear()
        identity = event.get("event_id")
        is_new = identity is not None and json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str) not in self._seen_events
        if (is_new and not endpoint and not revised and matched is not None and matched.advanced
                and self.matcher.last_event_fresh_chars > 0):
            for key, values in self._number_witnesses(self.matcher).items():
                self._numeric_witnesses.setdefault(key, set()).update(values)
            self._verified_numeric = set(self._numeric_witnesses)
        self.last_atomic_gate = self._missing_atomic_number(self.matcher)
        gated = matched
        if self.last_atomic_gate and matched is not None:
            # Empty canonical pieces of one number must not enter the old
            # ordinary-short-row trust branch using an unrelated tail match.
            gated = copy.copy(matched)
            gated.controller_confidence = 0.0
            gated.controller_evidence_chars = gated.controller_bridge_chars = 0
        prior_display = self.controller.display_line
        phone = getattr(self, 'phone_precision', None)
        if (phone and is_new and not endpoint and not revised and not self.last_atomic_gate
                and self._following_local and not self._epoch_rebased and self._observer
                and not getattr(matched, 'numeric_conflicts', ())):
            self._split_end = phone.split_prefix(self, event, now)
        try:
            cue = super().update(gated, now, rms, inference_event, endpoint)
        finally:
            self._split_end = None
        self.last_atomic_display_span = None
        if (endpoint or not cue.fresh_match or not cue.trusted_match or not cue.speech_active
                or cue.resume_guard or not cue.switched or matched is None
                or not matched.advanced or self.last_input_evidence_source.startswith("reread:")):
            return cue
        support, conflicts = self.matcher._supported(self.matcher._path)
        if conflicts:
            return cue
        targets = {target for _, target in support}
        fresh_start = len(self.matcher.transcript)-self.matcher.last_event_fresh_chars
        layout = self.matcher.layout
        for c0, c1, r0, r1, _ in layout.numeric_groups:
            first, last = layout.raw_row_for(r0), layout.raw_row_for(max(r0, r1-1))
            if (last <= cue.display_line_index or not first <= prior_display <= last
                    or c1 > self.reading_cursor or not set(range(c0, c1)) <= targets
                    or not any(q >= fresh_start and c0 <= target < c1 for q, target in support)):
                continue
            # Every intervening row must lie wholly inside this one verified
            # atomic quantity. No ordinary words can be skipped by this rule.
            if any(not r0 <= layout.raw_starts[row] < layout.raw_ends[row] <= r1
                   for row in range(prior_display+1, last)):
                continue
            self.controller.display_line = cue.display_line_index = last
            cue.reason = "verified_atomic_display_span"
            cue.preparing_line_index = None
            self.last_atomic_display_span = {"canonical_span": [c0, c1], "raw_span": [r0, r1],
                                             "from": prior_display, "to": last}
            break
        return cue

    def diagnostics(self):
        return {**super().diagnostics(), "display_layout": self.matcher.get_layout_diagnostics(),
                "atomic_display_span": self.last_atomic_display_span,
                "atomic_quantity_gate": self.last_atomic_gate}
