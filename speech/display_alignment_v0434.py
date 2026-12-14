"""Expose one physically connected recovered boundary to the old controller.

All matching, word layout, color tracking, endpoints and page decisions remain
inherited from the accepted V0433/V0432 implementations.
"""
from __future__ import annotations

import copy

from speech.display_alignment_v0433 import (
    DisplayLayout, DisplayMatcherView as _V0433MatcherView,
    DisplayFollowRecoveryBridge as _V0433Bridge,
)
from speech.recovered_evidence_v0434 import RecoveredBoundaryEvidence, SOURCE


class DisplayMatcherView(_V0433MatcherView):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._recovered_boundary_evidence = RecoveredBoundaryEvidence(self)

    def seek(self, index):
        state = self.__dict__.get('_recovered_boundary_evidence')
        if state is not None:
            state.reset('seek', sources=True)
        return super().seek(index)

    def add_event(self, text, mode='delta', event_id=None):
        state = self._recovered_boundary_evidence
        before = state.before(self, text, mode, event_id)
        result = super().add_event(text, mode=mode, event_id=event_id)
        state.after(self, result, before)
        return result


class DisplayFollowRecoveryBridge(_V0433Bridge):
    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        state = self.matcher._recovered_boundary_evidence
        event = inference_event if isinstance(inference_event, dict) else None
        boundary = bool(endpoint or (event and (event.get('is_final')
                        or event.get('kind') in ('endpoint', 'stop'))))
        proof = None
        if boundary:
            state.reset('endpoint_or_stop', sources=True)
        else:
            proof = state.prepare(self.matcher, matched, event, self.controller, self, now)
        passed = matched
        if proof is not None:
            passed = copy.copy(matched)
            passed.controller_confidence = proof['quality']
            passed.controller_evidence_chars = proof['exact_support']
            passed.controller_bridge_chars = proof['exact_support']
            passed.controller_evidence_source = SOURCE
        cue = super().update(passed, now, rms, inference_event, endpoint)
        if not boundary and event is not None:
            state.finish(self.matcher, matched, self.controller, self, cue, now, proof)
        elif not boundary and (not self.controller.speech_active or self.controller.resume_pending):
            state.reset('pause_or_resume_without_model_event', sources=True)
        return cue

    def diagnostics(self):
        return {**super().diagnostics(),
                'recovered_boundary': self.matcher._recovered_boundary_evidence.diagnostics()}
