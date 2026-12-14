"""V0.4.2.3 row-scoped short evidence and bounded catch-up cadence.

The historical P2.6 source is retained byte-for-byte. Its update body is copied
below with only explicit short-row trust and pre-switch cadence hooks. Ordinary
trust thresholds, speech hysteresis, resume confirmations and transition limits
retain their original behavior. No timer can replay an old page decision.
"""
from __future__ import annotations

import math
import time

from speech_lab.alignment.cue_controller_v0394_p26 import (
    CueResult, FOLLOW_CURRENT, PREPARE_NEXT, SHOW_NEXT,
    ThreeStatePredictiveCueControllerV0394P26,
)


class ShortEvidenceCueControllerV0423(ThreeStatePredictiveCueControllerV0394P26):
    accepts_row_evidence = True

    def __init__(self, lines, *args, catchup_interval_sec=0.90, **kwargs):
        super().__init__(lines, *args, **kwargs)
        self.catchup_interval_sec = max(0.60, min(1.50, float(catchup_interval_sec)))
        self._cadence_until = None
        self._cadence_episode = False
        self._last_switch_time = None
        self._cadence_hold_count = 0
        self._last_cadence_cause = "none"
        self._last_short_reason = "no_row_evidence"
        self._last_short_trust_used = False
        self._last_row_evidence = None
        self._last_policy_reset_reason = "initial"
        self._last_cadence_bypass_reason = "none"
        self._completion_bypass_count = 0

    def reset_reading_policy(self, reason="reading_baseline_reacquired"):
        """Discard policy from the prior reading epoch, retaining P2.6 state.

        The bridge resets the original reading baseline separately. A catch-up
        episode from before that rebase or speech pause must not delay the new
        pass's independent fresh evidence.
        """
        self._cadence_until = None
        self._cadence_episode = False
        self._last_switch_time = None
        self._last_cadence_cause = "none"
        self._last_short_reason = "no_row_evidence"
        self._last_short_trust_used = False
        self._last_row_evidence = None
        self._last_policy_reset_reason = str(reason)
        self._last_cadence_bypass_reason = "none"

    @staticmethod
    def _positions(values):
        if not isinstance(values, (list, tuple, set)):
            return None
        if any(type(value) is not int for value in values):
            return None
        return set(values)

    def _qualified_short_row(self, proof, line, pos, fresh, speech_active, conf, evidence):
        self._last_short_reason = "no_row_evidence"
        self._last_row_evidence = proof if isinstance(proof, dict) else None
        if not isinstance(proof, dict):
            return False
        self._last_short_reason = str(proof.get("reason", "unqualified_row_evidence"))
        length = len(self.norm_lines[line])
        path = proof.get("completion_path")
        allowed_length = (5 <= length <= 12 if path == "near_end_connected_span"
                          else 5 <= length <= 7)
        if (proof.get("eligible") is not True or not fresh or not speech_active
                or evidence < 4 or conf < 0.68 or not allowed_length
                or proof.get("row_index") != line or proof.get("row_length") != length
                or proof.get("numeric_conflicts") != [] or proof.get("ambiguous") is not False
                or type(proof.get("witness_count")) is not int or proof["witness_count"] < 2):
            return False
        support = self._positions(proof.get("support_positions"))
        novel = self._positions(proof.get("fresh_target_positions"))
        if (not support or not novel or proof.get("support_chars") != len(support)
                or any(not self.starts[line] <= value < self.ends[line] for value in support)
                or min(support) > self.starts[line] + 1
                or max(novel) >= pos or max(novel) < pos - 2):
            return False
        if path == "near_end_connected_span":
            span = proof.get("observed_span")
            witnesses = proof.get("witness_ids")
            if (not isinstance(span, (list, tuple)) or len(span) != 2
                    or any(type(value) is not int for value in span)
                    or not isinstance(witnesses, list)
                    or any(not isinstance(value, str) for value in witnesses)
                    or len(set(witnesses)) < 2
                    or proof.get("physical_event_provenance") is not True
                    or proof.get("reading_cursor") != pos):
                return False
            observed_start, observed_end = span
            qualified = (self.starts[line] <= observed_start <= self.starts[line] + 1
                         and observed_end == pos and pos <= self.ends[line]
                         and pos > observed_start
                         and (pos - self.starts[line]) / length >= 0.80
                         and all(observed_start <= value < observed_end for value in support)
                         and len(support) >= (4 if length <= 6 else 5)
                         and len(support) / (observed_end - observed_start) >= 0.75
                         and conf >= 0.75 and novel <= support)
        elif path == "high_coverage_two_events":
            qualified = (len(support) >= math.ceil(0.80 * length)
                         and max(support) >= self.ends[line] - 2
                         and novel <= support)
        elif path == "next_row_prefix":
            following = self._positions(proof.get("next_support_positions"))
            if (line + 1 >= len(self.norm_lines) or not following
                    or proof.get("next_row_index") != line + 1
                    or proof.get("next_prefix_confirmed") is not True
                    or proof.get("next_support_chars") != len(following)
                    or any(not self.starts[line+1] <= value < self.ends[line+1] for value in following)):
                return False
            first = min(following)
            prefix = set(range(first, first + 4))
            current_prefix_size = max(4, math.ceil(0.60 * length))
            current_prefix = set(range(min(support), min(support) + current_prefix_size))
            qualified = (len(support) >= max(4, math.ceil(0.60 * length))
                         and current_prefix <= support
                         and first <= self.starts[line+1] + 1 and prefix <= following
                         and novel <= following)
        else:
            return False
        if qualified:
            self._last_short_reason = path
        return bool(qualified)

    def _fresh_own_row_completion(self, proof, line, pos, fresh, speech_active,
                                  trusted, resume_guard, confidence, evidence):
        if (not isinstance(proof, dict) or line is None or not fresh
                or not speech_active or not trusted or resume_guard
                or confidence < 0.68 or evidence < 4
                or pos != self.ends[line]
                or proof.get("row_index") != line
                or proof.get("row_length") != len(self.norm_lines[line])
                or proof.get("reading_cursor") != pos
                or proof.get("numeric_conflicts") != [] or proof.get("ambiguous") is not False
                or type(proof.get("witness_count")) is not int or proof["witness_count"] < 2):
            return False
        support = self._positions(proof.get("support_positions"))
        novel = self._positions(proof.get("fresh_target_positions"))
        whole_row = set(range(self.starts[line], self.ends[line]))
        return bool(len(whole_row) >= 4 and support == whole_row
                    and proof.get("support_chars") == len(whole_row)
                    and novel and novel <= whole_row and pos - 1 in novel)

    def _cadence_should_hold(self, now, switch_ready, *, row_evidence=None,
                             line=None, pos=None, fresh=False, speech_active=False,
                             trusted=False, resume_guard=True, confidence=0.0, evidence=0):
        if switch_ready and self._cadence_until is not None and now < self._cadence_until:
            if self._fresh_own_row_completion(row_evidence, line, pos, fresh, speech_active,
                                            trusted, resume_guard, confidence, evidence):
                self._last_cadence_bypass_reason = "new_complete_row"
                self._completion_bypass_count += 1
                return False
            self._cadence_hold_count += 1
            return True
        return False

    def _record_page_turn(self, now, prior_line, recognized_line, short_trust_used):
        late = recognized_line - prior_line >= 2
        if short_trust_used or late or self._cadence_episode:
            self._cadence_until = now + self.catchup_interval_sec
            self._cadence_episode = recognized_line > self.display_line
            self._last_cadence_cause = "verified_short_row" if short_trust_used else "lagged_follow"
        else:
            self._cadence_until = None
            self._cadence_episode = False
            self._last_cadence_cause = "ordinary_follow"
        self._last_switch_time = now

    def diagnostics(self):
        return {"short_row_trust_used": self._last_short_trust_used,
                "short_row_reason": self._last_short_reason,
                "row_evidence": self._last_row_evidence,
                "ordinary_min_match_evidence": self.min_match_evidence,
                "ordinary_short_line_chars": self.short_line_chars,
                "catchup_interval_sec": self.catchup_interval_sec,
                "cadence_until": self._cadence_until,
                "cadence_episode": self._cadence_episode,
                "cadence_hold_count": self._cadence_hold_count,
                "last_policy_reset_reason": self._last_policy_reset_reason,
                "cadence_bypass_reason": self._last_cadence_bypass_reason,
                "completion_bypass_count": self._completion_bypass_count,
                "last_cadence_cause": self._last_cadence_cause,
                "last_switch_time": self._last_switch_time}

    def update(self,cursor,now=None,audio_rms=None,matcher_advanced=False,
               matcher_confidence=0.0,matcher_evidence_chars=0,row_evidence=None):
        now=time.monotonic() if now is None else float(now)
        self._last_cadence_bypass_reason = "none"
        if not self.lines:
            return CueResult(0,None,False,"empty",0,0,0,0,0,FOLLOW_CURRENT,
                0,None,0,False,0,False,False,0.0,0,0.0,None,0.0,False,
                0,0.0,False,0,0,False,0,"normal")

        raw=max(0,min(int(cursor),self.total_chars))
        pos=max(self.last_cursor,raw)
        fresh=bool(matcher_advanced and pos>self.last_cursor)
        conf=float(matcher_confidence or 0.0) if fresh else 0.0
        evidence=int(matcher_evidence_chars or 0) if fresh else 0
        recognized_line=self._line_for(pos)

        speech_active,pause_duration,pause_transition=self._update_speech_state(
            audio_rms,now,fresh
        )
        if pause_transition in ("SPEECH->PAUSE","PAUSE->SPEECH"):
            self.reset_reading_policy("speech_pause" if pause_transition == "SPEECH->PAUSE"
                                      else "speech_resumed")
            # Evidence collected before a pause must not combine with evidence
            # after resuming to satisfy the consecutive boundary-rescue gate.
            self.boundary_support_count=0
        velocity,velocity_sample=self._update_velocity(pos,now,fresh and speech_active)

        line=self.display_line
        start=self.starts[line]
        end=self.ends[line]
        length=max(1,end-start)
        current_progress=max(0.0,min(1.0,(pos-start)/length))
        next_exists=line<len(self.lines)-1
        target_is_short=(next_exists and
                         len(self.norm_lines[line+1])<=self.short_line_chars)
        current_is_short=(len(self.norm_lines[line])<=self.short_line_chars)
        short_context=(current_is_short or target_is_short)
        ordinary_trusted=(fresh and speech_active and (
            (short_context and evidence>=1 and conf>=self.short_match_confidence) or
            (not short_context and evidence>=self.min_match_evidence and
             conf>=self.min_match_confidence)
        ))

        short_qualified = self._qualified_short_row(row_evidence, line, pos, fresh,
                                                    speech_active, conf, evidence)
        short_trust_used = bool(short_qualified and not ordinary_trusted)
        fresh_trusted = bool(ordinary_trusted or short_qualified)
        self._last_short_trust_used = short_trust_used

        # P2.3: separate re-acquisition from switch authorization.
        # Two independently advancing post-resume matches can release the lock
        # at a modest evidence floor. This does NOT make either match trusted;
        # all page-turn paths below still require fresh_trusted / trusted.
        self.resume_reacquire_match = bool(
            self.resume_pending and fresh and speech_active
            and evidence >= self.resume_reacquire_min_evidence
            and conf >= self.resume_reacquire_min_confidence
        )
        if self.resume_pending:
            if self.resume_reacquire_match:
                self.resume_reacquire_updates += 1
                self.resume_confirmation_count = self.resume_reacquire_updates
                if self.resume_reacquire_updates >= self.resume_confirmations_required:
                    self.resume_pending=False
                    self.recovery_status="recovered"
                else:
                    self.recovery_status="confirming_reacquisition"
            elif fresh:
                # A newly advanced but unusable match breaks the sequence.
                self.resume_reacquire_updates=0
                self.resume_confirmation_count=0
                self.recovery_status="awaiting_fresh_matches"
            else:
                self.recovery_status=("confirming_reacquisition"
                    if self.resume_reacquire_updates else "awaiting_fresh_matches")
        elif fresh_trusted:
            self.recovery_status="normal"

        if fresh_trusted:
            self.last_trusted_cursor=pos
            self.last_trusted_time=now
            self.last_trusted_confidence=conf
            self.last_trusted_evidence=evidence

        # P2.2: boundary rescue may only accumulate independently advancing,
        # trusted matcher evidence. Weak fragments cannot combine into a line switch.
        rescue_confidence_floor=max(
            self.boundary_rescue_confidence, self.min_match_confidence
        )
        rescue_evidence_floor=max(
            self.boundary_rescue_evidence, self.min_match_evidence
        )
        rescue_evidence_ok=(
            fresh and speech_active and fresh_trusted
            and conf>=rescue_confidence_floor
            and evidence>=rescue_evidence_floor
        )
        if rescue_evidence_ok:
            self.boundary_support_count=min(
                self.boundary_support_count+1,
                self.boundary_rescue_confirmations
            )
        elif fresh:
            self.boundary_support_count=0

        prediction_age=(max(0.0,now-self.last_trusted_time)
                        if self.last_trusted_time is not None else float("inf"))
        prediction_audio_ok=(
            audio_rms is not None and float(audio_rms)>self.prediction_min_rms
        )
        prediction_base_eligible=(
            not fresh and speech_active and not self.resume_pending
            and self.last_trusted_cursor is not None
            and prediction_age<=self.prediction_max_age_sec
        )
        prediction_block_reason="none"
        if prediction_base_eligible and not prediction_audio_ok:
            prediction_block_reason="low_or_missing_audio_rms"
            self.prediction_suppressed_low_rms_updates+=1
        prediction_active=bool(prediction_base_eligible and prediction_audio_ok)
        # Estimate speed instability from the recent accepted velocity samples.
        # With fewer than 3 samples, use a neutral volatility score.
        velocity_volatility=0.0
        if len(self.samples)>=3:
            sample_values=list(self.samples)
            sample_mean=sum(sample_values)/len(sample_values)
            if sample_mean>0:
                variance=sum((v-sample_mean)**2 for v in sample_values)/len(sample_values)
                velocity_volatility=max(0.0,min(1.0,(variance**0.5)/sample_mean))
        prepare_eta_threshold=min(
            self.prepare_eta_cap_sec,
            self.prepare_eta_sec + self.prepare_eta_early_margin_sec
            + self.prepare_eta_volatility_margin_sec*velocity_volatility
        )
        predicted_cursor=pos
        if prediction_active:
            predicted_cursor=max(pos,int(self.last_trusted_cursor+
                                           velocity*prediction_age))
            if next_exists:
                predicted_cursor=min(predicted_cursor,
                                     max(pos,self.starts[line+1]-1))
        decision_pos=predicted_cursor
        progress=max(0.0,min(1.0,(decision_pos-start)/length))

        switched=False
        reason="hold"
        transitions=[]
        transition_count=0
        preparing=None
        lead=0
        distance=0
        eta=0.0
        threshold=0
        next_evidence=max(0,pos-self.starts[line+1]) if next_exists else 0
        # P2.5: prediction is preparation-only. It may move the ETA/lead
        # estimate and prepare the next cue, but never authorizes a page turn.
        trusted=fresh_trusted
        effective_conf=conf if fresh_trusted else (
            self.last_trusted_confidence if prediction_active else 0.0
        )
        effective_evidence=evidence if fresh_trusted else (
            self.last_trusted_evidence if prediction_active else 0
        )
        candidate=False
        resume_guard=self.resume_pending

        # Critical state-machine fix: SHOW_NEXT is released on its own update.
        # No second transition or switch decision is allowed in that same update.
        release_only=(self.state==SHOW_NEXT)
        if release_only:
            self.state=FOLLOW_CURRENT
            transitions.append("SHOW_NEXT->FOLLOW_CURRENT")
            transition_count=1
            self.transition_lock_events+=1
            reason="post_switch_release"
            if self.prepare_latched and next_exists:
                # The current visible line has already changed; next line is
                # not prepared until a subsequent update evaluates its ETA.
                self.prepare_latched=False
        elif next_exists:
            next_start=self.starts[line+1]
            distance=max(0,next_start-decision_pos)
            eta=distance/max(velocity,self.min_velocity_cps)
            raw_lead=max(self.min_lead_chars,int(round(velocity*self.switch_lead_sec)))
            lead=min(raw_lead,max(1,int(length*self.max_lead_ratio)))
            threshold=lead

            current_is_short=length<=self.short_line_chars
            boundary_confirmed=(fresh_trusted and recognized_line>=line+1)
            short_ready=(trusted and current_is_short and
                         progress>=self.short_line_switch_progress and
                         eta<=self.short_line_eta_sec)
            lead_ready=(trusted and not current_is_short and
                        progress>=self.normal_switch_min_progress and
                        distance<=lead)
            progress_guard=(trusted and not current_is_short and
                            progress>=self.normal_switch_max_progress)
            boundary_rescue=(
                fresh_trusted and speech_active and not self.resume_pending
                and conf>=rescue_confidence_floor
                and evidence>=rescue_evidence_floor
                and progress>=self.boundary_rescue_progress
                and self.boundary_support_count>=self.boundary_rescue_confirmations
            )
            candidate=bool(
                fresh and speech_active and (
                    (evidence>0 and recognized_line>=line+1) or
                    (progress>=self.normal_switch_min_progress and eta<=self.switch_lead_sec) or
                    progress>=self.boundary_rescue_progress
                )
            )

            if not speech_active:
                reason="pause_hold_prepare" if self.prepare_latched else "pause_hold"
                # Display position is frozen; PREPARE_NEXT latch is retained.
                if self.prepare_latched:
                    self.state=PREPARE_NEXT
                    preparing=line+1
            elif self.resume_pending:
                self.resume_guard_blocks+=int(candidate)
                reason="resume_wait_fresh_match"
                if self.prepare_latched:
                    self.state=PREPARE_NEXT
                    preparing=line+1
            elif self._cadence_should_hold(
                    now, boundary_confirmed or short_ready or lead_ready or progress_guard or boundary_rescue,
                    row_evidence=row_evidence, line=line, pos=pos, fresh=fresh,
                    speech_active=speech_active, trusted=trusted, resume_guard=self.resume_pending,
                    confidence=conf, evidence=evidence):
                reason="catchup_interval_hold"
                if self.prepare_latched:
                    self.state=PREPARE_NEXT
                    preparing=line+1
            elif boundary_confirmed or short_ready or lead_ready or progress_guard or boundary_rescue:
                self.display_line+=1
                self._record_page_turn(now, line, recognized_line, short_trust_used)
                switched=True
                if boundary_confirmed:
                    reason="trusted_next_line_match"
                elif short_ready:
                    reason="trusted_short_line_match"
                elif lead_ready:
                    reason=("predicted_velocity_lead" if prediction_active
                            else "trusted_dynamic_lead")
                elif progress_guard:
                    reason="trusted_progress_guard"
                else:
                    reason="confirmed_boundary_rescue"
                    self.boundary_rescue_switches+=1
                if self._last_cadence_bypass_reason == "new_complete_row":
                    reason="new_complete_row"
                elif short_trust_used:
                    reason="verified_short_row_handoff"
                transitions.append(f"{self.state}->SHOW_NEXT")
                transition_count=1
                self.state=SHOW_NEXT
                self.prepare_latched=False
                self.accepted_switch_candidates+=1
                self.boundary_support_count=0
            else:
                if candidate and not trusted:
                    self.rejected_switch_candidates+=1
                    reason="reject_low_confidence_or_evidence"
                # PREPARE_NEXT latch cannot oscillate due to small ETA changes.
                if not self.prepare_latched and eta<=prepare_eta_threshold and progress>=0.20:
                    self.prepare_latched=True
                    transitions.append(f"{self.state}->PREPARE_NEXT")
                    transition_count=1
                    self.state=PREPARE_NEXT
                if self.prepare_latched:
                    self.state=PREPARE_NEXT
                    preparing=line+1
                    if reason=="hold":
                        reason="prepare_next"
                else:
                    self.state=FOLLOW_CURRENT
                    if reason=="hold":
                        reason="follow_current"
        else:
            reason="final_line_follow" if speech_active else "final_line_hold"
            self.state=FOLLOW_CURRENT
            self.prepare_latched=False
            self.boundary_support_count=0

        self.max_transitions_this_update=max(self.max_transitions_this_update,transition_count)
        if transition_count>1:
            raise RuntimeError("State machine invariant violated: >1 transition/update")

        if self.display_line<len(self.lines)-1:
            next_evidence=max(0,pos-self.starts[self.display_line+1])
        else:
            next_evidence=0

        self.last_update_time=now
        return CueResult(
            self.display_line,preparing,switched,reason,progress,lead,
            round(velocity,3),distance,next_evidence,self.state,round(eta,3),
            transitions[0] if transitions else None,threshold,
            speech_active,raw,fresh,trusted,round(effective_conf,3),
            effective_evidence,round(pause_duration,3),pause_transition,
            round(velocity_sample,3),candidate,predicted_cursor,
            round(prediction_age,3) if prediction_age!=float("inf") else -1.0,
            prediction_active,self.boundary_support_count,transition_count,
            resume_guard,self.resume_confirmation_count,self.recovery_status,
            self.resume_reacquire_match,prediction_block_reason,
            round(prepare_eta_threshold,3),round(velocity_volatility,3)
        )
