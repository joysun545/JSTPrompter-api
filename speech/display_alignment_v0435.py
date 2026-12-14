"""Authenticate a continuous proof before one atomic semantic commit.

The accepted matcher, display map, reading paint and P2.6 controller retain
priority.  Only an externally bound, fresh nonfinal model window can replace
an unresolved ordinary-edit tail.  Model text is never rewritten.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

from speech.display_alignment_v0434 import (
    DisplayLayout, DisplayMatcherView as _V0434MatcherView,
    DisplayFollowRecoveryBridge as _V0434Bridge,
)


SOURCE = 'continuous_aligned_support_v0435'


def _identity(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _digest(value):
    return hashlib.sha256(_identity(value).encode('utf-8')).hexdigest()


class DisplayMatcherView(_V0434MatcherView):
    def __init__(self, *args, **kwargs):
        self._continuous_ledger = None
        self._continuous_bridge = None
        self._continuous_active = True
        self._continuous_commits = 0
        self._continuous_last = None
        self._continuous_rejection = 'unbound_session'
        self._continuous_consumed = set()
        super().__init__(*args, **kwargs)

    def bind_continuous(self, session_id, seek_count, *, active=True, ledger_factory=None):
        if ledger_factory is None:
            from speech.continuous_evidence_v0435_v2 import ContinuousEvidenceLedger
            ledger_factory = ContinuousEvidenceLedger
        self._continuous_ledger = ledger_factory(
            self, expected_session=session_id, expected_seek=seek_count)
        self._continuous_active = bool(active)
        self._continuous_consumed.clear()
        self._continuous_rejection = 'bound_waiting_for_model'

    def seek(self, index):
        ledger = self.__dict__.get('_continuous_ledger')
        if ledger is not None:
            ledger.reset('seek')
        return super().seek(index)

    def endpoint_boundary(self):
        ledger = self.__dict__.get('_continuous_ledger')
        if ledger is not None:
            ledger.reset('endpoint_boundary')
        return self.inner.endpoint_boundary()

    def continuous_before(self, text, mode='delta', event_id=None):
        ledger = self._continuous_ledger
        return ledger.before(self, text, mode, event_id) if ledger is not None and text else None

    def _visible_reread_veto(self, matched, event):
        """A qualified visible reread keeps the accepted local path's priority.

        Preview only the original observer on a private copy; neither the
        live observer nor a controller is updated by this guard.
        """
        bridge = self._continuous_bridge
        if bridge is None:
            return True
        if bridge._following_local or bridge._epoch_rebased:
            return True
        high_row = self._line_for(self.cursor)
        valid = bool(matched is not None and matched.advanced
                     and getattr(matched, 'controller_evidence_chars', 0) > 0
                     and getattr(matched, 'controller_confidence', 0) > 0)
        if bridge.controller.display_line >= high_row or valid:
            return False
        # Copy only observer state. A display view delegates __getattr__ to
        # its inner matcher and cannot be generically deep-copied before that
        # field exists. The preview calls neither bridge.update nor P2.6, and
        # reads the live layout/controller without assigning to either one.
        preview = object.__new__(type(bridge))
        preview.__dict__ = dict(bridge.__dict__)
        observer = bridge._observer
        if observer is not None:
            cloned = object.__new__(type(observer))
            cloned.__dict__ = dict(observer.__dict__)
            cloned.inner = copy.deepcopy(observer.inner)
            preview._observer = cloned
        local = preview._observe(event['asr_delta'], 'delta', _identity(event['event_id']))
        return bool(local is not None and preview._qualifies(local))

    def _validated_trial(self, matched, before, proof, event):
        """Prevalidate and calculate on a copy; the live matcher is untouched."""
        ledger, inner = self._continuous_ledger, self.inner
        if (ledger is None or not proof or proof != ledger.diagnostics().get('last_proof')
                or not proof.get('fully_external_bound')
                or matched is None or before is None
                or not event.get('asr_delta') or event.get('kind') != 'window'
                or event.get('is_final') or event.get('text_mode', 'delta') != 'delta'
                or matched.cursor != inner.cursor
                or inner.raw_transcript != event.get('transcript')
                or inner.transcript != event.get('alignment_transcript')
                or inner.raw_transcript != before['raw'] + event['asr_delta']
                or not inner.transcript.startswith(before['transcript'])
                or before['basis'] != id(inner)):
            return None
        public = event.get('event_id')
        if (not isinstance(public, (tuple, list)) or len(public) != 5
                or tuple(public[1:]) != tuple(before['event_id'])
                or public[0] != ledger.expected_session
                or public[1] != ledger.expected_seek):
            return None
        event_key = _identity(public)
        if event_key in self._continuous_consumed:
            return None
        p = ledger.policy
        cursor = proof.get('candidate_cursor')
        operations = [tuple(op) for op in proof.get('operations', [])]
        kind = proof.get('kind')
        if (type(cursor) is not int or not inner.cursor <= cursor <= len(inner.script)
                or not 0 <= cursor-before['cursor'] <= p.max_forward_growth
                or not operations or not operations[-1][4]
                or operations[-1][3] != cursor
                or operations[-1][1] != len(inner.transcript)
                or (kind == 'read_recovery' and cursor <= inner.cursor)
                or (kind == 'evidence_reconnect' and (cursor != inner.cursor or not matched.advanced))
                or kind not in ('read_recovery', 'evidence_reconnect')):
            return None
        for q0,q1,t0,t1,exact in operations:
            if (not 0 <= q0 <= q1 <= len(inner.transcript)
                    or not 0 <= t0 <= t1 <= cursor
                    or q1-q0 > 1 or t1-t0 > 1
                    or not (q1>q0 or t1>t0)
                    or (exact and (q1-q0 != 1 or t1-t0 != 1
                                   or inner.transcript[q0:q1] != inner.script[t0:t1]))):
                return None
        if any(a[1] != b[0] or a[3] != b[2] for a,b in zip(operations, operations[1:])):
            return None
        support, conflicts = inner._supported(operations)
        count = len({t for _,t in support})
        quality = count/max(operations[-1][1]-operations[0][0],
                            operations[-1][3]-operations[0][2], 1)
        queries = range(operations[0][0], operations[-1][1])
        witnesses = ledger._physical(self, queries)
        if (conflicts or count != proof['exact_support'] or count < p.min_exact_support
                or quality < p.min_quality or abs(quality-proof['quality']) > 1e-12
                or witnesses is None or set(proof['witness_ids']) != witnesses
                or operations[0][0] < ledger._floor(self)
                or not math.isfinite(quality)):
            return None
        pairs = set(support)
        historical = {(q,t) for q,t in ledger._committed_exact.items()
                      if operations[0][0] <= q < operations[-1][1]
                      or operations[0][2] <= t < cursor}
        if not historical <= pairs:
            return None
        # Old direct result objects and already acknowledged payloads remain
        # immutable. Only this private trial may recompute its path evidence.
        trial = copy.deepcopy(inner)
        accepted = copy.copy(matched)
        accepted.line_index = trial._line_for(cursor)
        accepted.line_progress = ((cursor-trial.starts[accepted.line_index]) /
                                 max(1, len(trial.norm_lines[accepted.line_index])))
        if kind == 'read_recovery':
            accepted.cursor, accepted.advanced = cursor, cursor > before['cursor']
            accepted.confidence = min(.95, quality)
            accepted.evidence_chars = count
            accepted.matched_text = ''.join(trial.transcript[q] for q,t in support)
            accepted.reason = 'continuous_read_recovery_v0435'
            accepted.candidate_line_index = trial._line_for(max(0, cursor-1))
            accepted.candidate_start, accepted.candidate_end = operations[0][2], cursor
            accepted.candidate_progress = ((cursor-trial.starts[accepted.candidate_line_index]) /
                                          max(1, len(trial.norm_lines[accepted.candidate_line_index])))
            accepted.candidate_confidence = accepted.confidence
            accepted.candidate_evidence_chars = count
            accepted.candidate_score = count-proof['cost']*1.3+quality*2
            accepted.candidate_rejection = ''
        else:
            # Original positional proposal continues to explain the newly
            # committed exact suffix; only its connected trust is extended.
            accepted.candidate_line_index = getattr(matched, 'semantic_candidate_line_index',
                                                    trial._line_for(max(0, cursor-1)))
        trial.cursor = cursor
        accepted = trial._apply_path_evidence(accepted, operations, fuzzy=True)
        if (accepted.controller_evidence_chars < count
                or accepted.controller_confidence < p.min_quality
                or accepted.numeric_conflicts):
            return None
        accepted.controller_evidence_source = SOURCE
        accepted.recovery_reason = kind + '_continuous_v0435'
        accepted.continuous_evidence = copy.deepcopy(proof)
        trial._pending_recovery = None
        trial.last_reason = accepted.reason
        trial.last_confidence, trial.last_evidence = accepted.confidence, accepted.evidence_chars
        trial.last_match = accepted.matched_text
        trial.last_recovery_diagnostics = {
            'kind':kind, 'exact_support':count, 'quality':quality,
            'query_span':proof['query_span'], 'target_span':proof['target_span'],
            'cost':proof['cost'], 'source':SOURCE}
        return trial, self.project(accepted), event_key

    def observe_continuous(self, matched, before, event, *, now, endpoint_due=False,
                           silence_seconds=0.0):
        ledger, bridge = self._continuous_ledger, self._continuous_bridge
        if ledger is None or bridge is None:
            return matched
        c = bridge.controller
        pause_guard = (not c.speech_active or c.resume_pending
                       or silence_seconds >= c.pause_hold_sec)
        basis = (id(self.inner), bridge.rebase_count, bool(bridge._following_local))
        proof = ledger.observe(self, matched, before, event, now=now,
                               active=not endpoint_due, paused=pause_guard,
                               resume_guard=c.resume_pending, basis_id=basis)
        self._continuous_rejection = ledger.diagnostics()['reason']
        if proof is None or not self._continuous_active:
            return matched
        if self._visible_reread_veto(matched, event):
            ledger.reset('visible_reread_priority')
            self._continuous_rejection = 'visible_reread_priority'
            return matched
        trial = self._validated_trial(matched, before, proof, event)
        if trial is None:
            self._continuous_rejection = 'transaction_prevalidation_rejected'
            return matched
        prepared, accepted, event_key = trial
        changed = ('cursor', '_path', '_pending_recovery', 'last_reason', 'last_confidence',
                   'last_evidence', 'last_match', 'last_recovery_diagnostics')
        original = {name:copy.deepcopy(getattr(self.inner, name)) for name in changed}
        ledger_before = copy.deepcopy(ledger.__dict__)
        try:
            for name in changed:
                setattr(self.inner, name, copy.deepcopy(getattr(prepared, name)))
            ledger.note_committed(self, accepted, proof, now)
        except Exception:
            for name,value in original.items():
                setattr(self.inner, name, value)
            ledger.__dict__.clear()
            ledger.__dict__.update(ledger_before)
            self._continuous_rejection = 'transaction_rolled_back'
            return matched
        self._continuous_consumed.add(event_key)
        self._continuous_commits += 1
        self._continuous_rejection = 'committed'
        self._continuous_last = {
            'proof_id':_digest([event['event_id'], proof]),
            'event_id':copy.deepcopy(event['event_id']),
            'raw_hash':_digest(self.raw_transcript), 'canonical_hash':_digest(self.transcript),
            'original':copy.deepcopy(vars(matched)), 'accepted':copy.deepcopy(vars(accepted)),
            'proof':copy.deepcopy(proof)}
        return accepted

    def continuous_diagnostics(self):
        return {'mode':'active' if self._continuous_active else 'shadow',
                'applied_count':self._continuous_commits,
                'reason':self._continuous_rejection,
                'last_application':copy.deepcopy(self._continuous_last),
                'ledger':self._continuous_ledger.diagnostics() if self._continuous_ledger else None}


class DisplayFollowRecoveryBridge(_V0434Bridge):
    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        ledger = self.matcher._continuous_ledger
        c = self.controller
        before = (c.speech_active, c.resume_pending, self.rebase_count, self._following_local)
        cue = super().update(matched, now, rms, inference_event, endpoint)
        after = (c.speech_active, c.resume_pending, self.rebase_count, self._following_local)
        if ledger is not None and (endpoint or before != after
                                   or not c.speech_active or c.resume_pending):
            ledger.reset('pause_resume_or_reading_basis_changed')
        return cue

    def diagnostics(self):
        return {**super().diagnostics(), 'continuous_evidence':self.matcher.continuous_diagnostics()}
