"""Read-only control evidence after an independently accepted exact recovery.

The accepted V0435 observer remains first and returns its own proofs unchanged.
This additional observer never proposes another reading position or writes a
matcher path.  It only prepares a separately named, fixed-end control proof.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import copy
import hashlib
import math

from speech.continuous_evidence_v0435 import (
    EvidencePolicy, _fixed_paths, _identity, _native, _ordinary,
)
from speech.continuous_evidence_v0435_v2 import ContinuousEvidenceLedger as _V0435Ledger
from speech.protected_spans_v0435 import ProtectionMap, RULE_VERSION
from speech.reading_progress_v0423 import _LineMap


SOURCE = 'post_recovery_episode_support_v0436'
PROOF_FAMILY = 'separated_error_episodes_v0436'


@dataclass(frozen=True)
class PostRecoveryPolicy:
    min_right_anchor: int = 5
    max_right_anchor: int = 12
    min_right_sources: int = 2
    min_retained_context: int = 2
    max_retained_context: int = 12
    context_max_age_sec: float = 3.0
    max_query_gap: int = 6
    max_target_gap: int = 6
    max_total_span: int = 24
    required_error_episodes: int = 2
    max_edits_per_episode: int = 2
    max_cost_per_episode: float = 2.0
    min_exact_separator: int = 2
    min_total_edits: int = 3
    max_total_edits: int = 4
    max_total_cost: float = 4.0
    min_exact_support: int = 8
    min_quality: float = .75
    local_veto_radius_chars: int = 48
    ambiguity_score_margin: float = .8


def _digest(value):
    return hashlib.sha256(_identity(value).encode('utf-8')).hexdigest()


def _edit_cost(op):
    q0, q1, t0, t1, exact = op
    if exact:
        return 0.0
    return 1.0 if q1 > q0 and t1 > t0 else .85


def _episodes(operations, policy):
    """Partition errors by at least two observed exact intervening positions."""
    false_indexes = [index for index, op in enumerate(operations) if not op[4]]
    if not policy.min_total_edits <= len(false_indexes) <= policy.max_total_edits:
        return None
    groups = []
    current = [false_indexes[0]]
    for index in false_indexes[1:]:
        previous = current[-1]
        separator = operations[previous + 1:index]
        if len(separator) >= policy.min_exact_separator and all(op[4] for op in separator):
            groups.append(current)
            current = [index]
        else:
            current.append(index)
    groups.append(current)
    if len(groups) != policy.required_error_episodes:
        return None
    result = []
    for indexes in groups:
        cost = sum(_edit_cost(operations[index]) for index in indexes)
        if len(indexes) > policy.max_edits_per_episode or cost > policy.max_cost_per_episode + 1e-12:
            return None
        result.append({'operation_span':[indexes[0], indexes[-1] + 1],
                       'edit_count':len(indexes), 'cost':round(cost, 12)})
    return result


class ContinuousEvidenceLedger(_V0435Ledger):
    """Separate post-recovery proofs, without changing ordinary V0435 proofs."""
    def __init__(self, matcher, policy=None, *, expected_session=None, expected_seek=None):
        self.post_policy = PostRecoveryPolicy()
        self._post_trusted = {}
        self._post_bad_sources = set()
        self._post_canonical_valid = True
        self._post_generation = 0
        self._post_floor = None
        self._post = self._post_observation = None
        self._post_consumed = set()
        self._post_count = self._post_applied_count = 0
        self._post_last_application = None
        self._post_reason = 'initial'
        super().__init__(matcher, policy, expected_session=expected_session, expected_seek=expected_seek)

    def reset(self, reason='explicit_reset'):
        super().reset(reason)
        self._post_trusted.clear()
        self._post_generation += 1
        self._post_floor = None
        self._post = self._post_observation = None
        self._post_reason = str(reason)
        # Like the parent physical identities, applied event IDs stay consumed.

    def _remember(self, matcher, matched, now):
        super()._remember(matcher, matched, now)
        self._post_trusted = {key:value for key,value in self._post_trusted.items()
                              if key in self._anchors}
        if (not getattr(matched, 'advanced', False)
                or not self._post_canonical_valid
                or getattr(matched, 'controller_evidence_chars', 0) < self.post_policy.min_exact_support
                or getattr(matched, 'controller_confidence', 0) < self.post_policy.min_quality):
            return
        for key, anchor in self._anchors.items():
            if anchor['t1'] == matcher.cursor and anchor['time'] == float(now):
                sources = self._physical(matcher, [op[0] for op in anchor['operations']])
                if sources is None or sources & self._post_bad_sources:
                    continue
                self._post_trusted.setdefault(key, {
                    'time':float(now), 'evidence_chars':int(matched.controller_evidence_chars),
                    'confidence':float(matched.controller_confidence),
                    'generation':self._post_generation})

    @staticmethod
    def _state(matcher):
        return {'basis':id(getattr(matcher, 'inner', matcher)),
                'cursor':matcher.cursor, 'script':matcher.script, 'raw':matcher.raw_transcript,
                'transcript':matcher.transcript,
                'path':tuple(tuple(op) for op in matcher._path),
                'sources':tuple(tuple(span) for span in matcher._source_event_spans),
                'floor':ContinuousEvidenceLedger._floor(matcher)}

    def _right(self, matcher, matched, before, current_source):
        p = self.post_policy
        if (not getattr(matched, 'advanced', False) or matched.cursor != matcher.cursor
                or matcher.cursor <= before['cursor']
                or not 0 < getattr(matched, 'controller_evidence_chars', 0) < p.min_exact_support
                or matched.candidate_end != matcher.cursor
                or matched.confidence != 1.0 or matched.candidate_confidence != 1.0
                or matched.evidence_chars < p.min_right_anchor
                or matched.candidate_evidence_chars < p.min_right_anchor):
            return None
        size = matched.candidate_end - matched.candidate_start
        if (size < p.min_right_anchor or size > len(matcher.transcript)
                or matcher.transcript[-size:] != self.script[matched.candidate_start:matched.candidate_end]):
            return None
        run = []
        for operation in reversed(matcher._path):
            q0,q1,t0,t1,exact = operation
            if (not exact or q1-q0 != 1 or t1-t0 != 1
                    or matcher.transcript[q0:q1] != self.script[t0:t1]):
                break
            if run and (q1 != run[-1][0] or t1 != run[-1][2]):
                break
            run.append(tuple(operation))
            if len(run) == p.max_right_anchor:
                break
        run.reverse()
        if (len(run) < p.min_right_anchor or run[-1][1] != len(matcher.transcript)
                or run[-1][3] != matcher.cursor or run[-1][0] < len(before['transcript'])):
            return None
        sources = self._physical(matcher, [op[0] for op in run])
        if sources is None or len(sources) < p.min_right_sources or current_source not in sources:
            return None
        text = self.script[run[0][2]:run[-1][3]]
        first = self.script.find(text)
        if first != run[0][2] or self.script.find(text, first + 1) != -1:
            return None  # Count overlapping occurrences as ambiguity too.
        return run, sources

    def _build_post(self, matcher, matched, before, event, now, prior):
        p = self.post_policy
        if event.get('alignment_transcript') != matcher.transcript:
            return None, 'unbound_public_canonical_snapshot'
        if (not self._protection_consistent or matcher.script != self.script or self._history_conflicted
                or self.expected_session is None or self.expected_seek is None
                or self.policy != EvidencePolicy()):
            return None, 'unbound_or_nonstandard_basis'
        current_source = _identity(before['event_id'])
        right_data = self._right(matcher, matched, before, current_source)
        if right_data is None:
            return None, 'no_independent_unique_exact_right_anchor'
        right, right_sources = right_data
        rq, rt = right[0][0], right[0][2]
        query_map = ProtectionMap(matcher.raw_transcript)
        if query_map.canonical != matcher.transcript:
            return None, 'query_mapping_conflict'
        ordinary = _ordinary(query_map.mapping)
        allowed_query = [value and index not in query_map.positions
                         for index,value in enumerate(ordinary)]
        before_pairs = {(a,c) for a,b,c,d,exact in before['path']
                        if exact and b-a == d-c == 1}
        previous_history = prior['history']
        candidates = []
        seen_context = set()
        for key, stored in prior['trusted'].items():
            anchor = prior['anchors'].get(key)
            if (anchor is None or key not in self._anchors or key not in self._post_trusted
                    or stored != self._post_trusted[key]
                    or anchor != self._anchors[key]
                    or stored['generation'] != self._post_generation
                    or not 0 <= now-stored['time'] <= p.context_max_age_sec
                    or anchor['t1'] != before['cursor']):
                continue
            context = []
            for op in reversed(anchor['operations']):
                q0,q1,t0,t1,exact = op
                if (not exact or q1-q0 != 1 or t1-t0 != 1
                        or q0 < self._floor(matcher)
                        or not (0 <= q0 < len(allowed_query) and allowed_query[q0])
                        or not (0 <= t0 < len(self._script_ordinary) and self._script_ordinary[t0])
                        or matcher.transcript[q0:q1] != self.script[t0:t1]
                        or (q0,t0) not in before_pairs or previous_history.get(q0) != t0):
                    break
                if context and (q1 != context[-1][0] or t1 != context[-1][2]):
                    break
                context.append(tuple(op))
                if len(context) == p.max_retained_context:
                    break
            context.reverse()
            if len(context) < p.min_retained_context:
                continue
            signature = tuple(context)
            if signature in seen_context:
                continue
            seen_context.add(signature)
            q0, qa, t0, ta = context[0][0], context[-1][1], context[0][2], context[-1][3]
            if (ta != before['cursor'] or not 1 <= rq-qa <= p.max_query_gap
                    or not 1 <= rt-ta <= p.max_target_gap
                    or max(len(matcher.transcript)-q0, matcher.cursor-t0) > p.max_total_span
                    or not all(allowed_query[q0:]) or not all(self._script_ordinary[t0:matcher.cursor])):
                continue
            query_gap, target_gap = matcher.transcript[qa:rq], self.script[ta:rt]
            fixed = next(((cost, relative) for cost,end,relative in _fixed_paths(query_gap,target_gap)
                          if end == len(target_gap)), None)
            if fixed is None:
                continue
            cost, relative = fixed
            gap = [(qa+a,qa+b,ta+c,ta+d,exact) for a,b,c,d,exact in relative]
            episodes = _episodes(gap, p)
            if (episodes is None or not 2.0 < cost <= p.max_total_cost + 1e-12
                    or abs(cost-sum(_edit_cost(op) for op in gap)) > 1e-10):
                continue
            operations = context + gap + right
            if self.protection.veto(query_map, operations):
                continue
            support, conflicts = matcher._supported(operations)
            pairs = set(support)
            count = len({t for _,t in pairs})
            quality = count/max(len(matcher.transcript)-q0, matcher.cursor-t0, 1)
            historical = {(q,t) for q,t in self._committed_exact.items()
                          if q0 <= q < len(matcher.transcript) or t0 <= t < matcher.cursor}
            if (conflicts or count < p.min_exact_support or quality < p.min_quality
                    or not historical <= pairs
                    or not {(op[0],op[2]) for op in context+right} <= pairs):
                continue
            witnesses = self._physical(matcher, range(q0, len(matcher.transcript)))
            if witnesses is None or witnesses & self._post_bad_sources:
                continue
            if self._competing(matcher, matcher.transcript[q0:], t0, matcher.cursor, count, cost, quality):
                continue
            candidates.append({
                'kind':'post_recovery_evidence_reconnect', 'proof_family':PROOF_FAMILY,
                'candidate_cursor':matcher.cursor, 'new_read_positions':0,
                'query_span':[q0,len(matcher.transcript)], 'target_span':[t0,matcher.cursor],
                'left_context_query_span':[q0,qa], 'left_context_span':[t0,ta],
                'left_context_exact':len(context), 'left_confirmed_time_sec':stored['time'],
                'left_trusted_evidence_chars':stored['evidence_chars'],
                'left_trusted_confidence':stored['confidence'],
                'right_anchor_query_span':[rq,len(matcher.transcript)],
                'right_anchor_span':[rt,matcher.cursor], 'right_exact':len(right),
                'operations':operations, 'episodes':episodes, 'cost':round(cost,12),
                'exact_support':count, 'quality':quality,
                'fresh_support':sum(q >= len(before['transcript']) for q,t in pairs),
                'witness_ids':sorted(witnesses), 'post_edit_witness_ids':sorted(right_sources),
                'capture_time_sec':float(now), 'protection_rule':RULE_VERSION,
                'external_session_bound':True, 'external_seek_bound':True,
                'fully_external_bound':True})
        if not candidates:
            return None, 'no_qualified_post_recovery_proof'
        candidates.sort(key=lambda value:(-value['exact_support'], -value['quality'], value['cost'],
                                           value['query_span'][0], value['target_span'][0]))
        return candidates[0], 'qualified_post_recovery_proof'

    def observe(self, matcher, matched, before, inference_event=None, *, now=0.0,
                active=True, paused=False, resume_guard=False, basis_id=None):
        self._post = self._post_observation = None
        event = inference_event if isinstance(inference_event, dict) else None
        self._post_canonical_valid = (event is not None
                                      and event.get('alignment_transcript') == matcher.transcript)
        if event is not None and not self._post_canonical_valid:
            # Ordinary V0435 authentication/returns remain unchanged. This
            # new family cannot retain or later borrow a malformed snapshot.
            self._post_trusted.clear()
            self._post_generation += 1
            if isinstance(before, dict) and before.get('event_id') is not None:
                self._post_bad_sources.add(_identity(before['event_id']))
        floor = self._floor(matcher)
        if self._post_floor is not None and floor != self._post_floor:
            self._post_trusted.clear()
            self._post_generation += 1
        self._post_floor = floor
        prior = {'history':dict(self._committed_exact),
                 'trusted':copy.deepcopy(self._post_trusted),
                 'anchors':copy.deepcopy(self._anchors)}
        generation, vetoes = self._post_generation, self._protection_vetoes
        normal = super().observe(matcher, matched, before, inference_event, now=now,
                                 active=active, paused=paused, resume_guard=resume_guard,
                                 basis_id=basis_id)
        retained_sources = {span[2] for span in matcher._source_event_spans}
        self._post_bad_sources.intersection_update(retained_sources)
        if normal is not None:
            self._post_reason = 'ordinary_evidence_has_priority'
            return normal
        if event is not None and not self._post_canonical_valid:
            self._post_reason = 'unbound_public_canonical_snapshot'
            return None
        if self._protection_vetoes != vetoes:
            self._post_reason = 'ordinary_protection_rejection'
            return None
        if self._reason != 'no_qualified_continuous_proof' or generation != self._post_generation:
            self._post_reason = self._reason
            return None
        event_key = _identity(event['event_id'])
        if event_key in self._post_consumed:
            self._post_reason = 'post_event_already_applied'
            return None
        proof, reason = self._build_post(matcher, matched, before, event, float(now), prior)
        self._post_reason = reason
        if proof is not None:
            self._post = copy.deepcopy(proof)
            self._post_count += 1
            self._post_observation = {
                'matcher_id':id(getattr(matcher, 'inner', matcher)), 'result_id':id(matched),
                'before':copy.deepcopy(before), 'event_digest':_digest(event),
                'state_digest':_digest(self._state(matcher)), 'result_digest':_digest(vars(matched)),
                'owner_digest':_digest((self.expected_session, self.expected_seek)),
                'now':float(now), 'generation':self._post_generation, 'prior':prior}
        return None

    def post_proof(self):
        return copy.deepcopy(self._post)

    def validate_post(self, matcher, matched, before, event, now):
        """Recompute the fixed-end proof without writing any supplied object."""
        saved = self._post_observation
        try:
            now = float(now)
        except (TypeError, ValueError, OverflowError):
            return False
        if (saved is None or self._post is None or not isinstance(event, dict)
                or not math.isfinite(now) or now != saved['now']
                or saved['generation'] != self._post_generation
                or saved['matcher_id'] != id(getattr(matcher, 'inner', matcher))
                or saved['result_id'] != id(matched) or before != saved['before']
                or _digest((self.expected_session, self.expected_seek)) != saved['owner_digest']
                or not self._external_binding(event.get('event_id'), _native(event.get('event_id')))
                or _digest(event) != saved['event_digest']
                or _digest(self._state(matcher)) != saved['state_digest']
                or _digest(vars(matched)) != saved['result_digest']
                or _identity(event.get('event_id')) in self._post_consumed):
            return False
        proof, _ = self._build_post(matcher, matched, before, event, now, saved['prior'])
        return proof == self._post

    def mark_post_applied(self, proof, event):
        """Consume this observation after the caller's read-only validation."""
        saved = self._post_observation
        if (saved is None or self._post is None or proof != self._post
                or not isinstance(event, dict) or _digest(event) != saved['event_digest']
                or _digest((self.expected_session, self.expected_seek)) != saved['owner_digest']
                or not self._external_binding(event.get('event_id'), _native(event.get('event_id')))):
            raise ValueError('Post-recovery application does not match the authenticated observation')
        key = _identity(event.get('event_id'))
        if key in self._post_consumed:
            raise ValueError('Post-recovery event already applied')
        self._post_consumed.add(key)
        self._post_applied_count += 1
        self._post_last_application = {'event_id':copy.deepcopy(event['event_id']),
                                       'proof':copy.deepcopy(proof)}
        self._post = self._post_observation = None
        self._post_reason = 'applied_to_controller_copy'

    def diagnostics(self):
        value = super().diagnostics()
        value['post_recovery'] = {
            'mode':'observer_only', 'proof_count':self._post_count,
            'applied_count':self._post_applied_count, 'reason':self._post_reason,
            'last_proof':self.post_proof(),
            'last_application':copy.deepcopy(self._post_last_application),
            'trusted_context_count':len(self._post_trusted),
            'policy':asdict(self.post_policy)}
        return value
