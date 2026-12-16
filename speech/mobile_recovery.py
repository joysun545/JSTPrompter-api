"""M1.5 phone-only recovery. Never mutate recognition, transcript or script."""
from speech.lexical_paint import _ordinary
from speech.mobile_continuity import MobileContinuity, _NEGATIONS
from speech.tail_paint import _identity


class MobileRecovery(MobileContinuity):
    def __init__(self, layout, start_index):
        super().__init__(layout, start_index)
        self.term_words = tuple(sorted({(p, w) for p, w, _ in self.lexicon}))
        self.soft_lead = None

    def _observe(self, packet, blocked, numeric):
        sample = super()._observe(packet, blocked, numeric)
        if blocked or numeric or packet['endpoint']:
            self.soft_lead = None
        elif packet['asr_events']:
            # A weaker first syllable is usable only in a three-window phrase
            # with two *stronger* successors, never as evidence on its own.
            if not self.voiced:
                self.soft_lead = None
                if sample and len(sample['asr_delta']) == 1:
                    self.soft_lead = (_identity(packet, sample), sample['asr_delta'],
                                      sample['capture_time_sec'])
        return sample

    def _live(self, packet):
        return (self.voiced and self.voiced[-1][0][2] == packet['seq']
                and not self.gaps and self.brands.held is None and self.mode != 'reread'
                and not packet['reading_progress']['reset']
                and packet['presentation']['action'] == 'base')

    def _terms(self, packet, tail, delta):
        if super()._terms(packet, tail, delta):
            return True
        if not self._live(packet) or not _ordinary(delta):
            return False
        at = self.cursor
        transcript = packet['asr_events'][0]['transcript']
        if self.pending:
            # An endpoint supplied just the last syllable of a known word.
            # Demand the *entire* preceding word and unique literal continuation.
            start, end, stamp = self.pending
            if (self.mode == 'forward' and start == at and end == at+1 == self.layout.ends[self.guide]
                    and 0 < self.last_time-stamp <= 1.81 and 3 <= len(delta) <= 4
                    and self._heard() == delta and self.script.startswith(delta, end)
                    and self.script.count(delta) == 1 and self.layout.row_for(end+len(delta)-1) == self.guide+1):
                for pos, word, alt in self.lexicon:
                    if (pos+len(word) == end and word[:-1] == alt[:-1]
                            and transcript.endswith(alt+delta)
                            and not transcript[:-len(alt+delta)].endswith(_NEGATIONS)):
                        self.pending = None
                        self.cursor, self.reason = end+len(delta), 'term_tail_and_literal'
                        return True
            return False
        if len(self.voiced) < 2 or packet['reading_progress']['cursor'] > at:
            return False
        # A repeated fragment cannot rewind or satisfy a different occurrence.
        # Accept only a complete, unique, literal word at the current frontier.
        for pos, word in self.term_words:
            end = pos+len(word)
            if (not pos <= at < end or self.layout.row_for(pos) not in (self.guide, self.guide+1)
                    or not _ordinary(word) or len(delta) >= len(word)
                    or not self._heard().endswith(word) or not transcript.endswith(word)
                    or transcript[:-len(word)].endswith(_NEGATIONS)):
                continue
            self.mode, self.cursor, self.reason = 'forward', end, 'live_complete_term'
            return True
        return False

    def _literal(self, packet, edge, before):
        original = super()._literal(packet, edge, before)
        if (original or before != self.cursor or not self._live(packet) or len(self.voiced) < 2):
            return original
        text = packet['asr_events'][0]['transcript']
        heard, delta = self._heard(), packet['asr_delta']
        origin = self.layout.starts[self.guide]
        if before+1 == origin:
            if not (self.pending and self.pending[:2] == (before, origin)
                    and packet['recognition_pos'] == origin
                    and 0 < self.last_time-self.pending[2] <= 3.01
                    and _ordinary(self.script[before:origin])):
                return None
        elif before != origin or self.pending:
            return None
        # The previous row's last character is sometimes echoed immediately
        # after the first glyph of the next row. Require both literal anchors.
        if before == origin and before >= 2 and 2 <= len(delta) <= 4:
            left = self.script[before-2:before]
            right = self.script[before:before+1]+delta
            echo = left+right[0]+left[-1]+delta
            if (_ordinary(left+right) and left[-1] not in '无未非别没不'
                    and self.script.startswith(right, before) and self.script.count(right) == 1
                    and before+len(right) <= self.layout.ends[self.guide]
                    and heard.endswith(echo) and text.endswith(echo) and echo not in self.script):
                return before+len(right), 'literal_row_echo'
        if self.soft_lead and len(self.voiced) == 2:
            owner, lead, stamp = self.soft_lead
            start, _, t = self.voiced[0]
            if (owner[:2] == start[:2] and owner[2]+3 == start[2]
                    and abs(t-stamp-self.window_seconds) < 1e-5):
                heard = lead+heard
        # Directed ASR variants need a literal two-character right anchor.
        # They only preview the text up to that anchor. No jump to row end.
        for verb in ('剪辑','剪记','简记','简辑'):
            for link in ('却','缺'):
                heard_word = verb+link+delta
                target = '剪辑却'+delta
                if (delta not in ('可能','可以','需要','往往') or heard_word == target
                        or not heard.endswith(heard_word) or not text.endswith(heard_word)
                        or text[:-len(heard_word)].endswith(_NEGATIONS)
                        or not self.script.startswith(target, origin) or self.script.count(target) != 1
                        or heard_word in self.script or origin+len(target) > self.layout.ends[self.guide]):
                    continue
                if origin > before and not text.endswith(self.script[before:origin]+heard_word):
                    continue
                return origin+len(target), 'anchored_verb'
        return None

    def _pace(self, packet, delta):
        super()._pace(packet, delta)
        # The short-row policy remains authoritative. Cover a single lagging
        # longer row only after three unique, committed Han characters.
        p = packet['reading_progress']
        at, row = p['cursor'], self.guide+1
        if (self.guide != self.previous_guide or self.mode or self.gaps or self.pending
                or not delta or not p['fresh'] or not p['advanced'] or p['reset']
                or row >= len(self.layout.starts) or at != packet['recognition_pos']
                or p['source'] != 'committed' or p.get('unconfirmed_numbers')
                or not packet['matcher_advanced'] or not self._live(packet)
                or packet['follow_recovery'].get('atomic_quantity_gate')
                or packet['follow_recovery']['following_local']):
            return
        cue = packet['controller']
        start, end = self.layout.starts[row], self.layout.ends[row]
        prefix = self.script[start:at]
        if (start+3 <= at < end and cue['speech_active'] and cue.get('trusted_match')
                and cue.get('fresh_match') and cue.get('pause_duration_sec', 1) <= .2
                and self.script.count(prefix) == 1 and prefix.endswith(delta)
                and packet['asr_events'][0]['transcript'].endswith(prefix)
                and _ordinary(self.script[self.layout.starts[self.guide]:end])):
            self.guide = row
            self.reason = 'confirmed_row_prefix'

    def publish(self, packet, matched):
        super().publish(packet, matched)
        report = packet['follow_recovery']
        if 'm14' in report:
            report['m15'] = report.pop('m14')
