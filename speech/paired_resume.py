"""Recover a trusted two-character row only after an independent exact commit."""
import math
import weakref

from speech import term_cue
from speech.cue_rhythm import RhythmicCueController
from speech.lexical_paint import _ordinary
from speech.numeric_paint import _span, _substituted_count
from speech.display_alignment_v0439 import _native


class PairedController(RhythmicCueController):
    """Confirm a handoff only from independently supported reading advances."""

    term_cue_active = True
    term_cue_count = 0
    term_cue_failure = None
    _term_prefix = None
    whole_resume_active = True
    whole_resume_count = 0
    _voiced_prefix = None
    paired_count = 0
    paired_failure = None

    def _across_count(self, row, line, pos):
        """Confirm the next row from an independent literal continuation.

        The guide may only follow an already committed boundary. The
        disputed count itself never contributes any evidence to this check.
        """
        b = self._resume_owner()
        if (not b or b.controller is not self or b.mode != 'forward' or b._following_local
                or b._epoch_rebased or b._event_requires_context_reset or b._presentation_failure
                or b.last_input_evidence_source != 'committed_aligned_support'
                or row is not b.last_row_evidence or row['ambiguous'] or row['numeric_conflicts']
                or not b.last_presentation or b.last_presentation['action'] != 'base'
                or b.last_presentation['visible_index'] != line
                or b.last_reading_progress['source'] != 'committed'
                or b.last_reading_progress['cursor'] != pos or b.last_reading_progress['reset']):
            return False
        m, ledger = b.matcher, b.presentation_projection.ledger
        event = ledger._offer
        end = m.ends[line]
        if (not ledger.active or not event or event['bridge'] is not b or event['matcher'] is not m
                or event['rms'] < self.speech_on_rms or b.last_presentation['cursor'] != end
                or line+1 >= len(m.ends) or not end+2 <= pos < m.ends[line+1]
                or row['fresh_target_positions'] != list(range(end, pos))
                or not set(range(end-5, end)) <= set(row['support_positions'])):
            return False
        result = event['matched']
        if (not result or not result.advanced or result.candidate_rejection or result.numeric_conflicts
                or result.recovery_mode != 'exact' or result.candidate_line_index != line+1
                or ledger._ambiguous(result) or result.candidate_start > end-5
                or not (pos == result.candidate_end == result.cursor == m.cursor == b.reading_cursor)):
            return False
        # An actual wrong number, a skipped quantity or a protected code
        # stays on the original rhythm. Use the matcher, never painted state.
        span = _span(m, m.starts[line], pos, 5)
        if (not span or span[1] != end-5 or span[3]['line_index'] != line
                or not _substituted_count(m.inner, span[0], span[1], pos)):
            return False
        q = len(m.transcript)-(pos-end+5)
        if event['query_span'][0] != q+5:
            return False
        owners = [_native(owner, 'window') for lo, hi, owner in m._source_event_spans
                  if hi > q and lo < len(m.transcript)]
        return (len(owners) >= 3 and all(owners) and owners[-1] == event['native_id']
                and all(y == (*x[:2], x[2]+3, 'window') for x, y in zip(owners, owners[1:])))

    def _qualified_short_row(self, proof, line, pos, fresh, speech_active, conf, evidence):
        if super()._qualified_short_row(proof, line, pos, fresh, speech_active, conf, evidence):
            return True
        if (self.term_cue_active and not self.term_cue_failure and isinstance(proof, dict)
                and proof.get('reason') == 'unverified_numeric_token'
                and fresh and speech_active and not self.resume_pending
                and self.recovery_status == 'normal' and conf >= .875
                and 4 <= evidence < self.min_match_evidence):
            try:
                if term_cue.qualify(self, proof, line, pos):
                    self._last_short_reason = 'verified_acronym_after_identity'
                    return True
            except Exception as exc:
                self.term_cue_failure = type(exc).__name__
        if (not self.paired_failure and isinstance(proof, dict)
                and proof.get('reason') == 'unverified_numeric_token'
                and fresh and speech_active and not self.resume_pending
                and self.recovery_status == 'normal' and conf == 1 and evidence >= 7):
            try:
                if self._across_count(proof, line, pos):
                    self._last_short_reason = 'verified_crossing_after_count'
                    return True
            except Exception as exc:
                self.paired_failure = type(exc).__name__
        return False

    def _record_page_turn(self, now, prior_line, recognized_line, short_trust_used):
        super()._record_page_turn(now, prior_line, recognized_line, short_trust_used)
        if short_trust_used and self._last_short_reason == 'verified_acronym_after_identity':
            self.term_cue_count += 1
            self._last_cadence_cause = 'verified_acronym_after_identity'

    def _cadence_should_hold(self, now, switch_ready, **kw):
        if super()._cadence_should_hold(now, switch_ready, **kw):
            return True
        # A newly displayed acronym row can finish within one window.
        # Hold only its exact end; a real next-row advance always has priority.
        line = kw['line']
        if (switch_ready and self._last_cadence_cause == 'verified_acronym_after_identity'
                and self._last_switch_time is not None and 0 <= now-self._last_switch_time < .90
                and kw['fresh'] and kw['trusted'] and kw['speech_active'] and not kw['resume_guard']
                and line+1 < len(self.ends) and kw['pos'] == self.ends[line]
                and isinstance(kw['row_evidence'], dict)
                and not kw['row_evidence'].get('next_support_positions')
                and all(i < kw['pos'] for i in kw['row_evidence']['fresh_target_positions'])):
            self._cadence_hold_count += 1
            return True
        return False

    def bind_resume(self, bridge):
        self._resume_owner = weakref.ref(bridge)

    def _pair(self, pos, now, row, evidence):
        b = self._resume_owner()
        if (not b or b.controller is not self or b.mode != 'forward' or b._following_local
                or b._epoch_rebased or b._event_requires_context_reset or b._presentation_failure
                or b.last_input_evidence_source != 'committed_aligned_support'
                or b.last_reading_progress['source'] != 'committed'
                or b.last_reading_progress['cursor'] != pos or b.last_reading_progress['reset']
                or row is not b.last_row_evidence or row['ambiguous'] or row['numeric_conflicts']
                or row['reason'] != 'outside_short_row_range'):
            return False
        m, ledger = b.matcher, b.presentation_projection.ledger
        cycle, offer = ledger._cycle, ledger._offer
        line = self.display_line
        start, end = m.starts[line], m.ends[line]
        if (not ledger.active or not cycle or not offer or offer['bridge'] is not b
                or offer['matcher'] is not m or offer['now'] != now
                or cycle['resume_event'] != self.resume_events or cycle['guide'] != line
                or cycle['binding'] != ledger._binding or cycle['scope'] != offer['scope']
                or end-start != 2 or line+1 >= len(m.ends) or not end+4 <= pos < m.ends[line+1]
                or not (self.last_trusted_cursor == self.last_cursor == end)
                or self.last_trusted_evidence != 2 or self.last_trusted_confidence != 1
                or not cycle['started'] <= self.last_trusted_time < now):
            return False
        result = offer['matched']
        if (not result or not result.advanced or result.candidate_rejection or result.numeric_conflicts
                or result.recovery_mode != 'exact' or result.candidate_line_index != line+1
                or result.candidate_start != end or ledger._ambiguous(result)
                or not (pos == result.candidate_end == result.cursor == m.cursor == b.reading_cursor)):
            return False
        text = m.script[start:pos]
        q = len(m.transcript) - len(text)
        if (not _ordinary(text) or q != cycle['floor'] or q < m._evidence_floor
                or not m.raw_transcript.endswith(text) or m.script.find(text) != m.script.rfind(text)
                or m._path[-len(text):] != [(q+i, q+i+1, start+i, start+i+1, True)
                                            for i in range(len(text))]):
            return False
        # Both characters and two distinct parts of the next row must have
        # unique owners within the current cycle. One empty window may intervene.
        owners = []
        for i in range(len(text)):
            facts = ledger._facts.get(start+i)
            if not facts or len(facts) != 1:
                return False
            qi, owner = next(iter(facts))
            if qi != q+i or owner not in ledger._sources or owner[:2] != offer['scope']:
                return False
            owners.append(owner[2])
        first, prior = owners[:2]
        next_start, latest = owners[2], offer['native_id'][2]
        if (next_start-prior not in (3, 6) or latest-next_start != 3
                or set(owners[2:]) != {next_start, latest} or owners[-1] != latest
                or not math.isclose(now-self.last_trusted_time, (latest-prior)*.2, abs_tol=1e-6)):
            return False
        if first != prior:
            # Keep the original, longer evidence floor for a split short row.
            return prior-first == 3 and pos >= end+6 and evidence >= self.min_match_evidence

        # A whole two-character row can be followed by one empty window.
        # The next row must have its own unique literal prefix, split across
        # two consecutive voiced windows. The latter must complete a real
        # commit covering at least half the line, never just a preview.
        prefix = text[2:]
        if (not self.whole_resume_active or evidence < len(text)
                or self._voiced_prefix != (*offer['scope'], next_start, 'window')
                or len(prefix)*2 < m.ends[line+1]-end
                or m.script.find(prefix) != m.script.rfind(prefix)
                or owners[-2] != latest
                or row['fresh_target_positions'] != list(range(start+owners.index(latest), pos))):
            return False
        self.whole_resume_count += 1
        return True

    def update(self, cursor, now=None, audio_rms=None, matcher_advanced=False,
               matcher_confidence=0., matcher_evidence_chars=0, row_evidence=None):
        # Only remember a physical window id. The resumed cycle and its
        # exact text, native owners and commit are checked afresh in _pair.
        if (self.whole_resume_active and not self.paired_failure and self.resume_pending
                and not matcher_advanced and self.speech_active and row_evidence
                and row_evidence.get('row_length') == 2 and audio_rms is not None
                and audio_rms >= self.speech_on_rms):
            try:
                offer = self._resume_owner().presentation_projection.ledger._offer
                if offer and offer['now'] == now:
                    self._voiced_prefix = offer['native_id']
            except Exception as exc:
                self.paired_failure = type(exc).__name__
        # No first-confirmation credit until a second independent real match
        # proves the complete joint path. Never count exact-prefix previews.
        if (not self.paired_failure and self.resume_pending and not self.resume_reacquire_updates
                and self.resume_confirmations_required == 2 and matcher_advanced and self.speech_active
                and matcher_confidence == 1
                and (matcher_evidence_chars >= self.min_match_evidence
                     or (self.whole_resume_active and matcher_evidence_chars >= 6))
                and audio_rms is not None and audio_rms >= self.speech_on_rms
                and row_evidence and row_evidence.get('row_length') == 2):
            try:
                if self._pair(cursor, now, row_evidence, matcher_evidence_chars):
                    self.resume_reacquire_updates = 1
                    self.paired_count += 1
            except Exception as exc:
                self.paired_failure = type(exc).__name__
        return super().update(cursor, now, audio_rms, matcher_advanced, matcher_confidence,
                              matcher_evidence_chars, row_evidence)

    def diagnostics(self):
        return dict(super().diagnostics(), paired_resume_count=self.paired_count,
                    paired_resume_failure=self.paired_failure, term_cue_count=self.term_cue_count,
                    term_cue_failure=self.term_cue_failure, whole_resume_count=self.whole_resume_count)
