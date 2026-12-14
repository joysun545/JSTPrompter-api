"""A physically sourced ordinary terminal letter may complete color alone.

V0432's accepted confidence-one branch keeps priority. The independent
fallback certifies four exact, consecutive, unprotected suffix characters;
it never assigns matcher results, reading cursors or controller evidence.
"""
from __future__ import annotations

import copy
import json
import math
import unicodedata

from speech.display_alignment_v0436 import DisplayLayout, DisplayMatcherView as _FrozenMatcher
from speech.display_alignment_v0438 import DisplayFollowRecoveryBridge as _FrozenBridge
from speech.cue_controller_v0423 import ShortEvidenceCueControllerV0423
from speech.protected_spans_v0435 import ProtectionMap
from speech.reading_progress_v0423 import _event_identity

SOURCE = 'ordinary_terminal_exact_suffix_v0439'
ANCHOR = 4
MAX_CONTEXT_AGE = 3.0


def _native(value, kind=None):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if (not isinstance(value, (tuple, list)) or len(value) != 4
            or any(type(n) is not int or n < 0 for n in value[:3])
            or value[3] not in ('window', 'endpoint')
            or kind is not None and value[3] != kind):
        return None
    return tuple(value)


def _public(value, prefix, kind):
    parts = str(prefix).rsplit(':', 1)
    if (len(parts) != 2 or not parts[0] or not parts[1].isdigit()
            or not isinstance(value, (tuple, list)) or len(value) != 5
            or value[0] != parts[0] or type(value[1]) is not int
            or value[1] != int(parts[1])):
        return None
    return _native(value[1:], kind)


class DisplayMatcherView(_FrozenMatcher):
    def __init__(self, *args, terminal_paint_active=True, **kwargs):
        self._terminal_color_active_v0439 = bool(terminal_paint_active)
        self._terminal_color_proof_v0439 = None
        self._terminal_color_failure_v0439 = None
        super().__init__(*args, **kwargs)

    def seek(self, index):
        self._terminal_color_proof_v0439 = None
        return super().seek(index)

    def _ordinary_terminal_proof_v0439(self, result, text, mode, event_id, before, raw_before):
        native = _native(event_id, 'endpoint')
        total, query_end = len(self.script), len(self.transcript)
        confidence = float(result.confidence or 0)
        if (native is None or mode != 'delta' or before != total-1
                or total < ANCHOR or query_end < ANCHOR
                or not result.advanced or result.cursor != total
                or result.candidate_end != total or result.candidate_rejection
                or not math.isfinite(confidence) or not 0 <= confidence <= 1
                or any(word in str(getattr(result, key, '')).lower()
                       for key in ('reason', 'recovery_reason', 'recovery_mode')
                       for word in ('ambiguous', 'awaiting', 'deferred'))
                or self.last_event_mode != 'delta' or self.last_event_fresh_chars != 1
                or not isinstance(text, str) or len(text) != 1
                or self.raw_transcript != raw_before + text):
            return None
        groups = [g for g in self.layout.groups if g[0] == total-1 and g[1] == total and g[4]]
        if len(groups) != 1:
            return None
        _, _, lo, hi, _ = groups[0]
        glyph = ''.join(self.alignment_lines)[lo:hi]
        if (len(glyph) != 1 or text != glyph or not unicodedata.category(glyph).startswith('L')
                or unicodedata.normalize('NFKC', glyph).lower() != self.script[-1:]
                or any(c0 <= total-1 < c1 for c0, c1, *_ in self.layout.numeric_groups)
                or total-ANCHOR < self.layout.starts[-1]):
            return None
        # Inspect consecutive path operations, not an unordered support union.
        q, t, suffix = query_end, total, []
        for q0, q1, t0, t1, exact in reversed(self._path):
            if not (exact and q1 == q and t1 == t and q1-q0 == t1-t0 == 1):
                break
            suffix.append((q0, q1, t0, t1, True))
            q, t = q0, t0
            if len(suffix) == ANCHOR:
                break
        if len(suffix) != ANCHOR:
            return None
        suffix.reverse()
        target = self.script[-ANCHOR:]
        if (self.transcript[-ANCHOR:] != target
                or sum(self.script.startswith(target, index)
                       for index in range(len(self.script))) != 1):
            return None
        query_map, target_map = ProtectionMap(self.raw_transcript), ProtectionMap(''.join(self.alignment_lines))
        if (query_map.canonical != self.transcript or target_map.canonical != self.script
                or query_map.positions.intersection(range(q, query_end))
                or target_map.positions.intersection(range(t, total))
                or target_map.veto(query_map, suffix)):
            return None
        support, conflicts = self._supported(self._path)
        if conflicts or getattr(result, 'numeric_conflicts', []):
            return None
        owners = []
        for q0, q1, t0, t1, _ in suffix:
            if (q0, t0) not in support:
                return None
            # Raw/canonical compatibility expansions cannot certify a suffix.
            for mapping, position in ((query_map.mapping, q0), (target_map.mapping, t0)):
                atoms = [g for g in mapping.groups if g[0] <= position < g[1]]
                if len(atoms) != 1 or atoms[0][1]-atoms[0][0] != 1 or atoms[0][3]-atoms[0][2] != 1:
                    return None
            raw_q = next(g for g in query_map.mapping.groups if g[0] == q0)
            raw_t = next(g for g in target_map.mapping.groups if g[0] == t0)
            if query_map.raw[raw_q[2]:raw_q[3]] != target_map.raw[raw_t[2]:raw_t[3]]:
                return None
            candidates = [_native(owner) for low, high, owner in self._source_event_spans
                          if low <= q0 and q1 <= high]
            if len(candidates) != 1 or candidates[0] is None:
                return None
            owner = candidates[0]
            if t1 == total:
                if owner != native:
                    return None
            elif owner[3] != 'window' or owner[:2] != native[:2] or owner[2] >= native[2]:
                return None
            owners.append(owner)
        return {'matched': result, 'before': before, 'raw_before': raw_before,
                'raw_after': self.raw_transcript, 'canonical_after': self.transcript,
                'delta': text, 'native': native, 'source': SOURCE,
                'query_span': (q, query_end), 'target_span': (t, total),
                'anchor': target, 'owners': tuple(owners)}

    def add_event(self, text, mode='delta', event_id=None):
        self._terminal_color_proof_v0439 = None
        before, raw_before = self.cursor, self.raw_transcript
        result = super().add_event(text, mode=mode, event_id=event_id)
        if (not self._terminal_color_active_v0439 or self._terminal_color_failure_v0439
                or self._terminal_paint_proof is not None):
            return result
        try:
            self._terminal_color_proof_v0439 = self._ordinary_terminal_proof_v0439(
                result, text, mode, event_id, before, raw_before)
        except Exception:
            self._terminal_color_failure_v0439 = 'proof_failed'
            self._terminal_color_proof_v0439 = None
        return result


class DisplayFollowRecoveryBridge(_FrozenBridge):
    def __init__(self, *args, terminal_paint_active=True, **kwargs):
        self._terminal_color_active_v0439 = bool(terminal_paint_active)
        self._terminal_color_context_v0439 = None
        self._terminal_color_time_v0439 = None
        self._terminal_color_applied_v0439 = 0
        self._terminal_color_last_v0439 = None
        self._terminal_color_failure_v0439 = None
        self._terminal_color_reason_v0439 = 'initial'
        super().__init__(*args, **kwargs)

    def _publish_terminal_color_v0439(self, tracker, completed):
        tracker.cursor = tracker.committed_cursor = completed['cursor']
        tracker._prefix_row = tracker._row_for(completed['cursor'])
        self.reading_progress_tracker.last_frame = dict(completed)
        self.last_reading_progress = completed

    def _complete_terminal_paint(self, matched, event, cue, prior, unique):
        # Accepted V0432 behavior stays intact, including its short suffixes.
        super()._complete_terminal_paint(matched, event, cue, prior, unique)
        total, last = len(self.matcher.script), len(self.lines)-1
        proof = self.matcher._terminal_color_proof_v0439
        try:
            if (not self._terminal_color_active_v0439 or self._terminal_color_failure_v0439
                    or self.matcher._terminal_color_failure_v0439
                    or self.last_reading_progress.get('cursor') == total):
                return
            context = self._terminal_color_context_v0439
            native = _public(event.get('event_id'), self.progress_epoch_prefix, 'endpoint')
            now = self._terminal_color_time_v0439
            if (not unique or proof is None or context is None or native is None
                    or event.get('kind') != 'endpoint' or event.get('is_final') is not True
                    or event.get('text_mode', 'delta') != 'delta'
                    or native != proof['native'] or native[:2] != context['native'][:2]
                    or native[2] <= context['native'][2]
                    or not isinstance(now, (int, float)) or not math.isfinite(now)
                    or not 0 <= now-context['time'] <= MAX_CONTEXT_AGE
                    or not self._context_matches(self._terminal_paint_context, prior)
                    or not self._context_matches(self._terminal_paint_context, self.last_reading_progress)
                    or context['epoch'] != prior['epoch'] or context['basis'] != id(self.matcher.inner)
                    or context['layout'] != tuple(self.lines)
                    or proof['before'] != total-1 or proof['matched'] is not matched
                    or proof['raw_before'] != context['raw']
                    or self._terminal_paint_context['raw'] != context['raw']
                    or event.get('asr_delta') != proof['delta']
                    or event.get('transcript') != proof['raw_after']
                    or event.get('alignment_transcript') != proof['canonical_after']
                    or self.matcher.raw_transcript != proof['raw_after']
                    or self.matcher.transcript != proof['canonical_after']
                    or cue.display_line_index != last or cue.switched
                    or cue.transition_count_this_update != 0
                    or self.reading_cursor != total or self.matcher.cursor != total
                    or self._missing_atomic_number(self.matcher)):
                self._terminal_color_reason_v0439 = 'unqualified_terminal_context'
                return
            tracker = self.reading_progress_tracker.tracker
            frame = self.last_reading_progress
            completed = {**frame, 'cursor': total, 'line_index': last,
                         'raw_char_count': len(self.lines[last]), 'raw_line_length': len(self.lines[last]),
                         'advanced': True, 'fresh': True, 'reset': False, 'source': 'committed'}
            receipt = {'source': SOURCE, 'event_id': list(event['event_id']),
                       'capture_time_sec': float(now), 'epoch': frame['epoch'],
                       'anchor': proof['anchor'], 'query_span': list(proof['query_span']),
                       'target_span': list(proof['target_span']), 'owners': [list(x) for x in proof['owners']],
                       'before': total-1, 'after': total, 'display_line_index': last,
                       'matcher_confidence_unchanged': float(matched.confidence)}
            # Keep exact prior objects: already acknowledged frames stay immutable.
            saved = ({key: tracker.__dict__[key] for key in ('cursor', 'committed_cursor', '_prefix_row')},
                     self.reading_progress_tracker.last_frame, frame)
            private = {key: self.__dict__[key] for key in (
                '_terminal_color_applied_v0439', '_terminal_color_last_v0439', '_terminal_color_reason_v0439')}
            try:
                self._publish_terminal_color_v0439(tracker, completed)
                self._terminal_color_applied_v0439 += 1
                self._terminal_color_last_v0439 = receipt
                self._terminal_color_reason_v0439 = 'verified_terminal_color'
            except Exception:
                tracker.__dict__.update(saved[0])
                self.reading_progress_tracker.__dict__['last_frame'] = saved[1]
                self.__dict__['last_reading_progress'] = saved[2]
                self.__dict__.update(private)
                raise
        except Exception:
            self._terminal_color_failure_v0439 = 'completion_failed'
            self._terminal_color_reason_v0439 = 'failure_closed'
        finally:
            self.matcher._terminal_color_proof_v0439 = None
            self._terminal_color_context_v0439 = None

    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        self._terminal_color_time_v0439 = now
        cue = super().update(matched, now, rms, inference_event, endpoint)
        event = inference_event if isinstance(inference_event, dict) else {}
        if endpoint or event.get('is_final') or event.get('kind') in ('endpoint', 'stop'):
            self._terminal_color_context_v0439 = None
            self.matcher._terminal_color_proof_v0439 = None
            return cue
        try:
            context, frame = self._terminal_paint_context, self.last_reading_progress
            native = _public(event.get('event_id'), self.progress_epoch_prefix, 'window')
            if (self._terminal_color_active_v0439 and not self._terminal_color_failure_v0439
                    and native is not None and event.get('kind') == 'window'
                    and event.get('text_mode', 'delta') == 'delta'
                    and frame.get('fresh') and frame.get('advanced') and not frame.get('reset')
                    and frame.get('source') == 'committed' and self._context_matches(context, frame)
                    and event.get('transcript') == self.matcher.raw_transcript
                    and event.get('alignment_transcript') == self.matcher.transcript
                    and isinstance(now, (int, float)) and math.isfinite(now)):
                self._terminal_color_context_v0439 = {
                    'native': native, 'time': float(now), 'epoch': frame['epoch'],
                    'basis': id(self.matcher.inner), 'raw': self.matcher.raw_transcript,
                    'layout': tuple(self.lines)}
            elif (self._terminal_color_context_v0439 and (
                    not self._context_matches(context, frame)
                    or self.matcher.raw_transcript != self._terminal_color_context_v0439['raw']
                    or event.get('text_mode') == 'tail_revision')):
                self._terminal_color_context_v0439 = None
        except Exception:
            self._terminal_color_context_v0439 = None
            self._terminal_color_failure_v0439 = 'context_failed'
        return cue

    def stop_presentation(self, reason='explicit_stop'):
        self._terminal_color_context_v0439 = None
        self.matcher._terminal_color_proof_v0439 = None
        return super().stop_presentation(reason)

    def diagnostics(self):
        original = super().diagnostics()
        return {**original, 'terminal_paint_v0439': {
            'enabled': self._terminal_color_active_v0439,
            'applied_count': self._terminal_color_applied_v0439,
            'last_application': copy.deepcopy(self._terminal_color_last_v0439),
            'reason': self._terminal_color_reason_v0439,
            'failure': self._terminal_color_failure_v0439 or self.matcher._terminal_color_failure_v0439}}


def make_display_core(alignment_lines, display_lines, start_index=0,
                      progress_epoch_prefix='reading', *, continuous_active=True,
                      ledger_factory=None, post_recovery_active=True,
                      presentation_active=True, terminal_paint_active=True):
    layout = DisplayLayout(alignment_lines, display_lines)
    matcher = DisplayMatcherView(alignment_lines, display_lines, layout=layout,
                                 post_recovery_active=post_recovery_active,
                                 terminal_paint_active=terminal_paint_active)
    matcher.seek(start_index)
    controller = ShortEvidenceCueControllerV0423(display_lines, catchup_interval_sec=.60)
    controller.norm_lines = list(matcher.norm_lines)
    controller.starts, controller.ends = list(matcher.starts), list(matcher.ends)
    controller.total_chars = len(matcher.script)
    controller.display_line, controller.last_cursor = start_index, matcher.cursor
    bridge = DisplayFollowRecoveryBridge(display_lines, matcher, controller,
        progress_epoch_prefix=progress_epoch_prefix, presentation_active=presentation_active,
        terminal_paint_active=terminal_paint_active)
    matcher._continuous_bridge = bridge
    values = str(progress_epoch_prefix).rsplit(':', 1)
    if len(values) == 2 and values[0] and values[1].isdigit():
        matcher.bind_continuous(values[0], int(values[1]), active=continuous_active,
                                ledger_factory=ledger_factory)
    return matcher, controller, bridge
