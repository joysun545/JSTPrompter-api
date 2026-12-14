"""
JoySun Teleprompter V0.3.9.4-P2.6 — strict resume guard three-state predictive cue controller.

Incremental from V0.3.9.3:
- Exactly one cue-state transition is permitted per update.
- SHOW_NEXT is a one-update display state; the following update only releases it
  to FOLLOW_CURRENT and does not evaluate another transition.
- Boundary rescue requires consecutive fresh, plausible matcher evidence. It
  cannot fire from stale confidence or silence.
- RMS pause detection uses hysteresis and a sustained-silence timer.
- Prediction is frozen during pause and invalidated on resume until a fresh
  trusted matcher update arrives.
- PREPARE_NEXT remains latched through pause and small ETA fluctuations.
- Cursor is monotonic; one update advances at most one displayed line.
"""
from __future__ import annotations
from dataclasses import dataclass
from collections import deque
import time

FOLLOW_CURRENT = "FOLLOW_CURRENT"
PREPARE_NEXT = "PREPARE_NEXT"
SHOW_NEXT = "SHOW_NEXT"

@dataclass
class CueResult:
    display_line_index: int
    preparing_line_index: int | None
    switched: bool
    reason: str
    current_line_progress: float
    lead_chars: int
    chars_per_sec: float
    boundary_distance: int
    matched_next_line_chars: int
    cue_state: str
    eta_to_boundary_sec: float
    state_transition: str | None
    switch_threshold_chars: int
    speech_active: bool
    raw_cursor: int
    fresh_match: bool
    trusted_match: bool
    effective_confidence: float
    effective_evidence_chars: int
    pause_duration_sec: float
    pause_transition: str | None
    velocity_sample_cps: float
    switch_candidate: bool
    predicted_cursor: int
    prediction_age_sec: float
    prediction_active: bool
    boundary_support_count: int
    transition_count_this_update: int
    resume_guard: bool
    resume_confirmation_count: int
    recovery_status: str
    resume_reacquire_match: bool = False
    prediction_block_reason: str = "none"
    prepare_eta_threshold_sec: float = 0.0
    velocity_volatility: float = 0.0

class ThreeStatePredictiveCueControllerV0394P26:
    def __init__(
        self, lines, prepare_eta_sec=3.6, switch_lead_sec=2.40,
        min_lead_chars=4, max_lead_ratio=0.52,
        velocity_window=7, min_velocity_cps=1.2, max_velocity_cps=9.0,
        velocity_alpha=0.24, max_velocity_step_ratio=0.16,
        speech_on_rms=0.012, speech_off_rms=0.007,
        pause_hold_sec=0.90,
        normal_switch_min_progress=0.60,
        normal_switch_max_progress=0.88,
        short_line_chars=4, short_line_switch_progress=0.72,
        short_line_eta_sec=0.85,
        min_match_confidence=0.22, min_match_evidence=8,
        short_match_confidence=0.50, prediction_max_age_sec=1.10,
        prediction_min_rms=None,
        boundary_rescue_progress=0.90, boundary_rescue_confidence=0.12,
        boundary_rescue_evidence=4, boundary_rescue_confirmations=2,
        resume_fresh_guard=True,
        resume_confirmations_required=2,
        resume_reacquire_min_confidence=0.10,
        resume_reacquire_min_evidence=3,
    ):
        self.lines=[str(x).strip() for x in lines if str(x).strip()]
        self.norm_lines=["".join(c for c in x.lower()
            if c.isalnum() or "\u3400"<=c<="\u9fff") for x in self.lines]
        self.starts=[]; p=0
        for line in self.norm_lines:
            self.starts.append(p); p+=len(line)
        self.ends=[s+len(x) for s,x in zip(self.starts,self.norm_lines)]
        self.total_chars=p
        self.display_line=0
        self.state=FOLLOW_CURRENT

        self.prepare_eta_sec=float(prepare_eta_sec)
        # P2.6: bounded early-preparation margin. This affects only PREPARE_NEXT;
        # it never changes any page-switch authorization condition.
        self.prepare_eta_early_margin_sec=0.60
        self.prepare_eta_volatility_margin_sec=0.80
        self.prepare_eta_cap_sec=5.20
        self.switch_lead_sec=float(switch_lead_sec)
        self.min_lead_chars=int(min_lead_chars)
        self.max_lead_ratio=float(max_lead_ratio)
        self.min_velocity_cps=float(min_velocity_cps)
        self.max_velocity_cps=float(max_velocity_cps)
        self.velocity_alpha=float(velocity_alpha)
        self.max_velocity_step_ratio=float(max_velocity_step_ratio)
        self.speech_on_rms=float(speech_on_rms)
        self.speech_off_rms=float(speech_off_rms)
        self.pause_hold_sec=float(pause_hold_sec)
        self.normal_switch_min_progress=float(normal_switch_min_progress)
        self.normal_switch_max_progress=float(normal_switch_max_progress)
        self.short_line_chars=int(short_line_chars)
        self.short_line_switch_progress=float(short_line_switch_progress)
        self.short_line_eta_sec=float(short_line_eta_sec)
        self.min_match_confidence=float(min_match_confidence)
        self.min_match_evidence=int(min_match_evidence)
        self.short_match_confidence=float(short_match_confidence)
        self.prediction_max_age_sec=float(prediction_max_age_sec)
        # P2.4: prediction is permitted only while the current audio chunk
        # still contains speech-level energy. This prevents a stale velocity
        # estimate from advancing the cue during the pre-pause hysteresis
        # window (speech_active may remain true briefly after RMS falls).
        self.prediction_min_rms=(self.speech_off_rms if prediction_min_rms is None
                                 else float(prediction_min_rms))
        self.prediction_suppressed_low_rms_updates=0
        self.boundary_rescue_progress=float(boundary_rescue_progress)
        self.boundary_rescue_confidence=float(boundary_rescue_confidence)
        self.boundary_rescue_evidence=int(boundary_rescue_evidence)
        self.boundary_rescue_confirmations=int(boundary_rescue_confirmations)
        self.resume_fresh_guard=bool(resume_fresh_guard)
        self.resume_confirmations_required=max(1,int(resume_confirmations_required))
        # Recovery-only threshold: can release the resume lock, never authorize a page turn.
        self.resume_reacquire_min_confidence=float(resume_reacquire_min_confidence)
        self.resume_reacquire_min_evidence=max(1,int(resume_reacquire_min_evidence))

        self.samples=deque(maxlen=max(3,int(velocity_window)))
        self.velocity=3.5
        self.last_cursor=0
        self.last_advance_time=None
        self.last_update_time=None
        self.prepare_latched=False
        self.speech_active=False
        self.silence_since=None
        self.pause_events=0
        self.resume_events=0
        self.rejected_switch_candidates=0
        self.accepted_switch_candidates=0
        self.boundary_rescue_switches=0
        self.transition_lock_events=0
        self.resume_guard_blocks=0
        self.last_pause_transition=None
        self.last_trusted_cursor=None
        self.last_trusted_time=None
        self.last_trusted_confidence=0.0
        self.last_trusted_evidence=0
        self.resume_pending=False
        self.resume_confirmation_count=0
        self.resume_reacquire_updates=0
        self.resume_reacquire_match=False
        self.recovery_status='normal'
        self.boundary_support_count=0
        self.max_transitions_this_update=0

    def _line_for(self,cursor):
        if not self.lines: return 0
        for i,end in enumerate(self.ends):
            if cursor<end: return i
        return len(self.lines)-1

    def _update_speech_state(self,audio_rms,now,fresh):
        previous=self.speech_active
        if audio_rms is None:
            if fresh:
                self.speech_active=True
                self.silence_since=None
        else:
            rms=float(audio_rms)
            if rms>=self.speech_on_rms:
                self.speech_active=True
                self.silence_since=None
            elif rms<=self.speech_off_rms:
                if self.silence_since is None:
                    self.silence_since=now
                if now-self.silence_since>=self.pause_hold_sec:
                    self.speech_active=False
            else:
                # Hysteresis band retains current state but interrupts a
                # consecutive-silence run to avoid false pauses from dips.
                self.silence_since=None

        transition=None
        if previous and not self.speech_active:
            self.pause_events+=1
            transition="SPEECH->PAUSE"
            self.resume_pending=False
            self.resume_confirmation_count=0
            self.resume_reacquire_updates=0
            self.resume_reacquire_match=False
            self.recovery_status="paused"
        elif not previous and self.speech_active:
            was_paused=(self.pause_events>self.resume_events)
            if was_paused:
                self.resume_events+=1
                transition="PAUSE->SPEECH"
                self.resume_pending=self.resume_fresh_guard
                self.resume_confirmation_count=0
                self.resume_reacquire_updates=0
                self.resume_reacquire_match=False
                self.recovery_status="awaiting_fresh_matches" if self.resume_pending else "normal"
                # Do not let a pre-pause velocity interval create a speed spike.
                self.last_advance_time=None
                self.samples.clear()
            else:
                transition="SILENCE->SPEECH"
                self.resume_pending=False
                self.resume_confirmation_count=0
                self.resume_reacquire_updates=0
                self.resume_reacquire_match=False
                self.recovery_status="normal"
        self.last_pause_transition=transition
        pause_duration=(max(0.0,now-self.silence_since)
                        if self.silence_since is not None else 0.0)
        return self.speech_active,pause_duration,transition

    def _update_velocity(self,pos,now,advanced):
        sample=0.0
        if advanced and self.last_advance_time is not None and now>self.last_advance_time:
            dt=now-self.last_advance_time
            delta=pos-self.last_cursor
            cps=delta/dt if dt>0 else 0.0
            if 0.18<=dt<=1.8 and self.min_velocity_cps<=cps<=self.max_velocity_cps:
                sample=cps
                self.samples.append(cps)
                ordered=sorted(self.samples)
                median=ordered[len(ordered)//2]
                proposed=self.velocity+(median-self.velocity)*self.velocity_alpha
                max_step=max(0.20,self.velocity*self.max_velocity_step_ratio)
                self.velocity=max(self.velocity-max_step,
                                  min(self.velocity+max_step,proposed))
        if advanced:
            self.last_cursor=pos
            self.last_advance_time=now
        return self.velocity,sample

    def update(self,cursor,now=None,audio_rms=None,matcher_advanced=False,
               matcher_confidence=0.0,matcher_evidence_chars=0):
        now=time.monotonic() if now is None else float(now)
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
        fresh_trusted=(fresh and speech_active and (
            (short_context and evidence>=1 and conf>=self.short_match_confidence) or
            (not short_context and evidence>=self.min_match_evidence and
             conf>=self.min_match_confidence)
        ))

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
            elif boundary_confirmed or short_ready or lead_ready or progress_guard or boundary_rescue:
                self.display_line+=1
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
