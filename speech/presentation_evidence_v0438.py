"""Isolated post-resume row receipts; no matcher, paint or cue is assigned here.

The read row must have one current connected, edit-free near-end path.  Full
guide-to-read coverage is the union of exact accepted positions *within this
resume cycle*, since a later row-local commit may replace the older path.  The
two facts are deliberately separate; historical coverage is never reported as
the current matcher's evidence count or as fresh characters.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

from speech.protected_spans_v0435 import ProtectionMap
from speech.reading_progress_v0423 import _LineMap

SOURCE = "resume_presentation_proof_v0438"


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str).encode()).hexdigest()


def _native(value):
    # The accepted matcher serializes native source owners as JSON strings.
    # Decode that exact representation, then apply the same structural checks;
    # arbitrary textual labels and captured-event aliases are never witnesses.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    if any(type(v) is not int or v < 0 for v in value[:3]) or value[-1] != "window":
        return None
    return tuple(value)


class PresentationEvidenceLedger:
    """Bind real public/native windows, then qualify one unresolved boundary."""

    def __init__(self, active=True):
        self.active = bool(active)
        self._last_raw = self._last_canonical = ""
        self._binding = None
        self._scope = None
        self._offer = None
        self._cycle = None
        self._sources = {}
        self._facts = {}
        self._seen_native = set()
        self._seen_public = set()
        self._consumed = set()
        self._prepared = None
        self._reason = "initial"
        self._cycle_number = 0
        self._applied_count = 0
        self._last_application = None

    def reset(self, reason="explicit_reset"):
        self._cycle = None
        self._sources.clear()
        self._facts.clear()
        self._offer = self._prepared = None
        self._reason = str(reason)

    def disable(self, reason="failure_closed"):
        self.reset(reason)
        self.active = False

    def snapshot(self):
        # Offers hold live objects only for identity checks; never deepcopy
        # a bridge/matcher/controller graph as part of an isolated transaction.
        return {k: (v if k == "_offer" else copy.deepcopy(v))
                for k, v in self.__dict__.items()}

    def restore(self, state):
        self.__dict__.clear()
        self.__dict__.update({k: (v if k == "_offer" else copy.deepcopy(v))
                              for k, v in state.items()})

    def observe(self, matcher, matched, event, bridge, *, now, rms, endpoint=False):
        """Once per packet, before the original bridge/controller update."""
        self._offer = self._prepared = None
        if not self.active:
            self._reason = "inactive"
            return
        raw, canonical = str(matcher.raw_transcript), str(matcher.transcript)
        previous_raw, previous_canonical = self._last_raw, self._last_canonical
        self._last_raw, self._last_canonical = raw, canonical
        prefix = str(bridge.progress_epoch_prefix).rsplit(":", 1)
        if len(prefix) != 2 or not prefix[0] or not prefix[1].isdigit():
            self.reset("unbound_session")
            return
        binding = (prefix[0], int(prefix[1]))
        layout = _digest([matcher.alignment_lines, matcher.display_lines,
                          matcher.script, matcher.starts, matcher.ends])
        basis = (binding, id(matcher), id(matcher.inner), bridge.rebase_count,
                 bool(bridge._following_local), bool(bridge._epoch_rebased), layout)
        if self._binding is not None and basis != self._binding:
            self.reset("reading_basis_or_layout_changed")
        self._binding = basis
        event = event if isinstance(event, dict) else {}
        if (endpoint or event.get("is_final")
                or event.get("kind") in ("endpoint", "stop")):
            self.reset("endpoint_or_stop")
            self._scope = None
            return
        if bridge._following_local or bridge._epoch_rebased or bridge.rebase_count:
            self.reset("local_reading_or_rebase")
            return
        if (bridge._event_requires_context_reset or event.get("text_mode", "delta") != "delta"
                or not raw.startswith(previous_raw)
                or not canonical.startswith(previous_canonical)):
            self.reset("transcript_revision")
            return
        if not event:
            if raw != previous_raw or canonical != previous_canonical:
                self.reset("unobserved_model_input")
            return
        public = event.get("event_id")
        if (not isinstance(public, (tuple, list)) or len(public) != 5
                or tuple(public[:2]) != binding or _native(public[1:]) is None
                or event.get("kind") != "window"):
            self.reset("public_native_binding_failed")
            return
        key, public_key = tuple(public[1:]), tuple(public)
        if key in self._seen_native or public_key in self._seen_public:
            if raw != previous_raw or canonical != previous_canonical:
                self.reset("duplicate_window_changed_snapshot")
                return
            self._reason = "duplicate_physical_window"
            return
        self._seen_native.add(key)
        self._seen_public.add(public_key)
        delta = event.get("asr_delta")
        if (not isinstance(delta, str) or raw != previous_raw + delta
                or event.get("transcript") != raw
                or event.get("alignment_transcript") != canonical
                or _LineMap(raw).canonical != canonical):
            self.reset("snapshot_or_delta_binding_failed")
            return
        scope = key[:2]
        if self._scope is not None and scope != self._scope:
            self.reset("source_generation_changed")
        self._scope = scope
        fresh_count = int(getattr(matcher, "last_event_fresh_chars", 0))
        if (not delta or fresh_count <= 0
                or len(canonical) - len(previous_canonical) != fresh_count):
            self._reason = "empty_or_nonfresh_window"
            return
        q0, q1 = len(previous_canonical), len(canonical)
        owned = [(lo, hi, _native(owner)) for lo, hi, owner in matcher._source_event_spans]
        if not any(lo <= q0 and q1 <= hi and owner == key for lo, hi, owner in owned):
            self.reset("native_query_ownership_failed")
            return
        offer = {"matcher": matcher, "matched": matched, "bridge": bridge,
                 "now": float(now), "rms": rms, "binding": basis,
                 "public_id": list(public), "native_id": key, "scope": scope,
                 "query_span": [q0, q1], "raw": raw, "canonical": canonical,
                 "raw_hash": _digest(raw), "canonical_hash": _digest(canonical)}
        self._offer = offer
        if self._cycle is not None:
            self._integrate(offer)

    def on_speech_transition(self, controller, transition, now):
        """Observe the completed legacy update without assigning its state."""
        if not self.active:
            return
        if transition == "SPEECH->PAUSE":
            self.reset("speech_pause")
            return
        if transition == "PAUSE->SPEECH":
            offer = self._offer
            self.reset("speech_resumed")
            self._cycle_number += 1
            self._cycle = {"number": self._cycle_number,
                           "guide": controller.display_line,
                           "resume_event": controller.resume_events,
                           "floor": (offer["query_span"][0] if offer else len(self._last_canonical)),
                           "binding": self._binding, "scope": self._scope,
                           "started": float(now)}
            if offer is not None:
                self._offer = offer
                self._integrate(offer)

    def _integrate(self, offer):
        cycle = self._cycle
        if cycle is None or offer["binding"] != cycle["binding"]:
            return
        if cycle["scope"] is None:
            cycle["scope"] = offer["scope"]
        if cycle["scope"] != offer["scope"] or offer["query_span"][0] < cycle["floor"]:
            self.reset("resume_source_scope_mismatch")
            return
        key = offer["native_id"]
        self._sources[key] = {"query_span": list(offer["query_span"]),
                              "public_id": list(offer["public_id"]),
                              "raw_hash": offer["raw_hash"],
                              "canonical_hash": offer["canonical_hash"]}
        matcher, matched = offer["matcher"], offer["matched"]
        if (matched is None or not matched.advanced
                or matched.cursor != matcher.cursor
                or matched.candidate_end != matcher.cursor
                or self._ambiguous(matched)):
            return
        support, conflicts = matcher._supported(matcher._path)
        if conflicts:
            self.reset("numeric_or_path_conflict")
            return
        for q, t in support:
            if not (cycle["floor"] <= q < len(matcher.transcript)
                    and 0 <= t < matcher.cursor
                    and matcher.transcript[q] == matcher.script[t]):
                continue
            owners = [native for lo, hi, owner in matcher._source_event_spans
                      if lo <= q < hi and (native := _native(owner)) in self._sources]
            if len(set(owners)) != 1:
                continue
            owner = owners[0]
            span = self._sources[owner]["query_span"]
            if span[0] <= q < span[1]:
                self._facts.setdefault(t, set()).add((q, owner))

    @staticmethod
    def _ambiguous(matched):
        return bool(getattr(matched, "ambiguous", False)
                    or any("ambiguous" in str(getattr(matched, name, "")) for name in
                           ("recovery_reason", "candidate_rejection")))

    def qualify(self, controller, pos, now, fresh, speech_active, conf, evidence,
                *, original_trusted=False):
        self._prepared = None
        self._reason = "no_qualified_handoff"
        cycle, offer = self._cycle, self._offer
        if not self.active or original_trusted:
            self._reason = "inactive" if not self.active else "original_trust_has_priority"
            return None
        if (cycle is None or offer is None or not fresh or not speech_active
                or controller.resume_pending or controller.resume_confirmation_count < 2
                or controller.resume_events != cycle["resume_event"]
                or controller.display_line != cycle["guide"]
                or controller.state == "SHOW_NEXT"
                or (controller._cadence_until is not None and now < controller._cadence_until)
                or float(now) != offer["now"] or not math.isfinite(conf) or conf < .75
                or type(evidence) is not int or evidence < 4):
            return None
        matcher, matched, bridge = offer["matcher"], offer["matched"], offer["bridge"]
        if (self._binding != cycle["binding"] or offer["binding"] != cycle["binding"]
                or self._scope != cycle["scope"] or bridge._following_local
                or bridge._epoch_rebased or bridge.rebase_count
                or not bridge.last_input_advanced or bridge.reading_cursor != pos
                or matched is None or not matched.advanced or matched.cursor != pos
                or matcher.cursor != pos or matched.candidate_end != pos
                or self._ambiguous(matched) or offer["native_id"] in self._consumed
                or matcher.raw_transcript != offer["raw"] or matcher.transcript != offer["canonical"]):
            return None
        guide, row = cycle["guide"], cycle["guide"] + 1
        if row >= len(matcher.norm_lines):
            return None
        start, end = matcher.starts[row], matcher.ends[row]
        length = end - start
        if (not 5 <= length <= 12 or not start < pos <= end
                or (pos-start)/length < .80):
            return None
        ops = [tuple(op) for op in matcher._path if start <= op[2] < pos]
        if (not ops or ops[0][2] not in (start, start+1) or ops[-1][3] != pos
                or any(len(op) != 5 or not op[4] or op[1]-op[0] != 1
                       or op[3]-op[2] != 1 for op in ops)
                or any(a[1] != b[0] or a[3] != b[2] for a, b in zip(ops, ops[1:]))):
            return None
        row_pairs = [(op[0], op[2]) for op in ops]
        row_positions = {t for q, t in row_pairs}
        if (len(row_positions) < (4 if length <= 6 else 5)
                or any(q < cycle["floor"] or matcher.transcript[q] != matcher.script[t]
                       for q, t in row_pairs)):
            return None
        fresh_start, fresh_end = offer["query_span"]
        if not any(fresh_start <= q < fresh_end and t == pos-1 for q, t in row_pairs):
            return None
        t0 = matcher.starts[guide]
        whole = set(range(t0, pos))
        if not whole or not whole <= self._facts.keys():
            self._reason = "incomplete_guide_to_read_coverage"
            return None
        selected = {}
        for target in sorted(whole):
            records = self._facts[target]
            if len(records) != 1:
                self._reason = "nonunique_historical_target_pair"
                return None
            selected[target] = next(iter(records))
        ordered = [(target, *selected[target]) for target in sorted(selected)]
        if any(a[1] >= b[1] for a, b in zip(ordered, ordered[1:])):
            self._reason = "nonmonotone_historical_coverage"
            return None
        if any(selected[t][0] != q for q, t in row_pairs):
            return None
        witnesses = {selected[t][1] for t in row_positions}
        if len(witnesses) < 2:
            self._reason = "needs_two_read_row_physical_windows"
            return None
        q0, q1 = min(q for q, _ in selected.values()), max(q for q, _ in selected.values())+1
        target_map = ProtectionMap("".join(matcher.alignment_lines))
        query_map = ProtectionMap(matcher.raw_transcript)
        if (target_map.canonical != matcher.script or query_map.canonical != matcher.transcript
                or any(s.canonical_start < pos and s.canonical_end > t0 for s in target_map.spans)
                or any(s.canonical_start < q1 and s.canonical_end > q0 for s in query_map.spans)):
            self._reason = "protected_entity_or_map_veto"
            return None
        prefix = matcher.script[start:pos]
        if len(prefix) < 4 or matcher.script.find(prefix) != start or matcher.script.find(prefix, start+1) != -1:
            self._reason = "ambiguous_read_row_prefix"
            return None
        proof = {"source": SOURCE, "cycle": cycle["number"],
                 "resume_event": cycle["resume_event"], "guide": guide, "read_row": row,
                 "reading_cursor": pos, "event_id": list(offer["public_id"]),
                 "native_id": list(offer["native_id"]), "capture_time_sec": float(now),
                 "raw_hash": offer["raw_hash"], "canonical_hash": offer["canonical_hash"],
                 "layout_hash": cycle["binding"][-1], "query_floor": cycle["floor"],
                 "target_span": [t0, pos], "query_span": [q0, q1],
                 "historical_coverage_kind": "same_resume_accepted_position_union",
                 "historical_pairs": [[q, t, list(owner)] for t, q, owner in ordered],
                 "read_row_path_kind": "current_connected_edit_free",
                 "read_row_span": [ops[0][2], pos], "read_row_support": len(row_positions),
                 "read_row_positions": sorted(row_positions), "row_length": length,
                 "row_progress": (pos-start)/length, "confidence": conf,
                 "original_controller_evidence": evidence,
                 "read_row_witnesses": [list(k) for k in sorted(witnesses)]}
        proof["proof_id"] = _digest(proof)
        self._prepared = copy.deepcopy(proof)
        self._reason = "qualified_current_resume_boundary"
        return proof

    def consume_presentation(self, controller, proof, *, visible_index):
        """Consume a visual receipt, never a copied or synthetic legacy CueResult."""
        if (not self.active or not isinstance(proof, dict) or self._prepared != proof
                or self._offer is None or self._cycle is None
                or tuple(proof["native_id"]) in self._consumed
                or visible_index != proof["guide"] + 1
                or controller.display_line != proof["guide"]
                or controller.resume_pending or not controller.speech_active):
            return False
        saved = self.snapshot()
        try:
            self._consumed.add(tuple(proof["native_id"]))
            self._applied_count += 1
            self._last_application = copy.deepcopy(proof)
            self._last_application.update(
                resulting_visible_row=visible_index,
                original_controller_row=controller.display_line,
                presentation_only=True)
            self.reset("committed_presentation_only")
        except Exception:
            # Restore trusted local bytes directly, including partial counters.
            self.__dict__.clear()
            self.__dict__.update({k: (v if k == "_offer" else copy.deepcopy(v))
                                  for k, v in saved.items()})
            return False
        return True

    def retire_original(self, controller, cue, reading_cursor):
        """Retire evidence after the unchanged legacy path resolves its scope."""
        if self._cycle is None:
            return
        guide = self._cycle["guide"]
        if controller.display_line != guide:
            self.reset("original_boundary_already_resolved")
        elif not cue.speech_active:
            self.reset("inactive_speech")
        elif guide + 1 >= len(controller.ends) or reading_cursor > controller.ends[guide + 1]:
            self.reset("original_boundary_scope_escaped")

    def diagnostics(self):
        return {"mode": "active" if self.active else "inactive", "reason": self._reason,
                "applied_count": self._applied_count,
                "last_application": copy.deepcopy(self._last_application),
                "cycle": copy.deepcopy(self._cycle),
                "current_proof": copy.deepcopy(self._prepared)}
