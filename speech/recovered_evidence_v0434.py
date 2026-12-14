"""A single recovered ordinary boundary can expose its real connected support.

No matcher result, cursor, ASR text, path, color tracker or controller state is
assigned here.  Four previously committed exact letters, exactly two ordinary
substitutions and at least four new exact tail letters may make an accountable
controller input.  The historical controller retains all decisions.
"""
from __future__ import annotations

import copy
import json
import math
import unicodedata

from speech.alignment_v0423 import _alignment
from speech.reading_progress_v0423 import _LineMap

SOURCE = 'recovered_boundary_physical_span_v0434'


def native_window(value):
    if not isinstance(value, (tuple, list)) or not value or value[-1] != 'window':
        return None
    integer = lambda item: type(item) is int and item >= 0
    if len(value) == 5:
        if not isinstance(value[0], str) or not value[0]:
            return None
        value = value[1:]
    if len(value) == 4 and all(integer(item) for item in value[:3]):
        return tuple(value)
    if len(value) == 3 and value[0] == 'captured' and integer(value[1]):
        return tuple(value)
    return None


def identity(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def ordinary_positions(mapping):
    result = [False] * len(mapping.canonical)
    for start, end, r0, r1, text in mapping.groups:
        raw = mapping.raw[r0:r1]
        if (end-start == 1 and len(raw) == 1 and len(text) == 1
                and unicodedata.category(raw).startswith('L') and not text.isdigit()
                and unicodedata.normalize('NFKC', raw).lower() == text):
            result[start] = True
    return result


class RecoveredBoundaryEvidence:
    def __init__(self, matcher):
        self._script_ordinary = []
        for line in matcher.alignment_lines:
            self._script_ordinary.extend(ordinary_positions(_LineMap(line)))
        self._known = {}
        self._authorized = set()
        self._skip_finish = False
        self._seen_model = set()
        self._seen_public = set()
        self._scope = None
        self._latest = None
        self._anchor = self._pending = None
        self._applied = False
        self._count = 0
        self._last = None
        self._reason = 'initial'
        self._valid_update = False

    def reset(self, reason='explicit_reset', *, sources=False):
        self._anchor = self._pending = None
        self._applied = False
        self._reason = str(reason)
        self._valid_update = False
        if sources:
            self._known.clear()
            self._authorized.clear()
            self._latest = None
            self._scope = None
        # Never make a physically old event new by changing the reading epoch.

    def before(self, matcher, text, mode, event_id):
        return {'cursor': matcher.cursor, 'transcript': matcher.transcript,
                'raw': matcher.raw_transcript, 'path': list(matcher._path),
                'basis': id(matcher.inner), 'text': text, 'mode': mode,
                'event_id': copy.deepcopy(event_id)}

    def after(self, matcher, matched, before):
        key = native_window(before['event_id'])
        source = identity(before['event_id']) if key else None
        scope = key[:-2] if key else None
        appended = (isinstance(before['text'], str)
                    and matcher.raw_transcript == before['raw'] + before['text']
                    and matcher.transcript.startswith(before['transcript']))
        fresh = max(0, int(getattr(matcher, 'last_event_fresh_chars', 0)))
        duplicate = bool(key in self._seen_model and matcher.transcript == before['transcript']
                         and matcher.raw_transcript == before['raw'])
        valid = bool(before['mode'] == 'delta' and key and appended and fresh
                     and len(matcher.transcript)-len(before['transcript']) == fresh
                     and key not in self._seen_model
                     and getattr(matched, 'reason', '') != 'duplicate_event')
        if self._scope is not None and scope != self._scope:
            self.reset('source_generation_changed', sources=True)
        if not valid and not duplicate:
            self.reset('nonfresh_or_nonwindow_model_input', sources=True)
        if key:
            self._seen_model.add(key)
        if valid:
            self._scope = scope
            self._known[source] = (len(before['transcript']), len(matcher.transcript))
            retained = {item[2] for item in matcher._source_event_spans}
            self._known = {name: span for name, span in self._known.items() if name in retained}
            self._authorized.intersection_update(self._known)
        self._latest = {**before, 'key': key, 'source': source, 'scope': scope,
                        'valid': valid, 'duplicate': duplicate, 'matched': matched,
                        'after_transcript': matcher.transcript,
                        'after_raw': matcher.raw_transcript}

    def _physical_queries(self, matcher, queries):
        witnesses = set()
        for query in queries:
            if not 0 <= query < len(matcher.transcript):
                return None
            spans = [(lo, hi, source) for lo, hi, source in matcher._source_event_spans
                     if lo <= query < hi]
            if not spans:
                return None
            for lo, hi, source in spans:
                known = self._known.get(source)
                if (not 0 <= lo < hi <= len(matcher.transcript) or known is None
                        or source not in self._authorized
                        or not known[0] <= query < known[1]):
                    return None
                try:
                    parsed = native_window(json.loads(source))
                except (TypeError, ValueError):
                    return None
                if parsed is None or parsed[:-2] != self._scope:
                    return None
                witnesses.add(source)
        return witnesses

    def _witnesses(self, matcher, pairs):
        for query, target in pairs:
            if (not 0 <= query < len(matcher.transcript)
                    or not 0 <= target < len(matcher.script)
                    or matcher.transcript[query] != matcher.script[target]):
                return None
        return self._physical_queries(matcher, {query for query, _ in pairs})

    @staticmethod
    def _floor(matcher):
        return max(int(getattr(matcher, name, 0)) for name in
                   ('_evidence_floor', '_prefix_evidence_floor', '_context_evidence_floor'))

    @staticmethod
    def _ambiguous(matched):
        return (bool(getattr(matched, 'ambiguous', False))
                or 'ambiguous' in str(getattr(matched, 'candidate_rejection', ''))
                or 'ambiguous' in str(getattr(matched, 'recovery_reason', ''))
                or bool(getattr(matched, 'numeric_conflicts', [])))

    def _competing(self, matcher, query, target_start, target_end, row, support, cost):
        # Veto different sentence boundaries too, including an explanation
        # intersecting either outer edge. This search never creates a cursor.
        margin = len(query)-1
        lower = max(0, matcher.starts[max(0, row-2)]-margin)
        upper = min(len(matcher.script), matcher.ends[min(len(matcher.norm_lines)-1, row+2)]+margin)
        for other_cost, start, end, operations in _alignment(query, matcher.script[lower:upper]):
            start, end = start+lower, end+lower
            if (start == target_start and end == target_end) or other_cost > cost + 1e-8:
                continue
            real = sum(bool(op[4]) for op in operations)
            if real >= support and matcher._whole_numeric_span(matcher.script, start, end):
                return True
        return False

    def _proof(self, matcher, matched, controller, now):
        anchor, current = self._pending, self._latest
        if not anchor or not current:
            return None
        row = anchor['row']
        start, end = matcher.starts[row], matcher.ends[row]
        tail_start = anchor['cursor']+2
        tail = list(matcher._path)
        if (current['cursor'] != anchor['cursor'] or not matched.advanced
                or matched.cursor != matcher.cursor or matched.candidate_end != matcher.cursor
                or matcher.cursor != end or matched.candidate_start != tail_start
                or not 4 <= end-tail_start <= 8 or not tail
                or tail[0][2] != tail_start or tail[-1][3] != end
                or len(tail) != end-tail_start
                or any(not op[4] or op[1]-op[0] != 1 or op[3]-op[2] != 1 for op in tail)
                or any(left[1] != right[0] or left[3] != right[2]
                       for left, right in zip(tail, tail[1:]))
                or current['basis'] != anchor['basis']
                or current['scope'] != anchor['scope']
                or not matcher.raw_transcript.startswith(anchor['raw'])
                or not matcher.transcript.startswith(anchor['transcript'])
                or not math.isfinite(float(now)) or not 0 <= float(now)-anchor['now'] <= 1.8
                or self._ambiguous(matched)):
            return None
        q0, q1 = anchor['query_start'], len(matcher.transcript)
        t0, t1 = anchor['target_start'], end
        if (q0 < self._floor(matcher) or tail[0][0] != anchor['query_end']+2
                or tail[-1][1] != q1 or q1-q0 != t1-t0
                or controller.display_line != row):
            return None
        script = matcher.script[t0:t1]
        query = matcher.transcript[q0:q1]
        query_ordinary = ordinary_positions(_LineMap(matcher.raw_transcript))
        if (len(query_ordinary) != len(matcher.transcript)
                or not all(query_ordinary[q0:q1])
                or not all(self._script_ordinary[t0:t1])):
            return None
        # The only edits accepted by this first release are the two ordinary
        # substitutions immediately after the previously committed front.
        bad = (4, 5)
        if any((query[i] == script[i]) != (i not in bad) for i in range(len(query))):
            return None
        operations = [(q0+i, q0+i+1, t0+i, t0+i+1, i not in bad)
                      for i in range(len(query))]
        pairs = {(op[0], op[2]) for op in operations if op[4]}
        witnesses = self._witnesses(matcher, pairs)
        prior_witnesses = self._witnesses(matcher, set(anchor['pairs']))
        tail_witnesses = self._witnesses(matcher, {(op[0], op[2]) for op in tail})
        fresh_start = len(current['transcript'])
        if (self._physical_queries(matcher, range(q0, q1)) is None
                or witnesses is None or prior_witnesses is None or len(prior_witnesses) < 2
                or tail_witnesses is None or len(tail_witnesses) < 2
                or not tail[-1][0] >= fresh_start
                or current['source'] not in tail_witnesses
                or not any(lo <= tail[-1][0] < hi and source == current['source']
                           for lo, hi, source in matcher._source_event_spans)):
            return None
        real, cost = len(pairs), 2.0
        quality = 1-cost/max(len(query), t1-t0)
        if (real < controller.min_match_evidence or quality < controller.min_match_confidence
                or self._competing(matcher, query, t0, t1, row, real, cost)):
            return None
        return {'source': SOURCE, 'row': row, 'reading_cursor': end,
                'anchor_query_span': [anchor['query_start'], anchor['query_end']],
                'anchor_target_span': [anchor['target_start'], anchor['cursor']],
                'query_span': [q0, q1], 'target_span': [t0, t1],
                'operations': operations, 'support_positions': sorted(target for _, target in pairs),
                'exact_support': real, 'cost': cost, 'observed_span': max(len(query), t1-t0),
                'quality': quality, 'witness_ids': sorted(witnesses),
                'anchor_witness_ids': sorted(prior_witnesses),
                'event_identity': current['source'], 'capture_time_sec': float(now)}

    def prepare(self, matcher, matched, event, controller, bridge, now):
        self._applied = False
        self._valid_update = False
        self._skip_finish = False
        if not isinstance(event, dict):
            return None
        public = event.get('event_id')
        public_id = identity(public)
        current = self._latest
        key = native_window(public)
        ordinary = (controller.display_line < len(matcher.norm_lines)-1
                    and 8 <= len(matcher.norm_lines[controller.display_line]) <= 12
                    and len(matcher.norm_lines[controller.display_line+1]) > controller.short_line_chars)
        bound = (not isinstance(public, (list, tuple)) or len(public) != 5
                 or bridge.progress_epoch_prefix == str(public[0])+':'+str(public[1]))
        binding = (current is not None and matched is current['matched']
                   and key is not None and key == current['key']
                   and bound and event.get('kind') == 'window' and event.get('is_final') is not True
                   and event.get('text_mode', 'delta') == 'delta'
                   and event.get('asr_delta') == current['text']
                   and event.get('transcript') == current['after_raw'] == matcher.raw_transcript
                   and current['after_transcript'] == matcher.transcript)
        if binding and public_id in self._seen_public:
            self._skip_finish = True
            self._reason = 'duplicate_model_event'
            return None
        authenticated = bool(binding and current['valid'])
        if public is not None:
            self._seen_public.add(public_id)
        if not authenticated:
            self.reset('model_public_binding_failed', sources=True)
            return None
        # A source is loanable only after its real model delta has also been
        # authenticated by the public follow event. Mere matcher ingestion
        # cannot relabel an unacknowledged or foreign source as proof.
        self._authorized.add(current['source'])
        context = (ordinary and not bridge._following_local and bridge.rebase_count == 0
                   and controller.speech_active and not controller.resume_pending
                   and bridge._missing_atomic_number(matcher) is None)
        if not context:
            clear_sources = bool(bridge._following_local or bridge.rebase_count
                                 or controller.resume_pending)
            self.reset('unqualified_update_context', sources=clear_sources)
            return None
        self._valid_update = True
        proof = None
        if self._pending is not None:
            weak = (0 < float(getattr(matched, 'controller_confidence', 0))
                    and 0 < int(getattr(matched, 'controller_evidence_chars', 0)) < controller.min_match_evidence)
            if weak:
                proof = self._proof(matcher, matched, controller, now)
            self._pending = self._anchor = None
        elif (self._anchor is not None and not matched.advanced
              and current['cursor'] == self._anchor['cursor'] == matcher.cursor
              and current['transcript'] == self._anchor['transcript']
              and current['raw'] == self._anchor['raw']
              and current['basis'] == self._anchor['basis']
              and current['scope'] == self._anchor['scope']
              and not self._ambiguous(matched)):
            self._pending = copy.deepcopy(self._anchor)
            self._reason = 'awaiting_next_window_recovery'
        else:
            self._reason = 'no_qualified_recovered_boundary'
        return proof

    def finish(self, matcher, matched, controller, bridge, cue, now, proof=None):
        if proof is not None:
            forwarded = (bridge.last_input_advanced
                         and bridge.last_input_evidence_source == SOURCE
                         and bridge.last_input_evidence_chars == proof['exact_support'])
            if forwarded:
                self._applied = True
                self._count += 1
                self._last = {**copy.deepcopy(proof), 'controller_switched': bool(cue.switched),
                              'controller_reason': cue.reason,
                              'resulting_display_row': cue.display_line_index}
                self._reason = 'real_support_forwarded'
            else:
                self._reason = 'proof_not_forwarded_by_original_bridge'
            self._anchor = self._pending = None
            return
        if (bridge._following_local or bridge.rebase_count
                or not controller.speech_active or controller.resume_pending):
            self.reset('inactive_or_changed_reading_context', sources=True)
            return
        if self._skip_finish:
            return
        if not self._valid_update:
            self.reset('ineligible_current_row_context')
            return
        if not matched.advanced:
            return
        self._anchor = None
        row, cursor = controller.display_line, matcher.cursor
        if (not 0 < row < len(matcher.norm_lines)-1 or not 8 <= len(matcher.norm_lines[row]) <= 12
                or cursor != matcher.starts[row]+2 or cursor-4 < matcher.starts[row-1]
                or matched.candidate_end != cursor or self._ambiguous(matched)
                or getattr(matched, 'controller_evidence_chars', 0) < controller.min_match_evidence
                or getattr(matched, 'controller_confidence', 0) < controller.min_match_confidence):
            return
        tail = list(matcher._path[-4:])
        if (len(tail) != 4 or tail[-1][1] != len(matcher.transcript)
                or tail[0][2] != cursor-4 or tail[-1][3] != cursor
                or any(not op[4] or op[1]-op[0] != 1 or op[3]-op[2] != 1 for op in tail)
                or any(left[1] != right[0] or left[3] != right[2]
                       for left, right in zip(tail, tail[1:]))):
            return
        pairs = {(op[0], op[2]) for op in tail}
        witnesses = self._witnesses(matcher, pairs)
        q0, q1 = tail[0][0], tail[-1][1]
        query_ordinary = ordinary_positions(_LineMap(matcher.raw_transcript))
        if (witnesses is None or len(witnesses) < 2 or q0 < self._floor(matcher)
                or len(query_ordinary) != len(matcher.transcript)
                or not all(query_ordinary[q0:q1])
                or not all(self._script_ordinary[cursor-4:cursor])):
            return
        self._anchor = {'row': row, 'cursor': cursor, 'target_start': cursor-4,
                        'query_start': q0, 'query_end': q1, 'pairs': sorted(pairs),
                        'raw': matcher.raw_transcript, 'transcript': matcher.transcript,
                        'basis': id(matcher.inner), 'scope': self._scope, 'now': float(now)}

    def diagnostics(self):
        return {'applied': self._applied, 'applied_count': self._count,
                'last_application': copy.deepcopy(self._last)}
