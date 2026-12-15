"""M1.4 phone projection. All evidence is local to an existing speech session."""
from speech.lexical_paint import _ordinary
from speech.mobile_precision import MobilePrecision, _EDIT_TERMS, _RECORDING
from speech.mobile_terms import VARIANTS
from speech.phone_ending import PhoneEnding
from speech.phone_feature import FeatureRun

_NEGATIONS = ('不', '不要', '没有', '没', '别', '未', '禁止', '并非', '不是', '取消')


def _terms_by_script(script):
    # A variant has meaning only at its single expected position. A second
    # occurrence or the actual alternative word in the script is ambiguous.
    for word in VARIANTS.keys() | _EDIT_TERMS.keys():
        pos = script.find(word)
        if pos < 0 or script.rfind(word) != pos:
            continue
        for variant in VARIANTS.get(word, ()) + _EDIT_TERMS.get(word, ()):
            if variant not in script and len(word) == len(variant):
                yield pos, word, variant


class MobileContinuity(MobilePrecision):
    def __init__(self, layout, start_index):
        super().__init__(layout, start_index)
        self.previous_guide = None
        self.feature = FeatureRun()
        self.ending = PhoneEnding(layout)
        self.lexicon = tuple(sorted(_terms_by_script(self.script)))

    def _crossing(self, packet, partial=False):
        """A live delta may end inside a term or just beyond its last glyph."""
        delta = packet['asr_delta']
        if (self.mode == 'reread' or self.gaps or self.pending or len(self.voiced) < 2
                or self.voiced[-1][0][2] != packet['seq'] or not _ordinary(delta)
                or packet['follow_recovery']['following_local']
                or packet['presentation']['action'] != 'base'):
            return None
        heard = self._heard()
        transcript = packet['asr_events'][0]['transcript']

        def supported(phrase):
            if not heard.endswith(phrase) or not transcript.endswith(phrase):
                return False
            left = heard[:-len(phrase)]
            return not left.endswith(_NEGATIONS)

        for pos, word, alt in self.lexicon:
            offset = self.cursor - pos
            if (not 0 <= offset < len(word) or word[:offset] != alt[:offset]
                    or self.layout.row_for(self.cursor) != self.guide):
                continue
            if partial:
                # A strong, split prefix with a nonliteral last syllable can
                # only authorize the literal part already spoken.
                n = len(word)-1
                prefix = alt[:n]
                if (offset or len(delta) >= n or not supported(prefix)):
                    continue
                same = 0
                while same < n and word[same] == prefix[same]:
                    same += 1
                if (2 <= same < n and self.script.find(word[:same]) == self.script.rfind(word[:same])
                        and pos+same < self.layout.ends[self.guide]):
                    return pos+same
                continue
            # Require the end of this term and *literal* leading characters
            # of the next one in the same new window. Never drop the overlap.
            for extra in range(1, min(len(delta), 5)):
                suffix = delta[-extra:]
                joined = alt + suffix
                end = pos + len(joined)
                if (len(delta) < len(joined) and supported(joined)
                        and self.script.startswith(suffix, pos+len(word))
                        and self.layout.row_for(end-1) <= self.guide+1):
                    return end
        return None

    def _repeated_term(self, packet):
        # A completed term was just repeated after a pause. Remain on the
        # same row through the repeat, then use only the new literal prefix.
        if (self.mode != 'forward' or not self.after_pause or self.gaps or self.pending
                or len(self.voiced) < 3 or self.voiced[-1][0][2] != packet['seq']
                or self.layout.ends[self.guide] != self.cursor
                or packet['follow_recovery']['following_local']
                or packet['presentation']['action'] != 'base'):
            return False
        delta = packet['asr_delta']
        if not (2 <= len(delta) <= 4 and _ordinary(delta) and self.script.startswith(delta, self.cursor)
                and self.layout.row_for(self.cursor+len(delta)-1) == self.guide+1):
            return False
        for pos, word, alt in self.lexicon:
            if (pos+len(word) != self.cursor or self.layout.starts[self.guide] != pos
                    or self._heard() != alt+delta or not packet['asr_events'][0]['transcript'].endswith(alt+delta)
                    or delta in word):
                continue
            self.cursor += len(delta)
            self.reason = 'literal_after_repeated_term'
            return True
        return False

    def _observe(self, packet, blocked, numeric):
        self.feature.observe(self, packet, blocked or numeric)
        return super()._observe(packet, blocked, numeric)

    def _terms(self, packet, tail, delta):
        if self.feature.match(self, packet) or self._repeated_term(packet):
            return True
        end = self._crossing(packet)
        if end:
            self.mode, self.cursor, self.reason = 'forward', end, 'cross_window_term'
            return True
        return super()._terms(packet, tail, delta)

    def _opening(self, packet, owner, delta):
        original = super()._opening(packet, owner, delta)
        if original:
            return original
        # An isolated initial syllable cannot authorize paint. Require the
        # exact second syllable and classifier lead-in in two live windows.
        # Neither the number nor the classifier is part of the preview.
        if (self.start or self.guide or owner[:2] != (0, 0) or packet['recognition_pos']
                or packet['presentation']['seek_count'] or self.after_pause or len(self.voiced) != 2):
            return None
        text = packet['asr_events'][0]['transcript']
        intro = _RECORDING.match(self.layout.display_lines[0])
        if (intro and text == self._heard() == '如制一'
                and '如制' not in self.script and self.script.rfind('录制1'+intro[1]) == 0):
            return 2, 'opening_verb'
        return None

    def _literal(self, packet, edge, before):
        result = super()._literal(packet, edge, before)
        if not result and before == self.cursor:
            end = self._crossing(packet, partial=True)
            if end:
                return end, 'literal_term_prefix'
        return result

    def _pace(self, packet, delta):
        super()._pace(packet, delta)
        if delta:
            self.ending.pace(self, packet, self.previous_guide)

    def publish(self, packet, matched):
        generation = self.generation
        self.previous_guide = self.guide
        super().publish(packet, matched)
        report = packet['follow_recovery']
        if 'm13' in report:
            report['m14'] = report.pop('m13')
            self.feature.finish(self, packet, generation)
            self.ending.apply(self, packet, report['m14'], getattr(matched, 'numeric_conflicts', ()))
