"""Post-bridge presentation receipts over a byte-frozen V0436 reading core.

The original CueResult is returned unchanged. Presentation has a separate
wire field and never becomes the matcher's visible reread baseline.
"""
from __future__ import annotations

import copy
import hashlib
import json

from speech.display_alignment_v0436 import (
    DisplayLayout, DisplayMatcherView,
    DisplayFollowRecoveryBridge as _FrozenBridge,
)
from speech.cue_controller_v0423 import ShortEvidenceCueControllerV0423
from speech.presentation_projection_v0438 import ResumePresentationProjection, PROTOCOL


class DisplayFollowRecoveryBridge(_FrozenBridge):
    def __init__(self, *args, presentation_active=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.presentation_projection = ResumePresentationProjection(active=presentation_active)
        self.last_presentation = None
        self._presentation_requested = bool(presentation_active)
        self._presentation_failure = None
        self._presentation_stopped = False

    def _disable_presentation(self, reason):
        self._presentation_failure = str(reason)
        # These are exclusively new-layer fields. A failed optional method is
        # never allowed to suppress or replay an old bridge/controller update.
        obj = self.presentation_projection
        try:
            obj._disable(reason)
        except Exception:
            try:
                obj.ledger.active = False
            except Exception:
                pass

    def _presentation_snapshot(self):
        obj = self.presentation_projection
        ledger = obj.ledger
        # A publication rejection must also undo an otherwise successful
        # private receipt consumption. Keep live offer references read-only;
        # all mutable new permission/view data is copied independently.
        local = {key: copy.deepcopy(value) for key, value in vars(obj).items()
                 if key != 'ledger'}
        facts = {key: (value if key == '_offer' else copy.deepcopy(value))
                 for key, value in vars(ledger).items()}
        return obj, ledger, local, facts

    def _restore_presentation(self, saved):
        obj, ledger, local, facts = saved
        obj.__dict__.clear()
        obj.__dict__.update(copy.deepcopy(local))
        obj.ledger = ledger
        ledger.__dict__.clear()
        ledger.__dict__.update({key: (value if key == '_offer' else copy.deepcopy(value))
                                for key, value in facts.items()})
        self.presentation_projection = obj

    def _context(self):
        progress = self.last_reading_progress
        parts = str(self.progress_epoch_prefix).rsplit(':', 1)
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
            raise ValueError('unbound presentation session')
        lines = list(self.matcher.display_lines)
        key = json.dumps(lines, ensure_ascii=False, separators=(',', ':'))
        return progress, parts[0], int(parts[1]), lines, key, hashlib.sha256(key.encode()).hexdigest()

    def _fallback(self, cue=None, *, stopped=False):
        if not self._presentation_requested:
            return None
        progress, sid, seek, lines, key, digest = self._context()
        base = int(cue.display_line_index if cue is not None else self.controller.display_line)
        previous = self.last_presentation
        visible, proof, identity, action, reset = base, None, None, 'base', False
        if previous is not None:
            if previous['epoch'] == progress['epoch'] and previous['layout_key'] == key:
                if previous['visible_index'] > base:
                    visible = previous['visible_index']
                    proof, identity, action = previous.get('proof_id'), previous.get('event_id'), 'hold'
                elif previous['visible_index'] == base and previous.get('proof_id'):
                    action = 'base_caught_up'
            elif progress.get('reset') is True:
                reset, action = True, 'epoch_reset'
            else:
                # An invalid core reading epoch is not repaired by this layer.
                return None
        return {'protocol': PROTOCOL, 'enabled': True, 'grant_enabled': False,
                'session_id': sid, 'seek_count': seek, 'epoch': progress['epoch'],
                'line_count': len(lines), 'layout_key': key, 'layout_hash': digest,
                'base_line_index': base, 'visible_index': visible,
                'cursor': progress['cursor'], 'reset': False if stopped else reset,
                'action': 'stopped' if stopped else action,
                'changed': False if stopped else bool(previous and visible != previous['visible_index']),
                'proof_id': proof, 'event_id': copy.deepcopy(identity),
                'failure': self._presentation_failure}

    def _validate(self, frame, cue, event, endpoint, *, now):
        progress, sid, seek, lines, key, digest = self._context()
        base = cue.display_line_index
        if (not isinstance(frame, dict) or frame.get('protocol') != PROTOCOL
                or frame.get('session_id') != sid or frame.get('seek_count') != seek
                or frame.get('epoch') != progress['epoch'] or frame.get('cursor') != progress['cursor']
                or frame.get('line_count') != len(lines) or frame.get('layout_key') != key
                or frame.get('layout_hash') != digest or frame.get('base_line_index') != base
                or frame.get('enabled') is not True
                or type(frame.get('grant_enabled')) is not bool
                or type(frame.get('changed')) is not bool
                or type(frame.get('visible_index')) is not int
                or not base <= frame['visible_index'] <= min(len(lines)-1, base+1)
                or type(frame.get('reset')) is not bool):
            return False
        previous = self.last_presentation
        action, visible = frame.get('action'), frame['visible_index']
        same = bool(previous and previous['epoch'] == frame['epoch'])
        if same and visible < previous['visible_index']:
            return False
        if action == 'grant':
            identity = frame.get('event_id')
            ledger = self.presentation_projection.ledger
            application = getattr(ledger, '_last_application', None)
            proof_id = frame.get('proof_id')
            consumed = bool(isinstance(application, dict) and isinstance(identity, list)
                and len(identity) == 5 and isinstance(proof_id, str) and len(proof_id) == 64
                and all(char in '0123456789abcdef' for char in proof_id)
                and application.get('proof_id') == proof_id
                and application.get('event_id') == identity
                and application.get('native_id') == identity[1:]
                and tuple(identity[1:]) in ledger._consumed
                and application.get('source') == 'resume_presentation_proof_v0438'
                and application.get('presentation_only') is True
                and application.get('guide') == application.get('original_controller_row') == base
                and application.get('read_row') == application.get('resulting_visible_row') == visible
                and application.get('reading_cursor') == self.reading_cursor
                and application.get('capture_time_sec') == float(now))
            return bool(not endpoint and isinstance(event, dict)
                and event.get('kind') == 'window' and not event.get('is_final')
                and identity == event.get('event_id')
                and frame.get('grant_enabled') is True and consumed
                and visible == base+1 and (previous is None or previous['visible_index'] == base)
                and not frame['reset'] and cue.fresh_match and cue.speech_active
                and not cue.resume_guard and not cue.trusted_match and not cue.switched
                and cue.transition_count_this_update == 0
                and progress.get('fresh') and progress.get('advanced')
                and progress['cursor'] == self.reading_cursor
                and progress['line_index'] >= visible)
        if action == 'hold':
            return bool(same and not frame['reset'] and visible == previous['visible_index']
                and visible == base+1 and frame.get('proof_id') == previous.get('proof_id')
                and frame.get('event_id') == previous.get('event_id'))
        if action == 'epoch_reset':
            return bool(previous and not same and progress.get('reset') is True
                        and frame['reset'] and visible == base)
        if action == 'base_caught_up':
            return bool(same and not frame['reset'] and visible == base
                        and base >= previous['visible_index'])
        if action == 'base':
            return bool(not frame['reset'] and visible == base
                        and (previous is None or same and base >= previous['visible_index']))
        return False

    def update(self, matched, now, rms, inference_event=None, endpoint=False):
        if self._presentation_requested and not self._presentation_failure:
            try:
                self.presentation_projection.before(
                    self.matcher, matched, inference_event, self,
                    now=now, rms=rms, endpoint=endpoint)
            except Exception:
                self._disable_presentation('before_failed')
        # Every old recovery, color, atomic-quantity and controller operation
        # completes before the optional visual channel sees its output.
        cue = super().update(matched, now, rms, inference_event, endpoint)
        if not self._presentation_requested:
            return cue
        frame = None
        if not self._presentation_failure:
            saved = None
            try:
                saved = self._presentation_snapshot()
                frame = self.presentation_projection.after(
                    cue, self, now=now, rms=rms, event=inference_event, endpoint=endpoint)
                if not self._validate(frame, cue, inference_event, endpoint, now=now):
                    raise ValueError('invalid presentation frame')
            except Exception:
                if saved is not None:
                    # Restore new state without invoking an optional callback
                    # or executing another historical controller update.
                    self._restore_presentation(saved)
                self._disable_presentation('after_failed')
                frame = None
        if frame is None:
            frame = self._fallback(cue)
        self.last_presentation = copy.deepcopy(frame)
        return cue

    def stop_presentation(self, reason='explicit_stop'):
        if not self._presentation_requested:
            return None
        self._presentation_stopped = True
        try:
            self.presentation_projection.stop(self, reason=reason)
        except Exception:
            self._disable_presentation('stop_failed')
        self.last_presentation = copy.deepcopy(self._fallback(stopped=True))
        return copy.deepcopy(self.last_presentation)

    def diagnostics(self):
        original = super().diagnostics()
        try:
            new = self.presentation_projection.diagnostics()
        except Exception:
            self._disable_presentation('diagnostics_failed')
            new = {'enabled': self._presentation_requested, 'grant_enabled': False,
                   'failure': self._presentation_failure}
        return {**original, 'presentation_projection': new}


def make_display_core(alignment_lines, display_lines, start_index=0,
                      progress_epoch_prefix='reading', *, continuous_active=True,
                      ledger_factory=None, post_recovery_active=True,
                      presentation_active=True):
    layout = DisplayLayout(alignment_lines, display_lines)
    matcher = DisplayMatcherView(alignment_lines, display_lines, layout=layout,
                                 post_recovery_active=post_recovery_active)
    matcher.seek(start_index)
    controller = ShortEvidenceCueControllerV0423(display_lines, catchup_interval_sec=.60)
    controller.norm_lines = list(matcher.norm_lines)
    controller.starts, controller.ends = list(matcher.starts), list(matcher.ends)
    controller.total_chars = len(matcher.script)
    controller.display_line, controller.last_cursor = start_index, matcher.cursor
    bridge = DisplayFollowRecoveryBridge(
        display_lines, matcher, controller, progress_epoch_prefix=progress_epoch_prefix,
        presentation_active=presentation_active)
    matcher._continuous_bridge = bridge
    values = str(progress_epoch_prefix).rsplit(':', 1)
    if len(values) == 2 and values[0] and values[1].isdigit():
        matcher.bind_continuous(values[0], int(values[1]), active=continuous_active,
                                ledger_factory=ledger_factory)
    return matcher, controller, bridge
