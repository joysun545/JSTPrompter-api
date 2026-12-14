"""A separately authenticated visual line; legacy reading context stays frozen.

No method assigns a matcher, bridge, legacy cue or P2.6 controller field.  The
one legacy update happens in the caller before ``after``.  This channel may
present one adjacent line from a new receipt, retain that already presented
line, or follow a genuine legacy reading epoch reset back to its base.
"""
from __future__ import annotations

import copy
import hashlib
import json

from speech.presentation_evidence_v0438 import PresentationEvidenceLedger

PROTOCOL = "resume_presentation_v0438"


class ResumePresentationProjection:
    def __init__(self, active=True):
        self.enabled = bool(active)
        self.ledger = PresentationEvidenceLedger(active=active)
        self._visible = None
        self._epoch = None
        self._layout_key = None
        self._layout_hash = None
        self._session = None
        self._seek = None
        self._line_count = None
        self._lead = None
        self._release_pending = False
        self._frame = None
        self._pending_event = None
        self._failure = None
        self._stopped = False

    @property
    def active(self):
        """Configured channel switch; a failed ledger may still retain a view."""
        return self.enabled

    def _disable(self, reason):
        self._failure = str(reason)
        try:
            self.ledger.disable(reason)
        except Exception:
            self.ledger.active = False
            self.ledger._cycle = None
            self.ledger._sources.clear()
            self.ledger._facts.clear()
            self.ledger._offer = self.ledger._prepared = None

    def before(self, matcher, matched, event, bridge, *, now, rms, endpoint=False):
        if not self.enabled:
            return
        self._pending_event = ({key: copy.deepcopy(event.get(key)) for key in
                                ("event_id", "kind", "is_final", "text_mode")}
                               if isinstance(event, dict) else None)
        try:
            self.ledger.observe(matcher, matched, event, bridge,
                                now=now, rms=rms, endpoint=endpoint)
        except Exception:
            self._disable("fact_observation_failed")

    def _context(self, bridge):
        frame = bridge.last_reading_progress
        epoch = frame.get("epoch")
        values = str(bridge.progress_epoch_prefix).rsplit(":", 1)
        if (len(values) != 2 or not values[0] or not values[1].isdigit()
                or not isinstance(epoch, str)
                or not epoch.startswith(str(bridge.progress_epoch_prefix) + ":")):
            raise ValueError("unbound presentation epoch")
        lines = list(bridge.matcher.display_lines)
        layout_key = json.dumps(lines, ensure_ascii=False, separators=(",", ":"))
        layout_hash = hashlib.sha256(layout_key.encode("utf-8")).hexdigest()
        return frame, values[0], int(values[1]), lines, layout_key, layout_hash

    def _make_frame(self, bridge, base, *, action, changed=False, reset=False):
        progress = bridge.last_reading_progress
        proof = self._lead or {}
        return {"protocol": PROTOCOL, "enabled": self.enabled,
                "grant_enabled": bool(self.ledger.active and not self._stopped),
                "session_id": self._session, "seek_count": self._seek,
                "epoch": self._epoch, "line_count": self._line_count,
                "layout_key": self._layout_key, "layout_hash": self._layout_hash,
                "base_line_index": int(base), "visible_index": int(self._visible),
                "cursor": progress["cursor"], "reset": bool(reset),
                "action": str(action), "changed": bool(changed),
                "proof_id": proof.get("proof_id"),
                "event_id": copy.deepcopy(proof.get("event_id")),
                "failure": self._failure}

    def _hold_or_reset_after_failure(self, cue, bridge):
        """Do not turn a failed optional observer into a same-epoch rewind."""
        if self._frame is None:
            return None
        result = copy.deepcopy(self._frame)
        progress = bridge.last_reading_progress
        epoch = progress.get("epoch")
        base = int(cue.display_line_index)
        if epoch != self._epoch:
            if progress.get("reset") is not True:
                return result
            self._visible = base
            self._epoch = epoch
            self._lead = None
            self._release_pending = False
            result.update(epoch=epoch, visible_index=base, action="epoch_reset",
                          reset=True, changed=False, proof_id=None, event_id=None)
        else:
            previous = self._visible
            if base >= self._visible:
                self._visible = base
                self._lead = None
                self._release_pending = False
            result.update(visible_index=self._visible,
                          action="hold" if self._lead else "base",
                          reset=False, changed=self._visible != previous,
                          proof_id=(self._lead or {}).get("proof_id"),
                          event_id=copy.deepcopy((self._lead or {}).get("event_id")))
        result.update(base_line_index=base, cursor=progress["cursor"],
                      grant_enabled=False, failure=self._failure)
        self._frame = copy.deepcopy(result)
        return result

    def after(self, legacy_cue, bridge, *, now, rms, event=None, endpoint=False):
        if not self.enabled:
            return None
        # A trusted local snapshot makes even partial optional commits atomic;
        # no callback can require rerunning the legacy controller update.
        local = {k: copy.deepcopy(v) for k, v in self.__dict__.items() if k != "ledger"}
        try:
            ledger_saved = self.ledger.snapshot()
        except Exception:
            self._disable("snapshot_failed")
            return self._hold_or_reset_after_failure(legacy_cue, bridge)
        try:
            progress, sid, seek, lines, key, digest = self._context(bridge)
            base = int(legacy_cue.display_line_index)
            if not 0 <= base < len(lines):
                raise ValueError("base outside presentation layout")
            before_visible = self._visible
            old_epoch = self._epoch
            if self._visible is None:
                self._visible = base
                self._epoch = progress["epoch"]
            elif progress["epoch"] != self._epoch or key != self._layout_key:
                if progress.get("reset") is not True:
                    raise ValueError("changed presentation context without reading reset")
                self._visible = base
                self._epoch = progress["epoch"]
                self._lead = None
                self._release_pending = False
                self.ledger.reset("actual_reading_epoch_or_layout_reset")
            self._session, self._seek = sid, seek
            self._line_count, self._layout_key, self._layout_hash = len(lines), key, digest
            if self._visible >= len(lines):
                raise ValueError("visible outside presentation layout")
            epoch_reset = old_epoch is not None and old_epoch != self._epoch
            action = "epoch_reset" if epoch_reset else "base"
            release_only = self._release_pending
            self._release_pending = False

            # The original speech transition and resume confirmations have
            # already happened. This only records their result in new state.
            self.ledger.on_speech_transition(
                bridge.controller, legacy_cue.pause_transition, now)
            proof = None
            if self._lead is not None:
                if base >= self._visible:
                    self._visible = base
                    self._lead = None
                    action = "base_caught_up"
                else:
                    action = "hold"
            else:
                # A legacy-authorized advance retains every old exception.
                self._visible = max(self._visible, base)

            boundary = bool(endpoint or (isinstance(event, dict) and
                            (event.get("is_final") or event.get("kind") in ("endpoint", "stop"))))
            if (not self._stopped and self._lead is None and not epoch_reset
                    and not release_only and not boundary
                    and legacy_cue.transition_count_this_update == 0
                    and not legacy_cue.switched and not legacy_cue.trusted_match
                    and legacy_cue.reason not in ("post_switch_release", "catchup_interval_hold")
                    and self._visible == base):
                proof = self.ledger.qualify(
                    bridge.controller, bridge.reading_cursor, now,
                    legacy_cue.fresh_match, legacy_cue.speech_active,
                    bridge.last_input_confidence, bridge.last_input_evidence_chars,
                    original_trusted=legacy_cue.trusted_match)
                if proof is not None:
                    desired = base + 1
                    # The independent paint frame is only read, never changed.
                    if (progress.get("advanced") is not True or progress.get("fresh") is not True
                            or progress["cursor"] != bridge.reading_cursor
                            or progress["line_index"] < desired):
                        proof = None
                    elif not self.ledger.consume_presentation(
                            bridge.controller, proof, visible_index=desired):
                        raise RuntimeError("presentation receipt consumption refused")
                    else:
                        self._visible = desired
                        self._lead = copy.deepcopy(proof)
                        self._release_pending = True
                        action = "grant"
            self.ledger.retire_original(bridge.controller, legacy_cue, bridge.reading_cursor)
            if boundary and action not in ("epoch_reset", "base_caught_up"):
                action = "hold" if self._lead else "base"
            changed = before_visible is not None and self._visible != before_visible
            if changed and not epoch_reset and self._lead and self._visible - before_visible > 1:
                raise ValueError("presentation cannot skip ordinary rows")
            result = self._make_frame(bridge, base, action=action,
                                      changed=changed, reset=epoch_reset)
            self._frame = copy.deepcopy(result)
            return result
        except Exception:
            # Restore only new-layer state directly; the old bridge/cue are
            # untouched. A failed user-supplied restore hook cannot retain a
            # fictitious permission or consume count.
            self.__dict__.update(local)
            self.ledger.__dict__.clear()
            self.ledger.__dict__.update({k: (v if k == "_offer" else copy.deepcopy(v))
                                       for k, v in ledger_saved.items()})
            self._disable("projection_failed_closed")
            return self._hold_or_reset_after_failure(legacy_cue, bridge)

    def stop(self, bridge, reason="explicit_stop"):
        if not self.enabled:
            return None
        self._stopped = True
        try:
            self.ledger.reset(reason)
        except Exception:
            self._disable("stop_reset_failed")
        if self._frame is not None:
            result = copy.deepcopy(self._frame)
            result.update(action="stopped", changed=False, reset=False, grant_enabled=False)
            self._frame = copy.deepcopy(result)
            return result
        return None

    def diagnostics(self):
        try:
            ledger = self.ledger.diagnostics()
        except Exception:
            self._disable("diagnostics_failed")
            ledger = {"mode": "inactive", "reason": "diagnostics_failed"}
        return {"enabled": self.enabled, "grant_enabled": self.ledger.active and not self._stopped,
                "failure": self._failure, "visible_index": self._visible,
                "epoch": self._epoch, "frame": copy.deepcopy(self._frame),
                "ledger": ledger}
