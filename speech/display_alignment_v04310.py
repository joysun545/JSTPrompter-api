"""Display a verified short-row completion on the next recovery confirmation.

The V0439 matcher, controller, progress and normal projection run first, once.
Only the projected guide can consume the one-window receipt. The controller
retains its own guide until it catches up through the original rules.
"""
from __future__ import annotations

import copy
import math

from speech import complete_row_handoff
from speech.paired_resume import PairedController
from speech.cue_rhythm import RecoveryEvidence, RhythmicCueController

from speech.display_alignment_v0439 import (
    DisplayFollowRecoveryBridge as _OriginalBridge, DisplayLayout, DisplayMatcherView,
    ShortEvidenceCueControllerV0423,
)
from speech.presentation_projection_v0438 import ResumePresentationProjection
from speech.presentation_evidence_v0438 import _digest
from speech.protected_spans_v0435 import ProtectionMap, _NUMBER

KIND = 'verified_resume_row_v04310'
WINDOW_SEC = 0.6


def _prepared_only(cue):
    # PREPARE_NEXT changes the controller state but does not turn a row.
    return (cue.cue_state == 'PREPARE_NEXT' and not cue.switched
            and cue.preparing_line_index == cue.display_line_index + 1
            and (cue.transition_count_this_update, cue.state_transition) in (
                (1, 'FOLLOW_CURRENT->PREPARE_NEXT'), (0, None)))


def _raw_letters(mapping, start, end):
    atoms = [g for g in mapping.mapping.groups if g[0] < end and g[1] > start]
    if len(atoms) != end-start or any(
            g[0] != start+i or g[1]-g[0] != 1 or g[3]-g[2] != 1
            for i, g in enumerate(atoms)):
        return None
    return ''.join(mapping.raw[g[2]:g[3]] for g in atoms)


def _ordinary_prefix(query, target, q, t, size):
    """Verify the raw continuation and return only its unprotected prefix.

    A final, single, unchanged Han numeral may be the unresolved beginning
    of a declared quantity. It is excluded from the boundary proof. Reject
    every collision, folded substitute, model, or quantity inside the proof.
    """
    raw = _raw_letters(query, q, q+size)
    if not raw or raw != _raw_letters(target, t, t+size):
        return 0
    q_hits = [s for s in query.spans if s.canonical_start < q+size and s.canonical_end > q]
    t_hits = [s for s in target.spans if s.canonical_start < t+size and s.canonical_end > t]
    if not q_hits and not t_hits:
        return size
    if len(q_hits) != 1 or len(t_hits) != 1:
        return 0
    left, right = q_hits[0], t_hits[0]
    if (left.conflict or right.conflict or left.kind != 'opaque' or right.kind != 'quantity'
            or left.reason != 'unknown_number_structure' or left.raw != raw[-1]
            or not right.raw.startswith(left.raw) or not _NUMBER.fullmatch(left.raw)
            or not '\u3400' <= raw[-1] <= '\u9fff'
            or left.canonical_start != q+size-1 or left.canonical_end != q+size
            or right.canonical_start != t+size-1 or right.canonical_end <= t+size):
        return 0
    return size-1


class ResumeRowProjection(ResumePresentationProjection):
    def __init__(self):
        super().__init__(active=True)
        self.pending_row = None
        self.handoff_count = 0
        self.last_handoff = None
        self.handoff_failure = None

    def _scope(self, bridge, cue, now):
        ledger = self.ledger
        cycle = ledger._cycle
        if (not cycle or ledger._binding != cycle['binding']
                or cycle['guide'] != cue.display_line_index
                or bridge.controller.resume_events != cycle['resume_event']
                or ledger._scope != cycle['scope'] or bridge._following_local
                or bridge.rebase_count or bridge._epoch_rebased
                or bridge._event_requires_context_reset
                or not math.isfinite(now) or not cue.speech_active
                or cue.pause_transition or cue.switched or self._lead
                or self._visible != cue.display_line_index
                or self._stopped or self._failure or not ledger.active
                or bridge.last_reading_progress['reset']
                or bridge.controller._cadence_until is not None
                and now < bridge.controller._cadence_until):
            return None
        return (ledger._binding, cycle['number'], cycle['resume_event'],
                ledger._scope, self._epoch, self._layout_hash, self._visible)

    def _window(self, bridge, cue, event, now):
        # Only the existing observer can bind a fresh public ID to the native
        # window and raw/canonical delta. Empty ticks never create an offer.
        offer = self.ledger._offer
        frame = bridge.last_reading_progress
        if (not offer or not event or event.get('is_final') is not False
                or event.get('kind') != 'window' or event.get('text_mode','delta') != 'delta'
                or list(event['event_id']) != offer['public_id'] or offer['now'] != now
                or offer['binding'] != self.ledger._binding or offer['scope'] != self.ledger._scope
                or offer['native_id'] in self.ledger._consumed
                or offer['matcher'] is not bridge.matcher or offer['bridge'] is not bridge
                or not cue.fresh_match or not cue.resume_reacquire_match
                or not bridge.last_input_advanced or not frame['advanced'] or not frame['fresh']
                or frame['source'] != 'committed' or frame['cursor'] != bridge.reading_cursor
                or not .75 <= bridge.last_input_confidence <= 1):
            return None
        result = offer['matched']
        if (not result or not result.advanced or result.cursor != bridge.reading_cursor
                or result.cursor != bridge.matcher.cursor or result.candidate_end != result.cursor
                or self.ledger._ambiguous(result) or result.candidate_rejection
                or result.numeric_conflicts or result.delta_mode != 'delta'):
            return None
        return offer

    def _remember(self, bridge, cue, scope, offer, now):
        c, m = bridge.controller, bridge.matcher
        row, guide = c._last_row_evidence, cue.display_line_index
        if (not cue.resume_guard or cue.resume_confirmation_count != 1
                or not c.resume_pending or cue.reason != 'resume_wait_fresh_match'
                or not cue.trusted_match or not c._last_short_trust_used
                or not row or not row['eligible'] or row['row_index'] != guide
                or row['completion_path'] != 'high_coverage_two_events'
                or row['numeric_conflicts'] or row['ambiguous'] or row['witness_count'] < 2
                or guide+1 >= len(m.starts) or row['basis_id'] != str(id(m))):
            return
        start, end = m.starts[guide], m.ends[guide]
        if (bridge.reading_cursor != end or row['reading_cursor'] != end
                or end-1 not in row['fresh_target_positions']
                or not {end-2, end-1}.issubset(row['support_positions'])):
            return
        # The old row must have a unique alignment within this recovery cycle.
        # Require a connected path, allowing at most one interior substitution.
        length = end-start
        q = len(m.transcript)-length
        ops = m._path[-length:]
        if (not 5 <= length <= 7 or q < self.ledger._cycle['floor'] or len(ops) != length
                or any(tuple(op[:4]) != (q+i, q+i+1, start+i, start+i+1)
                       for i, op in enumerate(ops))):
            return
        support = {op[2] for op in ops if op[4]}
        if (support != set(row['support_positions']) or len(support) < length-1
                or start not in support):
            return
        witnesses = set()
        for t in support:
            facts = self.ledger._facts.get(t, set())
            if len(facts) != 1:
                return
            qi, owner = next(iter(facts))
            if (qi != q+t-start or owner not in self.ledger._sources
                    or owner[:2] != offer['scope'] or owner[2] > offer['native_id'][2]
                    or t == end-1 and owner != offer['native_id']):
                return
            witnesses.add(owner)
        if len(witnesses) < 2:
            return
        self.pending_row = dict(scope=scope, time=now, event_id=list(offer['public_id']),
                                end=end, start=start, q=q, raw=offer['raw'], text=offer['canonical'],
                                epoch=row['epoch'], path=tuple(tuple(op) for op in ops),
                                witnesses=len(witnesses), support=len(support))

    def _proof(self, pending, bridge, cue, offer, event, now):
        row, m = bridge.controller._last_row_evidence, bridge.matcher
        end, start, q = pending['end'], pending['start'], pending['q']
        pos = bridge.reading_cursor
        n = pos-end
        if (cue.resume_guard or cue.resume_confirmation_count != 2
                or bridge.controller.resume_pending or cue.recovery_status != 'recovered'
                or cue.trusted_match or cue.reason != 'reject_low_confidence_or_evidence'
                or not _prepared_only(cue) or not cue.switch_candidate
                or not 4 <= bridge.last_input_evidence_chars < bridge.controller.min_match_evidence
                or not row or row['epoch'] != pending['epoch'] or row['basis_id'] != str(id(m))
                or row['numeric_conflicts'] or row['ambiguous']
                or n not in (2,3) or pos >= m.ends[self._visible+1]
                or offer['public_id'][3]-pending['event_id'][3] != 3
                or not math.isclose(now-pending['time'], getattr(bridge, 'window_seconds', WINDOW_SEC), abs_tol=1e-6)
                or offer['raw'] != pending['raw']+event['asr_delta']
                or offer['query_span'] != [len(pending['text']), len(pending['text'])+n]
                or offer['canonical'] != pending['text']+m.script[end:pos]
                or bridge.last_reading_progress['line_index'] != self._visible+1
                or set(row['fresh_target_positions']) != set(range(end, pos))
                or set(row['next_support_positions']) != set(range(end, pos))):
            return None
        query, target = ProtectionMap(m.raw_transcript), ProtectionMap(''.join(m.alignment_lines))
        qend = len(pending['text'])
        if (target.canonical != m.script or query.canonical != m.transcript
                or target.positions.intersection(range(start,end))
                or query.positions.intersection(range(q,qend))):
            return None
        ordinary = _ordinary_prefix(query, target, qend, end, n)
        if not ordinary or (ordinary < 2 and pending['witnesses'] < 3):
            return None
        anchor = m.script[end-2:end+ordinary]
        if (m.script.find(anchor) != end-2 or m.script.find(anchor, end-1) >= 0
                or query.canonical[qend-2:qend+ordinary] != anchor
                or not _raw_letters(query,qend-2,qend)
                or _raw_letters(query,qend-2,qend) != _raw_letters(target,end-2,end)):
            return None
        # No edit, competing physical owner or move to an unrelated path.
        trail = tuple((qend+i,qend+i+1,end+i,end+i+1,True) for i in range(n))
        combined = pending['path'] + trail
        if tuple(tuple(op) for op in m._path[-len(combined):]) != combined:
            return None
        if any(self.ledger._facts.get(end+i) != {(qend+i, offer['native_id'])}
               for i in range(ordinary)):
            return None
        data = dict(kind=KIND, prior_event_id=pending['event_id'], boundary=end,
                    ordinary_prefix=ordinary, event_id=offer['public_id'],
                    guide=self._visible, read_row=self._visible+1, reading_cursor=pos,
                    support=pending['support'], witnesses=pending['witnesses'],
                    capture_time_sec=now, epoch=self._epoch, layout_hash=self._layout_hash,
                    raw_hash=offer['raw_hash'], canonical_hash=offer['canonical_hash'])
        return {**data, 'proof_id': _digest(data)}

    def _publish(self, bridge, proof):
        self._lead = copy.deepcopy(proof)
        self._visible = proof['read_row']
        self._release_pending = True
        result = self._make_frame(bridge, proof['guide'], action='grant', changed=True)
        result['handoff'] = {k:copy.deepcopy(proof[k]) for k in
                             ('kind','proof_id','prior_event_id','boundary','ordinary_prefix')}
        self._frame = copy.deepcopy(result)
        self.last_handoff = copy.deepcopy(proof)
        self.handoff_count += 1
        return result

    def after(self, legacy_cue, bridge, *, now, rms, event=None, endpoint=False):
        # Give all established authorizations and transitions precedence.
        release = self._release_pending
        base = super().after(legacy_cue, bridge, now=now, rms=rms, event=event, endpoint=endpoint)
        pending, self.pending_row = self.pending_row, None
        if (self.handoff_failure or not base or base['action'] != 'base' or base['changed']
                or release or endpoint or not pending and not legacy_cue.resume_guard):
            return base
        try:
            scope = self._scope(bridge, legacy_cue, now)
            if (not scope or rms is None or not math.isfinite(rms)
                    or rms <= bridge.controller.prediction_min_rms):
                return base
            if pending and (scope != pending['scope'] or not 0 < now-pending['time'] <= getattr(bridge, 'window_seconds', WINDOW_SEC)+1e-6):
                return base
            if event is None:
                if (pending and legacy_cue.resume_guard and legacy_cue.resume_confirmation_count == 1
                        and bridge.reading_cursor == pending['end']
                        and bridge.matcher.raw_transcript == pending['raw']):
                    self.pending_row = pending
                return base
            offer = self._window(bridge, legacy_cue, event, now)
            if not offer:
                return base
            if pending is None:
                self._remember(bridge, legacy_cue, scope, offer, now)
                return base
            proof = self._proof(pending, bridge, legacy_cue, offer, event, now)
            if proof:
                saved = vars(self).copy()
                try:
                    return self._publish(bridge, proof)
                except Exception:
                    self.__dict__.update(saved)
                    raise
        except Exception:
            self.handoff_failure = 'handoff_failed_closed'
            self.pending_row = None
        return base

    def stop(self, bridge, reason='explicit_stop'):
        self.pending_row = None
        return super().stop(bridge, reason)


class CompleteRowProjection(ResumeRowProjection):
    """Keep reread receipts separate from the forward-only recovery ledger."""
    def __init__(self):
        super().__init__()
        self.prefix = None
        self.completions = 0
        self.last_completion = None
        self.completion_failure = None

    def after(self, legacy_cue, bridge, *, now, rms, event=None, endpoint=False):
        release = self._release_pending
        base = super().after(legacy_cue, bridge, now=now, rms=rms, event=event, endpoint=endpoint)
        pending, self.prefix = self.prefix, None
        if release or self.completion_failure or not base or not pending and base['action'] != 'epoch_reset':
            return base
        saved = vars(self).copy()
        try:
            self.prefix, proof = complete_row_handoff.offer(
                self, bridge, legacy_cue, base, pending, now=now, rms=rms, event=event, endpoint=endpoint)
            if not proof:
                return base
            self._lead = copy.deepcopy(proof)
            self._visible = proof['read_row']
            self._release_pending = True
            frame = self._make_frame(bridge, proof['guide'], action='grant', changed=True)
            frame['handoff'] = {k:copy.deepcopy(proof[k]) for k in
                                ('kind','proof_id','prior_event_id','boundary','prefix_cursor')}
            self._frame = copy.deepcopy(frame)
            self.last_completion = proof
            self.completions += 1
            return frame
        except Exception:
            self.__dict__.update(saved)
            self.completion_failure = 'complete_row_failed_closed'
            return base

    def stop(self, bridge, reason='explicit_stop'):
        self.prefix = None
        return super().stop(bridge, reason)


class DisplayFollowRecoveryBridge(_OriginalBridge):
    def __init__(self, *args, resume_handoff_active=True, complete_row_active=True, **kwargs):
        super().__init__(*args, **kwargs)
        if self._presentation_requested and resume_handoff_active:
            self.presentation_projection = CompleteRowProjection() if complete_row_active else ResumeRowProjection()

    def _validate(self, frame, cue, event, endpoint, *, now):
        if not isinstance(frame, dict) or 'handoff' not in frame:
            return super()._validate(frame, cue, event, endpoint, now=now)
        p = self.presentation_projection
        if isinstance(p, CompleteRowProjection) and frame['handoff'].get('kind') == complete_row_handoff.KIND:
            proof, prior = p.last_completion, self.last_presentation
            guide = cue.display_line_index
            progress = self.last_reading_progress
            if not proof or not prior or not event or endpoint or not _prepared_only(cue):
                return False
            expected = p._make_frame(self, guide, action='grant', changed=True)
            expected['handoff'] = {k:proof[k] for k in
                                   ('kind','proof_id','prior_event_id','boundary','prefix_cursor')}
            return bool(frame == expected == p._frame and p._lead == proof
                        and not p._stopped and not p._failure and not p.completion_failure
                        and not self._presentation_failure and p.ledger.active
                        and prior['epoch'] == proof['epoch'] == frame['epoch']
                        and prior['layout_hash'] == proof['layout_hash'] == frame['layout_hash']
                        and prior['visible_index'] == proof['guide'] == guide
                        and prior['cursor'] == proof['prefix_cursor'] < proof['boundary']
                        and proof['read_row'] == frame['visible_index'] == guide+1
                        and proof['boundary'] == self.matcher.ends[guide+1] == frame['cursor']
                        and proof['reading_cursor'] == self.reading_cursor == progress['cursor']
                        and proof['capture_time_sec'] == now and proof['event_id'] == list(event['event_id'])
                        and _digest({k:v for k,v in proof.items() if k != 'proof_id'}) == proof['proof_id']
                        and event['kind'] == 'window' and event['is_final'] is False
                        and progress['fresh'] and progress['advanced'] and progress['line_index'] == guide+2
                        and cue.fresh_match and cue.speech_active and not cue.trusted_match
                        and not cue.resume_guard and cue.resume_confirmation_count == 2)
        if not isinstance(p, ResumeRowProjection) or not p.last_handoff:
            return False
        proof = p.last_handoff
        guide = cue.display_line_index
        prior = self.last_presentation
        expected = p._make_frame(self, guide, action='grant', changed=True)
        expected['handoff'] = {key:proof[key] for key in
                               ('kind','proof_id','prior_event_id','boundary','ordinary_prefix')}
        return bool(not endpoint and not p._stopped and not p._failure and not p.handoff_failure
                    and not self._presentation_failure and p.ledger.active
                    and prior and prior['visible_index'] == guide and prior['epoch'] == proof['epoch']
                    and prior['layout_hash'] == proof['layout_hash'] and p._lead == proof
                    and frame == expected == p._frame and proof['kind'] == KIND
                    and _digest({k:v for k,v in proof.items() if k != 'proof_id'}) == proof['proof_id']
                    and event and event['kind'] == 'window' and event['is_final'] is False
                    and proof['event_id'] == list(event['event_id']) and proof['capture_time_sec'] == now
                    and proof['guide'] == guide and proof['read_row'] == frame['visible_index'] == guide+1
                    and proof['reading_cursor'] == self.reading_cursor == frame['cursor']
                    and self.last_reading_progress['line_index'] == guide+1
                    and self.last_reading_progress['fresh'] and self.last_reading_progress['advanced']
                    and cue.fresh_match and cue.speech_active and not cue.trusted_match
                    and not cue.resume_guard and _prepared_only(cue))

    def diagnostics(self):
        data = super().diagnostics()
        p = self.presentation_projection
        enabled = isinstance(p, ResumeRowProjection)
        data['resume_handoff_v04310'] = {
            'enabled':enabled, 'applied_count':p.handoff_count if enabled else 0,
            'last_application':copy.deepcopy(p.last_handoff) if enabled else None,
            'failure':p.handoff_failure if enabled else None}
        if isinstance(p, CompleteRowProjection):
            data['complete_row_handoff'] = {
                'enabled':True, 'applied_count':p.completions,
                'last_application':copy.deepcopy(p.last_completion), 'failure':p.completion_failure}
        return data


def make_display_core(alignment_lines, display_lines, start_index=0,
                      progress_epoch_prefix='reading', *, continuous_active=True,
                      ledger_factory=None, post_recovery_active=True,
                      presentation_active=True, terminal_paint_active=True,
                      resume_handoff_active=True, complete_row_active=True,
                      rhythm_active=False, paired_resume_active=False,
                      term_cue_active=False, whole_resume_active=False, inner=None):
    layout = DisplayLayout(alignment_lines, display_lines)
    matcher = DisplayMatcherView(alignment_lines, display_lines, layout=layout, inner=inner,
                                 post_recovery_active=post_recovery_active,
                                 terminal_paint_active=terminal_paint_active)
    matcher.seek(start_index)
    policy = RhythmicCueController if rhythm_active else ShortEvidenceCueControllerV0423
    if rhythm_active and paired_resume_active:
        policy = PairedController
    controller = policy(display_lines, catchup_interval_sec=.60)
    controller.norm_lines = list(matcher.norm_lines)
    controller.starts, controller.ends = list(matcher.starts), list(matcher.ends)
    controller.total_chars = len(matcher.script)
    controller.display_line, controller.last_cursor = start_index, matcher.cursor
    bridge = DisplayFollowRecoveryBridge(display_lines, matcher, controller,
        progress_epoch_prefix=progress_epoch_prefix, presentation_active=presentation_active,
        terminal_paint_active=terminal_paint_active, resume_handoff_active=resume_handoff_active,
        complete_row_active=complete_row_active)
    if rhythm_active:
        if paired_resume_active:
            controller.term_cue_active = bool(term_cue_active)
            controller.whole_resume_active = bool(whole_resume_active)
            controller.bind_resume(bridge)
        bridge.row_evidence_tracker = RecoveryEvidence(display_lines)
        bridge.row_evidence_tracker.lines = list(matcher.norm_lines)
    matcher._continuous_bridge = bridge
    values = str(progress_epoch_prefix).rsplit(':', 1)
    if len(values) == 2 and values[0] and values[1].isdigit():
        matcher.bind_continuous(values[0], int(values[1]), active=continuous_active,
                                ledger_factory=ledger_factory)
    return matcher, controller, bridge
