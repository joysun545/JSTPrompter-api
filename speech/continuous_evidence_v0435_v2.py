"""V2 ordinary continuous evidence with raw local phrase protection.

The frozen V1 source, policy and ordinary-only support contract are unchanged.
Only the protected raw region may be narrower than a punctuation clause.
"""
from __future__ import annotations

import copy

from speech.continuous_evidence_v0435 import ContinuousEvidenceLedger as _FrozenLedger
from speech.continuous_evidence_v0435 import EvidencePolicy
from speech.protected_spans_v0435 import ProtectionMap, RULE_VERSION


class ContinuousEvidenceLedger(_FrozenLedger):
    def __init__(self, matcher, policy=None, *, expected_session=None, expected_seek=None):
        super().__init__(matcher, policy, expected_session=expected_session, expected_seek=expected_seek)
        lines = list(getattr(matcher, 'alignment_lines', getattr(matcher, 'raw_lines', [])))
        self.protection = ProtectionMap(''.join(lines))
        self._protection_consistent = self.protection.canonical == self.script
        self._protected = set(self.protection.positions) if self._protection_consistent else set(range(len(self.script)))
        self._script_ordinary = [ordinary and index not in self._protected
                                for index, ordinary in enumerate(self._script_ordinary)]
        self._protection_vetoes = 0

    def _propose(self, matcher, matched, before, now, current_source):
        if not self._protection_consistent:
            return None
        proof = super()._propose(matcher, matched, before, now, current_source)
        if proof is None:
            return None
        query = ProtectionMap(matcher.raw_transcript)
        if query.canonical != matcher.transcript or self.protection.veto(query, proof['operations']):
            self._protection_vetoes += 1
            return None
        proof['protection_rule'] = RULE_VERSION
        return proof

    def note_committed(self, matcher, matched, proof, now):
        """Refresh the trusted ledger after an already validated transaction.

        This cannot itself change matcher/result/controller state.  Caller
        must have atomically committed the very proof returned by observe.
        """
        if self._last is None or proof != self._last:
            raise ValueError('Commit does not match the last authenticated proof')
        if int(matcher.cursor) != int(proof['candidate_cursor']) or getattr(matched, 'cursor', None) != matcher.cursor:
            raise ValueError('Committed cursor/result is inconsistent')
        self._last_cursor = matcher.cursor
        self._remember(matcher, matched, float(now))

    def diagnostics(self):
        value = super().diagnostics()
        samples = []
        raw_truncated = False
        for span in self.protection.spans[:8]:
            item = copy.deepcopy(vars(span))
            if len(item['raw']) > 64:
                item['raw'] = item['raw'][:64]
                item['raw_truncated'] = True
                raw_truncated = True
            samples.append(item)
        value.update(protection_rule=RULE_VERSION,
            protection_consistent=self._protection_consistent,
            protection_vetoes=self._protection_vetoes,
            protected_span_count=len(self.protection.spans),
            protected_spans_sample=samples,
            protected_spans_truncated=len(self.protection.spans) > len(samples) or raw_truncated)
        return value
