"""Verified short-row evidence; this helper never advances a matcher or cue.

Every witness belongs to a new model event and to real exact operations in the
chosen reading matcher's committed path.  Evidence survives a row-local path
replacement, but never an endpoint, revision, seek or reading-basis change.
"""
from __future__ import annotations

import json
import math

from speech.alignment_v0411 import normalize_alignment


def _identity(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class RowEvidenceTracker:
    def __init__(self, lines):
        self.lines = [normalize_alignment(line) for line in lines]
        self._rows = {}
        self._seen = set()
        self._basis = None
        self._matcher_identity = None
        self._epoch = 0
        self._floor = 0
        self._last_transcript = ""
        self._last_cursor = None
        self._last_proof = {}
        self._reset_reason = "initial"
        self._query_events = []

    def reset(self, reason="explicit_reset", basis_id=None):
        self._rows.clear()
        self._query_events.clear()
        self._epoch += 1
        self._reset_reason = str(reason)
        if "endpoint" in str(reason) or "revision" in str(reason):
            self._floor = max(self._floor, len(self._last_transcript))
        else:
            self._floor = 0
        self._last_cursor = None
        self._last_transcript = ""
        if basis_id is not None:
            self._basis = _identity(basis_id)
        # Identities are session-wide.  Replaying an old packet after a reset
        # must not create a second witness in a new evidence epoch.
        self._last_proof = {"eligible": False, "reason": self._reset_reason, "epoch": self._epoch}

    def _frame(self, matcher, row, reason, event_identity=None, reading_cursor=None):
        valid = 0 <= row < len(matcher.norm_lines)
        start = matcher.starts[row] if valid else 0
        end = matcher.ends[row] if valid else 0
        state = self._rows.get(row, {})
        positions = sorted(state.get("positions", set()))
        witnesses = list(state.get("witnesses", {}))
        return {
            "eligible": False, "row_index": row, "row_length": end - start,
            "row_start": start, "row_end": end,
            "support_chars": len(positions), "coverage": len(positions) / max(1, end - start),
            "support_positions": positions, "fresh_target_positions": [],
            "witness_count": len(witnesses), "witness_ids": witnesses,
            "completion_path": "none", "numeric_conflicts": list(state.get("conflicts", [])),
            "ambiguous": False, "reason": reason,
            "next_row_index": row + 1, "next_support_chars": 0,
            "next_support_positions": [], "next_prefix_confirmed": False,
            "epoch": self._epoch, "basis_id": self._basis,
            "event_identity": event_identity,
            "reading_cursor": matcher.cursor if reading_cursor is None else reading_cursor,
            "fresh_query_span": [], "candidate_span": [],
        }

    def _finish(self, frame):
        self._last_proof = frame
        return dict(frame)

    @staticmethod
    def _prefix(positions, start, length):
        count = 0
        while count < length and start + count in positions:
            count += 1
        return count

    def _ambiguous_prefix(self, matcher, row, prefix, displayed):
        if prefix < 4:
            return False
        text = matcher.norm_lines[row][:prefix]
        for other in range(max(0, displayed), min(len(matcher.norm_lines), displayed + 3)):
            if other != row and matcher.norm_lines[other].startswith(text):
                return True
        return False

    def observe(self, matcher, matched, display_row, inference_event=None, *, event_id=None,
                reading_cursor=None, active_audio=True, endpoint=False, revision=False,
                basis_id=None):
        """Return a one-event proof dictionary without changing ``matcher``.

        ``inference_event`` is the real model-event dict containing asr_delta
        and a unique event_id.  An explicit event_id is also accepted when a
        caller already authenticated the event.  Buffering ticks pass None.
        ``basis_id`` must change on seek/rebase or a chosen reading track swap.
        """
        row = int(display_row)
        cursor = int(matcher.cursor if reading_cursor is None else reading_cursor)
        basis = _identity(id(matcher) if basis_id is None else basis_id)
        if self._basis != basis or self._matcher_identity != id(matcher):
            self.reset("reading_basis_changed", basis_id=basis_id)
            self._basis = basis
            self._matcher_identity = id(matcher)
        transcript = str(matcher.transcript)
        event = inference_event if isinstance(inference_event, dict) else {}
        mode = event.get("text_mode", getattr(matched, "delta_mode", "delta"))
        endpoint = bool(endpoint or event.get("kind") in ("endpoint", "stop") or event.get("is_final"))
        if endpoint:
            self.reset("endpoint_boundary", basis_id=basis_id)
            self._basis, self._matcher_identity = basis, id(matcher)
            self._floor = max(self._floor, len(transcript))
            self._last_transcript = transcript
            return self._finish(self._frame(matcher, row, "endpoint_zero_evidence", reading_cursor=cursor))
        changed = bool(self._last_transcript and not transcript.startswith(self._last_transcript))
        if revision or mode == "tail_revision" or changed:
            self.reset("transcript_revision", basis_id=basis_id)
            self._basis, self._matcher_identity = basis, id(matcher)
            self._floor = len(transcript)
            self._last_transcript = transcript
            return self._finish(self._frame(matcher, row, "revision_zero_evidence", reading_cursor=cursor))
        if self._last_cursor is not None and cursor < self._last_cursor:
            self.reset("controlled_reading_rebase", basis_id=basis_id)
            self._basis, self._matcher_identity = basis, id(matcher)

        prior_query_length = len(self._last_transcript)
        self._last_transcript = transcript
        identity_value = event_id if event_id is not None else event.get("event_id")
        if identity_value is None and "seq" in event:
            identity_value = (event.get("session_id"), event["seq"], event.get("kind"))
        if identity_value is None:
            return self._finish(self._frame(matcher, row, "no_new_model_event", reading_cursor=cursor))
        identity = _identity(identity_value)
        frame = self._frame(matcher, row, "insufficient_row_evidence", identity, cursor)
        if identity in self._seen:
            frame["reason"] = "duplicate_event"
            return self._finish(frame)
        self._seen.add(identity)
        text = event.get("asr_delta", event.get("text"))
        if text is not None and not normalize_alignment(text):
            frame["reason"] = "empty_asr_event"
            return self._finish(frame)
        if not active_audio:
            frame["reason"] = "inactive_audio"
            return self._finish(frame)
        if (not 0 <= row < len(matcher.norm_lines)
                or list(matcher.norm_lines) != self.lines):
            frame["reason"] = "row_coordinate_mismatch"
            return self._finish(frame)
        # A model chunk is physical evidence even before the minimum matcher
        # commit length is met. Keep only its new query interval; later real
        # alignment operations decide which of those characters actually match.
        fresh_count = max(0, int(getattr(matcher, "last_event_fresh_chars", 0)))
        fresh_start = max(prior_query_length, len(transcript) - fresh_count, 0)
        physical_span_added = False
        if fresh_count:
            floor = max(self._floor, int(getattr(matcher, "_evidence_floor", 0)))
            start = max(floor, fresh_start)
            if start < len(transcript):
                self._query_events.append({"identity": identity, "start": start,
                                           "end": len(transcript)})
                physical_span_added = True
            self._query_events = [item for item in self._query_events
                                  if item["end"] > max(floor, len(transcript) - 96)]
        if not physical_span_added:
            frame["reason"] = "no_new_query_span"
            return self._finish(frame)
        ambiguous = bool(getattr(matched, "ambiguous", False)
                         or "ambiguous" in str(getattr(matched, "recovery_reason", ""))
                         or "ambiguous" in str(getattr(matched, "candidate_rejection", "")))
        if ambiguous:
            frame.update(reason="ambiguous_candidate", ambiguous=True)
            return self._finish(frame)
        if (matched is None or not matched.advanced or not fresh_count
                or matched.cursor != cursor or matched.candidate_end != cursor
                or cursor > matcher.cursor):
            frame["reason"] = "no_fresh_committed_advance"
            return self._finish(frame)
        if (getattr(matched, "controller_evidence_chars", matched.evidence_chars) < 4
                or getattr(matched, "controller_confidence", matched.confidence) < 0.68):
            frame["reason"] = "insufficient_real_input_support"
            return self._finish(frame)
        if self._last_cursor is not None and cursor <= self._last_cursor:
            frame["reason"] = "nonadvancing_reading_position"
            return self._finish(frame)
        self._last_cursor = cursor
        floor = max(self._floor, int(getattr(matcher, "_evidence_floor", 0)))
        frame["fresh_query_span"] = [fresh_start, len(transcript)]
        frame["candidate_span"] = [matched.candidate_start, matched.candidate_end]
        operations = []
        for operation in getattr(matcher, "_path", []):
            if not isinstance(operation, (tuple, list)) or len(operation) != 5:
                continue
            q0, q1, t0, t1, exact = operation
            if not all(isinstance(value, int) for value in (q0, q1, t0, t1)):
                continue
            if not (floor <= q0 <= q1 <= len(transcript) and 0 <= t0 <= t1 <= cursor):
                continue
            if exact and q1 - q0 == t1 - t0 == 1:
                if transcript[q0] != matcher.script[t0]:
                    continue
            operations.append((q0, q1, t0, t1, bool(exact)))
        support, conflicts = matcher._supported(operations)
        support = {(q, t) for q, t in support
                   if q >= floor and 0 <= q < len(transcript) and 0 <= t < cursor
                   and transcript[q] == matcher.script[t]}
        fresh = {(q, t) for q, t in support if q >= fresh_start}
        frame["fresh_target_positions"] = sorted({target for _, target in fresh})
        if not fresh:
            frame["reason"] = "no_actual_fresh_target_support"
            return self._finish(frame)

        # Cache every actually supported nearby row, including the next row
        # before it becomes visible.  Old path segments may be replaced by a
        # later row-local match, so the verified witnesses live here by epoch.
        for target_row in range(max(0, row - 1), min(len(self.lines), row + 3)):
            start, end = matcher.starts[target_row], matcher.ends[target_row]
            row_support = {(q, t) for q, t in support if start <= t < end}
            row_fresh = {(q, t) for q, t in fresh if start <= t < end}
            row_ops = [op for op in operations if start <= op[2] < end]
            _, row_conflicts = matcher._supported(row_ops)
            state = self._rows.setdefault(target_row, {"positions": set(), "witnesses": {}, "conflicts": [], "last_target": -1})
            if row_conflicts:
                state["conflicts"] = sorted(set(map(tuple, state["conflicts"])) | set(map(tuple, row_conflicts)))
            if row_support:
                old_max = state["last_target"]
                state["positions"].update(target for _, target in row_support)
                for source in self._query_events:
                    actual = {(q, t) for q, t in row_support
                              if source["start"] <= q < source["end"]}
                    if actual:
                        state["witnesses"][source["identity"]] = {
                            "reading_cursor": cursor,
                            "fresh_target_positions": sorted({target for _, target in actual}),
                            "query_span": [source["start"], source["end"]],
                        }
                state["last_target"] = max(old_max, max(target for _, target in row_support))
        # Retain at most a small neighborhood, never a full-session proof bank.
        self._rows = {key: value for key, value in self._rows.items() if row - 2 <= key <= row + 3}
        frame = {**frame, **self._frame(matcher, row, "insufficient_row_evidence", identity, cursor),
                 "fresh_target_positions": sorted({target for _, target in fresh}),
                 "fresh_query_span": [fresh_start, len(transcript)],
                 "candidate_span": [matched.candidate_start, matched.candidate_end]}
        state = self._rows.get(row, {})
        current_positions = state.get("positions", set())
        current_witnesses = state.get("witnesses", {})
        length = len(matcher.norm_lines[row])
        start, end = matcher.starts[row], matcher.ends[row]
        if not 5 <= length <= 12:
            frame["reason"] = "outside_short_row_range"
            return self._finish(frame)
        next_row = row + 1
        next_state = self._rows.get(next_row, {})
        next_positions = next_state.get("positions", set())
        next_length = len(self.lines[next_row]) if next_row < len(self.lines) else 0
        next_start = matcher.starts[next_row] if next_row < len(self.lines) else 0
        next_prefix = self._prefix(next_positions, next_start, next_length)
        frame.update(next_support_chars=next_prefix,
                     next_support_positions=list(range(next_start, next_start + next_prefix)))
        numerical = list(state.get("conflicts", [])) + list(next_state.get("conflicts", []))
        frame["numeric_conflicts"] = sorted(set(map(tuple, numerical)))
        if frame["numeric_conflicts"]:
            frame["reason"] = "numeric_conflict"
            return self._finish(frame)
        if any(character.isdigit() and start + offset not in current_positions
               for offset, character in enumerate(matcher.norm_lines[row])):
            # A deletion/insertion alignment can avoid a numeric substitution
            # operation.  Missing proof of a quantity is not numeric equality.
            frame["reason"] = "unverified_numeric_token"
            return self._finish(frame)
        current_prefix = self._prefix(current_positions, start, length)
        current_fresh = any(start <= target < end for _, target in fresh)
        next_fresh = any(next_start <= target < next_start + next_prefix for _, target in fresh)
        current_near_prefix = bool(current_positions and min(current_positions) <= start + 1)
        current_near_tail = bool(current_positions and max(current_positions) >= end - 2)
        # A near-end proof is rooted in one connected current-row path, not a
        # bag of old words. Coverage is measured over the observed span: the
        # first row's five actual matches across six observed positions are
        # 5/6, never a fabricated six/seven/eight character support count.
        current_ops = [op for op in operations if start <= op[2] < end]
        span_start = min((op[2] for op in current_ops), default=end)
        span_end = max((op[3] for op in current_ops), default=start)
        connected = bool(current_ops) and all(
            left[1] == right[0] and left[3] == right[2]
            for left, right in zip(current_ops, current_ops[1:]))
        connected_positions = {t for q, t in support if start <= t < end}
        physical_witnesses = [source["identity"] for source in self._query_events
                              if any(source["start"] <= q < source["end"]
                                     for q, t in support if start <= t < end)]
        observed_length = max(1, span_end - span_start)
        observed_quality = len(connected_positions) / observed_length
        near_end = (connected and start <= span_start <= start + 1
                    and span_end == cursor and start < cursor <= end
                    and (cursor - start) / length >= 0.80
                    and len(connected_positions) >= (4 if length <= 6 else 5)
                    and observed_quality >= 0.75 and current_fresh
                    and len(set(physical_witnesses)) >= 2
                    and getattr(matched, "controller_confidence", matched.confidence) >= 0.75)
        high_coverage = (5 <= length <= 7 and len(current_positions) >= math.ceil(0.80 * length)
                         and len(current_witnesses) >= 2 and current_fresh
                         and current_near_prefix and current_near_tail)
        adjacent_prefix = (5 <= length <= 7 and bool(current_witnesses)
                           and current_prefix >= max(4, math.ceil(0.60 * length))
                           and next_prefix >= 4 and next_fresh
                           and matched.candidate_line_index == next_row)
        if high_coverage:
            prefix_for_ambiguity = current_prefix if current_prefix < length else 0
            if self._ambiguous_prefix(matcher, row, prefix_for_ambiguity, row):
                frame.update(reason="ambiguous_row_prefix", ambiguous=True)
                return self._finish(frame)
            frame.update(eligible=True, completion_path="high_coverage_two_events",
                         reason="verified_short_row_high_coverage")
            return self._finish(frame)
        if adjacent_prefix:
            witnesses = list(dict.fromkeys(list(current_witnesses) + list(next_state.get("witnesses", {}))))
            frame.update(witness_count=len(witnesses), witness_ids=witnesses)
            if len(witnesses) < 2:
                frame["reason"] = "needs_two_independent_events"
                return self._finish(frame)
            if self._ambiguous_prefix(matcher, next_row, next_prefix, row):
                frame.update(reason="ambiguous_next_row_prefix", ambiguous=True)
                return self._finish(frame)
            frame.update(eligible=True, completion_path="next_row_prefix", next_prefix_confirmed=True,
                         reason="verified_current_prefix_and_fresh_next_prefix")
            return self._finish(frame)
        if near_end:
            prefix_for_ambiguity = current_prefix if current_prefix < length else 0
            if self._ambiguous_prefix(matcher, row, prefix_for_ambiguity, row):
                frame.update(reason="ambiguous_row_prefix", ambiguous=True)
                return self._finish(frame)
            frame.update(eligible=True, completion_path="near_end_connected_span",
                         reason="verified_near_end_connected_span",
                         support_chars=len(connected_positions),
                         support_positions=sorted(connected_positions),
                         coverage=len(connected_positions) / length,
                         witness_count=len(set(physical_witnesses)),
                         witness_ids=list(dict.fromkeys(physical_witnesses)),
                         observed_span=[span_start, span_end],
                         observed_span_quality=observed_quality,
                         row_progress=(cursor - start) / length,
                         physical_event_provenance=True)
            return self._finish(frame)
        frame["reason"] = "needs_new_current_coverage_or_adjacent_prefix"
        return self._finish(frame)

    def diagnostics(self):
        return dict(self._last_proof)
