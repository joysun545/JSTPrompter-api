"""V0.4.2.3 short-row evidence and reading-head recovery without rewinding recognition high-water.

P2.6 is unchanged.  A fresh, independently aligned reread can establish a new
reading baseline at the visible row; its subsequent real positions, never a
fabricated high-water increment, are passed through the original controller.
"""
from __future__ import annotations

import json

from speech.alignment_v0423 import WebTextAlignmentV0423, normalize_alignment
from speech.row_evidence_v0423 import RowEvidenceTracker
from speech.reading_progress_v0423 import ReadingProgressTracker


class _VisibleRowObserver(WebTextAlignmentV0423):
    def __init__(self, lines, first_row, last_row):
        self.first_row, self.last_row = first_row, last_row
        super().__init__(lines)
        self.seek(first_row)

    def _candidate_rows(self):
        return [row for row in super()._candidate_rows()
                if self.first_row <= row <= self.last_row]

    def _recovery_candidates(self, before):
        return [item for item in super()._recovery_candidates(before)
                if self.first_row <= item["row"] <= self.last_row]


class FollowRecoveryBridge:
    """One update call produces exactly one original P2.6 CueResult."""

    def __init__(self, lines, matcher, controller, progress_epoch_prefix="reading"):
        self.lines = list(lines)
        self.matcher, self.controller = matcher, controller
        self.reading_cursor = matcher.cursor
        self.rebase_count = 0
        self.mode, self.reason = "forward", "initial"
        self.last_input_advanced = False
        self.last_input_confidence = 0.0
        self.last_input_evidence_chars = 0
        self.last_input_evidence_source = "none"
        self._seen_events = set()
        self._event_counter = 0
        self._last_snapshot = normalize_alignment(getattr(matcher, "raw_transcript", ""))
        self._observer = None
        self._observer_display = None
        self._following_local = False
        self._epoch_rebased = False
        self._candidate = None
        self._last_rebase = None
        self._last_confirmed_candidate = None
        self._last_highwater_sync = None
        self._event_requires_context_reset = False
        self.row_evidence_tracker = RowEvidenceTracker(self.lines)
        self.last_row_evidence = {}
        self.progress_epoch_prefix = str(progress_epoch_prefix)
        self.reading_progress_tracker = ReadingProgressTracker(self.lines)
        row = matcher._line_for(matcher.cursor)
        self.last_reading_progress = {
            "epoch": self.progress_epoch_prefix + ":0", "cursor": matcher.cursor,
            "line_index": row, "raw_char_count": 0,
            "raw_line_length": len(self.lines[row]) if self.lines else 0,
            "advanced": False, "fresh": False, "reset": True, "source": "hold"}

    def _identity(self, event):
        identity = event.get("event_id")
        if identity is None and "seq" in event:
            identity = (event.get("session_id"), event["seq"], event.get("kind"))
        if identity is None:
            # Production supplies a complete transport identity.  The fallback
            # supports callers with one newly created event per update without
            # falsely treating identical spoken deltas as transport retries.
            self._event_counter += 1
            identity = ("local_event", self._event_counter)
        return json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str)

    def _new_event(self, event, matched=None):
        self._event_requires_context_reset = False
        if not isinstance(event, dict):
            return False, "", "delta", None
        identity = self._identity(event)
        if identity in self._seen_events:
            return False, "", "delta", identity
        self._seen_events.add(identity)
        text = str(event.get("asr_delta", event.get("text", "")) or "")
        mode = event.get("text_mode", "delta")
        if mode not in ("delta", "snapshot", "overlap", "tail_revision"):
            return False, text, mode, identity
        normalized = normalize_alignment(text)
        if not normalized:
            return False, text, mode, identity
        if mode == "snapshot":
            previous = self._last_snapshot
            if previous and previous.startswith(normalized):
                return False, text, mode, identity
            self._last_snapshot = normalized
            if previous and not normalized.startswith(previous):
                self._event_requires_context_reset = True
                return False, text, mode, identity
            # The observer may have been recreated after an endpoint.  Feed
            # only the genuinely new canonical suffix, never its old prefix.
            new_suffix = normalized[len(previous):]
            if matched is not None:
                fresh_count = max(0, int(getattr(self.matcher, "last_event_fresh_chars", 0)))
                if not fresh_count:
                    return False, text, mode, identity
                new_suffix = normalized[-min(len(new_suffix), fresh_count):]
            return bool(new_suffix), new_suffix, "delta", identity
        if mode == "tail_revision":
            self._last_snapshot = normalized
            self._event_requires_context_reset = True
            return False, text, mode, identity
        # The authoritative global protocol already consumed delta/overlap.
        # Retain its actual canonical snapshot so a later switch to snapshots
        # cannot present the old delta prefix as newly captured speech.
        known = normalize_alignment(getattr(self.matcher, "raw_transcript", ""))
        if known:
            self._last_snapshot = known
        return True, text, mode, identity

    def _reset_observer(self):
        self._observer = None
        self._observer_display = None
        self._epoch_rebased = False
        self._candidate = None

    def _observe(self, text, mode, identity):
        display = self.controller.display_line
        high_row = self.matcher._line_for(self.matcher.cursor)
        if self._observer is None or (not self._following_local and self._observer_display != display):
            self._observer = _VisibleRowObserver(self.lines, display, min(high_row, display + 2))
            self._observer_display = display
            self._epoch_rebased = False
        # A confirmed reading pass may finish the prior row after P2.6 has
        # prepared/shown the next row.  It still cannot search arbitrary rows.
        if self._following_local and self._epoch_rebased:
            current = self._observer._line_for(self._observer.cursor)
            self._observer.first_row = current
            self._observer.last_row = current + 2
        else:
            self._observer.last_row = max(self._observer.first_row,
                                          min(high_row, self._observer.first_row + 2))
        local = self._observer.add_event(text, mode=mode, event_id=identity)
        self._candidate = {
            "row": local.candidate_line_index,
            "start": local.candidate_start,
            "end": local.candidate_end,
            "cursor": local.cursor,
            "advanced": bool(local.advanced),
            "support": getattr(local, "controller_evidence_chars", 0),
            "confidence": getattr(local, "controller_confidence", 0.0),
            "reason": getattr(local, "recovery_reason", local.reason),
            "source": getattr(local, "controller_evidence_source", "none"),
        }
        return local

    def _connected_global_match(self, matched, new_event):
        return bool(
            self._following_local and self._epoch_rebased and new_event
            and not self.controller.resume_pending and matched is not None
            and matched.advanced and matched.candidate_end == matched.cursor
            and matched.cursor >= self.reading_cursor
            and matched.candidate_start <= self.reading_cursor + 2
            and getattr(matched, "controller_evidence_chars", 0) >= self.controller.min_match_evidence
            and getattr(matched, "controller_confidence", 0.0) >= self.controller.min_match_confidence
        )

    def _qualifies(self, local):
        if (not local.advanced or local.candidate_end != local.cursor
                or getattr(local, "controller_evidence_chars", 0) < 4
                or getattr(local, "controller_confidence", 0.0) < 0.68):
            return False
        if self._epoch_rebased:
            return local.cursor > self.reading_cursor
        row = local.candidate_line_index
        display = self.controller.display_line
        high_row = self.matcher._line_for(self.matcher.cursor)
        if not display <= row <= min(display + 2, high_row):
            return False
        if local.cursor > self.matcher.cursor:
            return False
        # Reacquisition begins from a full/near-full row prefix, not a common
        # isolated tail phrase found somewhere behind the high-water cursor.
        if local.candidate_start > self.matcher.starts[row] + 2:
            return False
        return bool(self.controller.speech_active)

    def _rebase(self, now):
        c = self.controller
        display = c.display_line
        baseline = self.matcher.starts[display]
        self._last_rebase = {"display_row": display, "from_reading_cursor": self.reading_cursor,
                             "baseline": baseline, "highwater": self.matcher.cursor,
                             "capture_time_sec": float(now)}
        # Configuration, counters and the visible row survive.  Old speed,
        # prediction and trust cannot authorize a page turn after this reset.
        c.last_cursor = baseline
        c.last_advance_time = None
        c.last_update_time = None
        c.samples.clear()
        c.velocity = 3.5
        c.last_trusted_cursor = None
        c.last_trusted_time = None
        c.last_trusted_confidence = 0.0
        c.last_trusted_evidence = 0
        c.boundary_support_count = 0
        c.resume_pending = True
        c.resume_confirmation_count = 0
        c.resume_reacquire_updates = 0
        c.resume_reacquire_match = False
        c.recovery_status = "awaiting_fresh_matches"
        c.prepare_latched = False
        c.state = "FOLLOW_CURRENT"
        if hasattr(c, "reset_reading_policy"):
            c.reset_reading_policy("reading_baseline_reacquired")
        self.row_evidence_tracker.reset("reading_baseline_reacquired")
        self.rebase_count += 1
        self._epoch_rebased = True
        self._following_local = True
        self.mode, self.reason = "reacquired", "fresh_visible_row_rebase"

    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        self.last_input_advanced = False
        self.last_input_confidence = 0.0
        self.last_input_evidence_chars = 0
        self.last_input_evidence_source = "none"
        new_event, text, text_mode, identity = self._new_event(inference_event, matched)
        evidence_matcher, evidence_match = self.matcher, matched
        if self._event_requires_context_reset:
            self._reset_observer()
            self.row_evidence_tracker.reset("transcript_revision")
        global_advanced = bool(new_event and matched is not None and matched.advanced)
        global_confidence = getattr(matched, "controller_confidence", 0.0) if matched is not None else 0.0
        global_evidence = getattr(matched, "controller_evidence_chars", 0) if matched is not None else 0

        if endpoint:
            self._reset_observer()
            self.mode = "waiting_after_endpoint" if self._following_local else "forward"
            self.reason = "endpoint_zero_fresh_evidence"
        elif new_event:
            global_valid = global_advanced and global_evidence > 0 and global_confidence > 0
            high_row = self.matcher._line_for(self.matcher.cursor)
            needs_reread = self.controller.display_line < high_row
            if self._connected_global_match(matched, new_event):
                # A genuinely new global span now overlaps this reading pass.
                # Hand back from that evidence, not from a saved high-water.
                self.reading_cursor = matched.cursor
                self.last_input_advanced = True
                self.last_input_confidence = global_confidence
                self.last_input_evidence_chars = global_evidence
                self.last_input_evidence_source = "connected_global:" + getattr(matched, "controller_evidence_source", "committed_support")
                self._following_local = False
                self._reset_observer()
                self.mode, self.reason = "forward", "fresh_connected_global_handoff"
            elif self._following_local or (needs_reread and not global_valid):
                audio_onset = rms is not None and float(rms) >= self.controller.speech_on_rms
                local = (self._observe(text, text_mode, identity)
                         if (self.controller.speech_active or audio_onset) and text_mode == "delta" else None)
                if local is not None and self._qualifies(local):
                    rebased_now = not self._epoch_rebased
                    if not self._epoch_rebased:
                        self._rebase(now)
                    self.reading_cursor = local.cursor
                    self._last_confirmed_candidate = dict(self._candidate)
                    self.last_input_advanced = True
                    self.last_input_confidence = local.controller_confidence
                    self.last_input_evidence_chars = local.controller_evidence_chars
                    self.last_input_evidence_source = "reread:" + getattr(local, "controller_evidence_source", "committed_support")
                    evidence_matcher, evidence_match = self._observer, local
                    self.reason = "fresh_visible_row_rebase" if rebased_now else "fresh_reading_position"
                else:
                    self.mode = "reacquired" if self._following_local else "observing_reread"
                    self.reason = ("awaiting_fresh_unambiguous_row_prefix" if local is not None
                                   else "non_delta_recovery_requires_new_suffix" if text_mode != "delta"
                                   else "awaiting_active_audio_for_reread")
            elif not self._following_local:
                self._reset_observer()
                self.mode, self.reason = "forward", "normal_matcher_evidence"
                self.reading_cursor = self.matcher.cursor
                self.last_input_advanced = global_advanced
                self.last_input_confidence = global_confidence if global_advanced else 0.0
                self.last_input_evidence_chars = global_evidence if global_advanced else 0
                self.last_input_evidence_source = (getattr(matched, "controller_evidence_source", "normal_matcher")
                                                   if global_advanced and global_evidence else "none")
        else:
            self.reason = "no_new_inference_evidence"

        if not self._following_local:
            self.reading_cursor = self.matcher.cursor
        evidence_matcher = (self._observer if self._following_local and self._observer is not None
                            else self.matcher)
        audio_onset = rms is not None and float(rms) >= self.controller.speech_on_rms
        self.last_row_evidence = self.row_evidence_tracker.observe(
            evidence_matcher, evidence_match if self.last_input_advanced else None,
            self.controller.display_line, inference_event,
            event_id=identity, reading_cursor=self.reading_cursor,
            active_audio=bool(self.controller.speech_active or audio_onset),
            endpoint=endpoint, revision=self._event_requires_context_reset,
            basis_id=id(evidence_matcher))
        extra = ({"row_evidence": self.last_row_evidence}
                 if getattr(self.controller, "accepts_row_evidence", False) else {})
        self.last_reading_progress = self.reading_progress_tracker.update(
            evidence_matcher, evidence_match, self.reading_cursor, inference_event,
            accepted_advanced=self.last_input_advanced,
            confidence=self.last_input_confidence,
            evidence_chars=self.last_input_evidence_chars,
            epoch=self.progress_epoch_prefix + ":" + str(self.rebase_count),
            endpoint=endpoint)
        # This is the only P2.6 update in this method.  On the first rebase
        # result, resume_pending is already set; its first match cannot turn.
        cue = self.controller.update(
            self.reading_cursor, now=now, audio_rms=rms,
            matcher_advanced=self.last_input_advanced,
            matcher_confidence=self.last_input_confidence,
            matcher_evidence_chars=self.last_input_evidence_chars, **extra)
        if (self._following_local and self._epoch_rebased
                and self.reading_cursor >= self.matcher.cursor
                and self.last_input_advanced
                and self.last_input_evidence_chars >= self.controller.min_match_evidence
                and self.last_input_confidence >= self.controller.min_match_confidence
                and not cue.resume_guard):
            if self.reading_cursor > self.matcher.cursor:
                # The local track has just verified this actual position with
                # >=8 real supporting characters.  Recognition high-water can
                # honestly advance to that observed span, never by a fake +1.
                self._last_highwater_sync = {"from": self.matcher.cursor, "to": self.reading_cursor,
                                             "candidate": dict(self._last_confirmed_candidate),
                                             "capture_time_sec": float(now)}
                self.matcher.cursor = self.reading_cursor
            self._following_local = False
            self._reset_observer()
            self.mode, self.reason = "forward", "reading_position_rejoined_highwater"
        return cue

    def diagnostics(self):
        return {"mode": self.mode, "reason": self.reason,
                "evidence_source": self.last_input_evidence_source,
                "highwater": self.matcher.cursor, "reading_cursor": self.reading_cursor,
                "rebase_count": self.rebase_count, "following_local": self._following_local,
                "actual_candidate": self._candidate, "last_rebase": self._last_rebase,
                "last_confirmed_candidate": self._last_confirmed_candidate,
                "last_highwater_sync": self._last_highwater_sync,
                "short_row_evidence": self.last_row_evidence,
                "reading_progress": self.last_reading_progress,
                "cue_policy": (self.controller.diagnostics()
                               if hasattr(self.controller, "diagnostics") else {}),
                "last_input_advanced": self.last_input_advanced,
                "last_input_confidence": self.last_input_confidence,
                "last_input_evidence_chars": self.last_input_evidence_chars}
