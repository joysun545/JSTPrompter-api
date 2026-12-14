"""V0.4.2.3 committed-position and anchored boundary repair around the preserved V2.1 exact matcher.

Recognition text is never corrected from the script.  Recovery aligns a fresh
ASR suffix to at most the current and next two rows.  Only actual character
matches on a connected, committed alignment path count as controller evidence.
"""
from __future__ import annotations

import re
import json
import math

from speech.alignment_v0411 import WebTextAlignmentV0411, normalize_alignment


_NUMBER = re.compile(r"负?[0-9]+(?:点[0-9]+)?")


def _tokens(text):
    result = {}
    for match in _NUMBER.finditer(text):
        for position in range(match.start(), match.end()):
            result[position] = match.group()
    return result


def _alignment(query, target):
    """Consume the entire query, allowing a free target prefix; retain paths."""
    n, m = len(query), len(target)
    costs = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[""] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        costs[i][0], back[i][0] = i * 0.85, "i"
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            same = query[i - 1] == target[j - 1]
            substitution = 0.0 if same else (2.4 if query[i - 1].isdigit() and target[j - 1].isdigit() else 1.0)
            options = ((costs[i - 1][j - 1] + substitution, "=" if same else "s"),
                       (costs[i - 1][j] + 0.85, "i"),
                       (costs[i][j - 1] + 0.85, "d"))
            costs[i][j], back[i][j] = min(options, key=lambda item: item[0])
    paths = []
    for end in range(1, m + 1):
        i, j, operations = n, end, []
        while i:
            operation = back[i][j]
            if operation in ("=", "s"):
                operations.append((i - 1, i, j - 1, j, operation == "="))
                i, j = i - 1, j - 1
            elif operation == "i":
                operations.append((i - 1, i, j, j, False))
                i -= 1
            elif operation == "d":
                operations.append((i, i, j - 1, j, False))
                j -= 1
            else:
                break
        paths.append((costs[n][end], j, end, list(reversed(operations))))
    return paths


class WebTextAlignmentV0423(WebTextAlignmentV0411):
    """Exact-first matcher with local edit recovery and accountable evidence."""

    def __init__(self, lines, **kwargs):
        self._source_event_spans = []
        self._source_event_sequence = 0
        self.last_primary_proposal = None
        super().__init__(lines, **kwargs)
        self._path = []
        self._pending_recovery = None
        self._evidence_floor = 0
        self.last_recovery_diagnostics = {}

    def seek(self, index):
        super().seek(index)
        self._source_event_spans = []
        self._source_event_sequence = 0
        self.last_primary_proposal = None
        self._path = []
        self._pending_recovery = None
        self._evidence_floor = 0
        self.last_recovery_diagnostics = {}

    def endpoint_boundary(self):
        """End an evidence segment without changing raw text or script position."""
        self._path = []
        self._pending_recovery = None
        self._evidence_floor = len(self.transcript)
        self._source_event_spans = []

    def _record_physical_event(self, old_text, event_id):
        if old_text and not self.transcript.startswith(old_text):
            self._source_event_spans = []
        fresh = self.last_event_fresh_chars
        if fresh <= 0:
            return
        self._source_event_sequence += 1
        identity = (event_id if event_id is not None else
                    ("local_model_event", self._source_event_sequence))
        identity = json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str)
        self._source_event_spans.append((max(0, len(self.transcript) - fresh), len(self.transcript), identity))
        floor = max(self._evidence_floor, len(self.transcript) - self.suffix_window - 16)
        self._source_event_spans = [span for span in self._source_event_spans if span[1] > floor]

    def _physical_witnesses(self, support):
        return {identity for q, _ in support for start, end, identity in self._source_event_spans
                if start <= q < end}

    def _anchored_priority(self, row, before, start, end, support, conflicts):
        """Prefer a near-complete current row over an isolated common tail."""
        length = len(self.norm_lines[row])
        span = max(1, end - start)
        return bool(
            row == self._line_for(before) and 5 <= length <= 12
            and start <= self.starts[row] + 1 and start <= before + 1
            and end - self.starts[row] >= math.ceil(0.80 * length)
            and len(support) >= 5 and len(support) / span >= 0.75
            and not conflicts and len(self._physical_witnesses(support)) >= 2)

    def _anchored_continuation(self, before, result, old_text):
        """Consume one real small suffix at an already-supported boundary."""
        size = self.last_event_fresh_chars
        if (not 1 <= size <= 3 or not old_text or not self.transcript.startswith(old_text)
                or len(self.transcript) - len(old_text) != size or not self._path):
            return None
        fresh_start = len(self.transcript) - size
        end = before + size
        fresh = self.transcript[fresh_start:]
        if (end > len(self.script) or fresh != self.script[before:end]
                or self._line_for(end - 1) - self._line_for(before) > 1):
            return None
        previous = self._path[-1]
        if previous[1] != fresh_start or previous[3] != before or not previous[4]:
            return None
        selected = [op for op in self._path if op[0] >= self._evidence_floor]
        support, conflicts = self._supported(selected)
        span = (max(selected[-1][1] - selected[0][0],
                    selected[-1][3] - selected[0][2], 1) if selected else 1)
        if len({target for _, target in support}) < 4 or len(support) / span < 0.68 or conflicts:
            return None
        operations = [(fresh_start + i, fresh_start + i + 1, before + i, before + i + 1, True)
                      for i in range(size)]
        _, conflicts = self._supported(selected + operations)
        if conflicts:
            return None
        self.cursor = end
        line = self._line_for(end)
        result.cursor, result.line_index = end, line
        result.line_progress = (end - self.starts[line]) / max(1, len(self.norm_lines[line]))
        result.advanced = True
        result.confidence = 1.0
        result.evidence_chars = size
        result.matched_text = fresh
        result.reason = "anchored_short_continuation_v0423"
        result.candidate_start, result.candidate_end = before, end
        result.candidate_line_index = self._line_for(end - 1)
        result.candidate_confidence = 1.0
        result.candidate_evidence_chars = size
        result.candidate_rejection = ""
        result.recovery_reason = "fresh_exact_boundary_continuation"
        self._pending_recovery = None
        return self._apply_path_evidence(result, operations)

    def _connected_short_row(self, before, result):
        """Recover one short current row using its verified immediate context."""
        row = self._line_for(before)
        if (not self._path or row <= 0 or not 5 <= len(self.norm_lines[row]) <= 8
                or not self.starts[row] <= before < self.ends[row]
                or self._path[-1][3] != before):
            return None
        previous = row - 1
        previous_start, current_start, end = self.starts[previous], self.starts[row], self.ends[row]
        target = self.script[previous_start:end]
        if len(target) > self.suffix_window or any(char.isdigit() for char in target):
            return None
        prior = [op for op in self._path
                 if previous_start <= op[2] < current_start and op[3] <= current_start
                 and op[0] >= self._evidence_floor]
        supported_prior, conflicts = self._supported(prior)
        previous_targets = {t for _, t in supported_prior}
        previous_length = current_start - previous_start
        if (not prior or conflicts or len(previous_targets) / previous_length < 0.75
                or min(previous_targets) > previous_start + 1
                or max(previous_targets) < current_start - 2):
            return None
        query_start = min(op[0] for op in prior)
        query = self.transcript[query_start:]
        if (not query or len(query) > self.suffix_window
                or any(char.isdigit() for char in query)):
            return None
        path = next((item for item in _alignment(query, target) if item[2] == len(target)), None)
        if path is None:
            return None
        cost, start, _, relative_operations = path
        span = max(len(query), len(target), 1)
        quality = 1.0 - cost / span
        if start != 0 or quality < 0.70 or cost > max(1.0, len(query) * 0.31):
            return None
        operations = [(query_start + q0, query_start + q1,
                       previous_start + t0, previous_start + t1, exact)
                      for q0, q1, t0, t1, exact in relative_operations]
        support, conflicts = self._supported(operations)
        targets = {t for _, t in support}
        fresh_start = len(self.transcript) - self.last_event_fresh_chars
        fresh_targets = {t for q, t in support if q >= fresh_start}
        edge = {current_start, current_start + 1, end - 2, end - 1}
        if (conflicts or len(targets) < 8 or not edge <= targets or end - 1 not in fresh_targets
                or len(self._physical_witnesses(support)) < 2):
            return None
        # Outer anchors alone cannot choose between nearby short phrases with
        # the same beginning and ending but different unverified middle words.
        current = self.norm_lines[row]
        if any(other != row and 5 <= len(self.norm_lines[other]) <= 8
               and self.norm_lines[other][:2] == current[:2]
               and self.norm_lines[other][-2:] == current[-2:]
               for other in range(max(0, row - 1), min(len(self.norm_lines), row + 3))):
            return None
        self.cursor = end
        line = self._line_for(end)
        result.cursor, result.line_index = end, line
        result.line_progress = (end - self.starts[line]) / max(1, len(self.norm_lines[line]))
        result.advanced = end > before
        result.confidence = quality
        result.evidence_chars = len(targets)
        result.matched_text = "".join(self.transcript[q] for q, _ in support)
        result.reason = "connected_short_row_recovery_v0423"
        result.candidate_start, result.candidate_end = previous_start, end
        result.candidate_line_index = row
        result.candidate_confidence = quality
        result.candidate_evidence_chars = len(targets)
        result.candidate_rejection = ""
        result.recovery_reason = "verified_connected_short_row"
        result.recovery_candidate = {"row": row, "start": previous_start, "end": end,
                                     "support": len(targets), "quality": quality, "cost": cost,
                                     "conflicts": [], "connected_rows": [previous, row]}
        self._pending_recovery = None
        return self._apply_path_evidence(result, operations, fuzzy=True)

    def _supported(self, operations):
        query_tokens, script_tokens = _tokens(self.transcript), _tokens(self.script)
        support, conflicts = [], set()
        for q0, q1, t0, t1, exact in operations:
            if q1 - q0 != 1 or t1 - t0 != 1:
                continue
            left, right = query_tokens.get(q0), script_tokens.get(t0)
            if left is not None and right is not None and left != right:
                conflicts.add((left, right))
                continue
            if exact:
                support.append((q0, t0))
        return support, sorted(conflicts)

    def _join_path(self, operations):
        if not operations:
            return
        q_start, _, t_start, _, _ = operations[0]
        prefix = None
        if self._path:
            first = self._path[0]
            if first[0] == q_start and first[2] == t_start:
                prefix = []
            for index, previous in enumerate(self._path):
                if previous[1] == q_start and previous[3] == t_start:
                    prefix = self._path[:index + 1]
                    break
            if prefix is None:
                previous = self._path[-1]
                q_end, t_end = previous[1], previous[3]
                q_gap, t_gap = q_start - q_end, t_start - t_end
                same_row_gap = (not t_gap or self._line_for(t_end) == self._line_for(max(t_end, t_start - 1)))
                if q_gap >= 0 and t_gap >= 0 and 0 < q_gap + t_gap <= 2 and same_row_gap:
                    # A bounded missing/extra character is an explicit edit,
                    # never a supporting character or an invisible long jump.
                    edits = []
                    while q_end < q_start or t_end < t_start:
                        q_next, t_next = min(q_start, q_end + 1), min(t_start, t_end + 1)
                        edits.append((q_end, q_next, t_end, t_next, False))
                        q_end, t_end = q_next, t_next
                    prefix = self._path + edits
        self._path = (prefix if prefix is not None else []) + operations
        # A short bounded path is sufficient for evidence and protects memory.
        floor = max(0, self.cursor - self.suffix_window - 8)
        self._path = [op for op in self._path if op[3] >= floor]

    def _apply_path_evidence(self, result, operations, fuzzy=False):
        result.recovery_mode = "fuzzy" if fuzzy else "exact"
        if not result.advanced or not operations:
            result.controller_evidence_chars = 0
            result.controller_confidence = 0.0
            result.controller_bridge_chars = 0
            return result
        self._join_path(operations)
        row = self._line_for(max(0, result.cursor - 1))
        floor = max(0, result.cursor - self.suffix_window, self.starts[max(0, row - 2)])
        selected = [op for op in self._path if op[2] >= floor and op[3] <= result.cursor
                    and op[1] > self._evidence_floor]
        support, conflicts = self._supported(selected)
        support = [(q, t) for q, t in support if q >= self._evidence_floor]
        count = len({target for _, target in support})
        if selected:
            span = max(selected[-1][1] - selected[0][0],
                       selected[-1][3] - selected[0][2], 1)
            quality = count / span
        else:
            quality = 0.0
        result.controller_evidence_chars = count
        result.controller_confidence = min(0.95 if fuzzy else 1.0, quality) if quality >= 0.68 else 0.0
        result.controller_bridge_chars = count
        result.controller_evidence_source = "committed_aligned_support" if count else "none"
        result.numeric_conflicts = conflicts
        result.aligned_support_quality = quality
        return result

    def _exact_operations(self, result):
        if (not result.advanced or result.evidence_chars <= 0
                or result.candidate_end != result.cursor):
            return []
        length = result.candidate_end - result.candidate_start
        if length <= 0 or length > len(self.transcript):
            return []
        # V2.1 searches selected suffix sizes (e.g. 6 then 8), so a genuine
        # seven-character suffix can have a six-character candidate.  Verify
        # the omitted adjacent characters directly rather than rounding up.
        maximum = min(self.cursor, len(self.transcript), self.suffix_window)
        while length < maximum and self.transcript[-length - 1] == self.script[self.cursor - length - 1]:
            length += 1
        q_start = len(self.transcript) - length
        return [(q_start + i, q_start + i + 1,
                 self.cursor - length + i, self.cursor - length + i + 1, True)
                for i in range(length)]

    def _recovery_candidates(self, before):
        current = self._line_for(before)
        query = self.transcript[-self.suffix_window:]
        sizes = sorted({size for size in (4, 5, 6, 8, 10, 12, 16, 20, 28, len(query))
                        if 4 <= size <= len(query)}, reverse=True)
        candidates = []
        for row in range(current, min(len(self.norm_lines), current + 3)):
            local_cursor = max(0, before - self.starts[row]) if row == current else 0
            lo = max(0, local_cursor - self.lookbehind) if row == current else 0
            hi = min(len(self.norm_lines[row]), local_cursor + 36)
            target = self.norm_lines[row][lo:hi]
            row_candidates = {}
            for size in sizes:
                needle = query[-size:]
                q_start = len(self.transcript) - size
                for cost, start, end, path in _alignment(needle, target):
                    abs_start = self.starts[row] + lo + start
                    abs_end = self.starts[row] + lo + end
                    if abs_end <= self.cursor or abs_end - before > 48:
                        continue
                    span = max(size, end - start, 1)
                    quality = 1.0 - cost / span
                    if quality < 0.70 or cost > max(1.0, size * 0.31):
                        continue
                    operations = [(q_start + q0, q_start + q1,
                                   self.starts[row] + lo + t0, self.starts[row] + lo + t1, exact)
                                  for q0, q1, t0, t1, exact in path]
                    support, conflicts = self._supported(operations)
                    support = [(q, t) for q, t in support if q >= self._evidence_floor]
                    if len(support) < 4 or not any(q >= len(self.transcript) - 2 for q, _ in support):
                        continue
                    hop = row - current
                    if hop == 1 and (len(support) < 5 or quality < 0.72):
                        continue
                    if hop == 2 and (len(support) < 8 or quality < 0.82):
                        continue
                    evidence_score = len(support) - cost * 1.3 + quality * 2
                    score = evidence_score - max(0, abs_start - before) * 0.07 - hop * 0.8
                    anchored = self._anchored_priority(row, before, abs_start, abs_end, support, conflicts)
                    if anchored:
                        score += 2.0
                    item = {"row": row, "start": abs_start, "end": abs_end,
                            "support": len(support), "quality": quality, "cost": cost,
                            "score": score, "evidence_score": evidence_score,
                            "operations": operations, "conflicts": conflicts,
                            "anchored_current_row": anchored}
                    old = row_candidates.get(abs_end)
                    if old is None or item["score"] > old["score"]:
                        row_candidates[abs_end] = item
            candidates.extend(sorted(row_candidates.values(), key=lambda item: item["score"], reverse=True)[:3])
        return sorted(candidates, key=lambda item: item["score"], reverse=True)

    def add_event(self, text, mode="delta", event_id=None):
        before, old_text = self.cursor, self.transcript
        result = super().add_event(text, mode=mode, event_id=event_id)
        self._record_physical_event(old_text, event_id)
        self.last_primary_proposal = {"cursor": result.cursor, "reason": result.reason,
                                      "candidate_start": result.candidate_start,
                                      "candidate_end": result.candidate_end}
        result.primary_proposal = dict(self.last_primary_proposal)
        result.recovery_mode = "none"
        result.recovery_reason = "exact_primary"
        result.recovery_confirmations = 0
        result.recovery_candidate = None
        result.numeric_conflicts = []
        if old_text and not self.transcript.startswith(old_text):
            self._path = []
            self._pending_recovery = None
        if self.last_event_fresh_chars <= 0:
            result.recovery_reason = "no_new_evidence"
            result.controller_evidence_chars = 0
            result.controller_confidence = 0.0
            result.controller_bridge_chars = 0
            return result

        operations = self._exact_operations(result)
        if operations and (result.candidate_start > before + 3
                           or result.candidate_line_index - self._line_for(before) >= 2):
            # Exact words found after an unspoken gap are still a recovery
            # hypothesis.  Do not bypass ambiguity/independent-confirmation
            # gates merely because that isolated phrase happened to be exact.
            self.cursor = before
            result.cursor = before
            result.line_index = self._line_for(before)
            result.line_progress = (before - self.starts[result.line_index]) / max(1, len(self.norm_lines[result.line_index]))
            result.advanced = False
            result.confidence = 0.0
            result.evidence_chars = 0
            result.reason = "deferred_forward_anchor_v042"
            operations = []
        if operations:
            self._pending_recovery = None
            return self._apply_path_evidence(result, operations)

        # V2.1 may clip a far candidate into a diagnostic intermediate cursor.
        # It is not a committed alignment and must not exclude the real current
        # row from the subsequent local recovery search.
        if self.cursor != before:
            self.cursor = before
            result.cursor = before
            result.line_index = self._line_for(before)
            result.line_progress = ((before - self.starts[result.line_index]) /
                                    max(1, len(self.norm_lines[result.line_index])))
            result.advanced = False
            result.confidence = 0.0
            result.evidence_chars = 0

        continued = self._anchored_continuation(before, result, old_text)
        if continued is not None:
            return continued

        candidates = self._recovery_candidates(before)
        if not candidates:
            connected = self._connected_short_row(before, result)
            if connected is not None:
                return connected
            self._pending_recovery = None
            result.recovery_reason = "no_safe_row_local_recovery"
            # Clipped candidate positions remain diagnostic movement only.
            result.controller_evidence_chars = 0
            result.controller_confidence = 0.0
            result.controller_bridge_chars = 0
            return result

        chosen = candidates[0]
        result.recovery_candidate = {key: value for key, value in chosen.items() if key != "operations"}
        current = self._line_for(before)
        ambiguous = any(
            abs(other["end"] - chosen["end"]) > 3
            and other["evidence_score"] >= chosen["evidence_score"] - 0.80
            for other in candidates[1:]
        )
        if ambiguous and (chosen["row"] != current or chosen["start"] > before + 2):
            self._pending_recovery = None
            result.recovery_reason = "ambiguous_recovery"
            result.controller_evidence_chars = 0
            result.controller_confidence = 0.0
            result.controller_bridge_chars = 0
            return result

        large = (chosen["row"] - current >= 2 or chosen["start"] > before + 3
                 or (chosen["end"] - before > 12
                     and chosen["support"] < chosen["end"] - before - 2))
        pending = self._pending_recovery
        count = 1
        if (pending is not None and pending["row"] == chosen["row"]
                and chosen["end"] > pending["end"]
                and len(self.transcript) > pending["query_end"]
                and abs(chosen["start"] - pending["start"]) <= 8):
            count = pending["count"] + 1
        result.recovery_confirmations = count
        physical_support, _ = self._supported(chosen["operations"])
        physical_support = [(q, t) for q, t in physical_support if q >= self._evidence_floor]
        physical = len(self._physical_witnesses(physical_support))
        supported_targets = {target for _, target in physical_support}
        numeric_positions = {position for position in range(chosen["start"], chosen["end"])
                             if self.script[position].isdigit()}
        numeric_complete = numeric_positions <= supported_targets
        hop = chosen["row"] - current
        if (large and chosen["quality"] >= 0.90 and not chosen["conflicts"]
                and chosen["support"] >= (8 if hop >= 2 else 5)
                and physical >= 2 and numeric_complete):
            count = max(count, 2)
            result.recovery_confirmations = count
            result.physical_recovery_confirmations = physical
        if large and count < 2:
            self._pending_recovery = {"row": chosen["row"], "start": chosen["start"],
                                      "end": chosen["end"], "count": count,
                                      "query_end": len(self.transcript)}
            result.recovery_reason = "awaiting_independent_recovery_confirmation"
            result.controller_evidence_chars = 0
            result.controller_confidence = 0.0
            result.controller_bridge_chars = 0
            return result

        self._pending_recovery = None
        self.cursor = chosen["end"]
        line = self._line_for(self.cursor)
        result.cursor = self.cursor
        result.line_index = line
        result.line_progress = (self.cursor - self.starts[line]) / max(1, self.ends[line] - self.starts[line])
        result.advanced = self.cursor > before
        result.confidence = min(0.95 if chosen["cost"] else 1.0, chosen["quality"])
        result.evidence_chars = chosen["support"]
        result.matched_text = "".join(self.transcript[q0] for q0, q1, t0, t1, exact in chosen["operations"]
                                      if exact and q1 > q0 and t1 > t0)
        result.reason = "row_fuzzy_recovery_v042"
        result.candidate_line_index = chosen["row"]
        result.candidate_progress = (chosen["end"] - self.starts[chosen["row"]]) / max(1, len(self.norm_lines[chosen["row"]]))
        result.candidate_confidence = result.confidence
        result.candidate_evidence_chars = chosen["support"]
        result.candidate_start, result.candidate_end = chosen["start"], chosen["end"]
        result.candidate_score = chosen["score"]
        result.candidate_rejection = ""
        result.recovery_reason = "confirmed_local_recovery" if large else "local_recovery"
        self.last_reason = result.reason
        self.last_confidence, self.last_evidence = result.confidence, result.evidence_chars
        self.last_match = result.matched_text
        self.last_recovery_diagnostics = result.recovery_candidate
        return self._apply_path_evidence(result, chosen["operations"], fuzzy=bool(chosen["cost"]))

    def add_delta(self, text, event_id=None):
        return self.add_event(text, mode="delta", event_id=event_id)
