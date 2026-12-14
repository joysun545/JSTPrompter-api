"""Isolated controller-only candidate after original V0435 reacquisition.

The frozen V0435 transaction runs first. A separately authenticated new proof
can extend only this event's copied controller evidence, at the same already
accepted reading cursor. It never joins or replaces the live matcher path.
"""
from __future__ import annotations

import copy
import math

from speech.display_alignment_v0435 import (
    DisplayLayout, DisplayMatcherView as _V0435MatcherView,
    DisplayFollowRecoveryBridge, _digest,
)
from speech.post_recovery_evidence_v0436 import ContinuousEvidenceLedger, SOURCE


class DisplayMatcherView(_V0435MatcherView):
    def __init__(self, *args, post_recovery_active=True, **kwargs):
        self._post_recovery_active = bool(post_recovery_active)
        self._post_recovery_commits = 0
        self._post_recovery_last = None
        self._post_recovery_rejection = 'unbound_session'
        super().__init__(*args, **kwargs)

    def bind_continuous(self, session_id, seek_count, *, active=True, ledger_factory=None):
        super().bind_continuous(session_id, seek_count, active=active,
                                ledger_factory=ledger_factory or ContinuousEvidenceLedger)
        self._post_recovery_rejection = 'bound_waiting_for_model'

    def _post_selection_fits_original_window(self, proof):
        """Keep the old semantic row/suffix and evidence-floor selection limits."""
        inner, ledger = self.inner, self._continuous_ledger
        try:
            q0, q1 = proof['query_span']
            t0, t1 = proof['target_span']
            row = inner._line_for(max(0, inner.cursor - 1))
            target_floor = max(0, inner.cursor - inner.suffix_window,
                               inner.starts[max(0, row - 2)])
            return (q0 >= ledger._floor(self) and q1 == len(inner.transcript)
                    and t0 >= target_floor and t1 == inner.cursor)
        except (KeyError, TypeError, ValueError, IndexError):
            return False

    def observe_continuous(self, matched, before, event, *, now, endpoint_due=False,
                           silence_seconds=0.0):
        # Exactly one observer call and the entire original V0435 transaction
        # retain priority. No fallback follows any ordinary returned copy.
        accepted = super().observe_continuous(
            matched, before, event, now=now, endpoint_due=endpoint_due,
            silence_seconds=silence_seconds)
        if accepted is not matched:
            self._post_recovery_rejection = 'ordinary_evidence_has_priority'
            return accepted
        ledger, bridge = self._continuous_ledger, self._continuous_bridge
        getter = getattr(ledger, 'post_proof', None)
        if getter is None or bridge is None:
            return accepted
        proof = getter()
        self._post_recovery_rejection = ledger.diagnostics()['post_recovery']['reason']
        if proof is None or not self._continuous_active or not self._post_recovery_active:
            return accepted
        c = bridge.controller
        if (endpoint_due or not c.speech_active or c.resume_pending
                or silence_seconds >= c.pause_hold_sec
                or bridge._following_local or bridge._epoch_rebased):
            self._post_recovery_rejection = 'original_lifecycle_guard'
            return accepted
        if self._visible_reread_veto(matched, event):
            ledger.reset('visible_reread_priority')
            self._post_recovery_rejection = 'visible_reread_priority'
            return accepted
        if (not ledger.validate_post(self, matched, before, event, now)
                or not self._post_selection_fits_original_window(proof)):
            self._post_recovery_rejection = 'post_transaction_prevalidation_rejected'
            return accepted
        count, quality = proof['exact_support'], proof['quality']
        if (type(count) is not int or count < 8 or not math.isfinite(quality)
                or not .75 <= quality <= 1.0):
            self._post_recovery_rejection = 'post_transaction_prevalidation_rejected'
            return accepted
        # The proof's true positions alone determine these values; old prefix
        # counts and paths cannot be added to them. All positional/paint,
        # candidate and primary matcher fields are copied without modification.
        prepared = copy.copy(matched)
        prepared.controller_evidence_chars = count
        prepared.controller_confidence = min(.95, quality)
        prepared.controller_bridge_chars = count
        prepared.controller_evidence_source = SOURCE
        prepared.post_recovery_evidence = copy.deepcopy(proof)
        application = {
            'proof_id':_digest([event['event_id'], proof]),
            'event_id':copy.deepcopy(event['event_id']),
            'raw_hash':_digest(self.raw_transcript),
            'canonical_hash':_digest(self.transcript),
            'original':copy.deepcopy(vars(matched)),
            'accepted':copy.deepcopy(vars(prepared)),
            'proof':copy.deepcopy(proof)}
        ledger_before = copy.deepcopy(ledger.__dict__)
        previous = (self._post_recovery_commits, self._post_recovery_last,
                    self._post_recovery_rejection)
        try:
            ledger.mark_post_applied(proof, event)
            self._post_recovery_commits += 1
            self._post_recovery_last = application
            self._post_recovery_rejection = 'committed_controller_copy'
        except Exception:
            ledger.__dict__.clear()
            ledger.__dict__.update(ledger_before)
            (self._post_recovery_commits, self._post_recovery_last,
             self._post_recovery_rejection) = previous
            self._post_recovery_rejection = 'post_transaction_rolled_back'
            return accepted
        return prepared

    def continuous_diagnostics(self):
        value = super().continuous_diagnostics()
        # Preserve the original V0435 counter's meaning and expose this family
        # separately. The total is explicitly named rather than overloading it.
        value['ordinary_applied_count'] = value['applied_count']
        value['total_applied_count'] = value['applied_count'] + self._post_recovery_commits
        value['post_recovery'] = {
            'mode':'active' if self._continuous_active and self._post_recovery_active else 'shadow',
            'applied_count':self._post_recovery_commits,
            'reason':self._post_recovery_rejection,
            'last_application':copy.deepcopy(self._post_recovery_last)}
        return value
