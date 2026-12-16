"""Resume Chinese speech following an unverified Latin name.

Never convert a spoken Chinese fragment to an English name. The existing brand
mask handles the unclear characters independently of the Chinese frontier.
"""
import re

from speech.lexical_paint import _ordinary
from speech.phone_brands import MAX_SPANS
from speech.tail_paint import _identity

_FEATURE = re.compile(r'([\u3400-\u9fff]{2,4})智能仪键([成呈]?)')


class FeatureRun:
    def __init__(self):
        self.pending = None
        self.name_span = None
        self.carry = 0

    def finish(self, mobile, packet, before_generation):
        if self.carry:
            if mobile.mode == 'forward' and mobile.reason == 'confirmed_feature':
                mobile.unconsumed = self.carry
            self.carry = 0
        if not self.name_span:
            return
        if (mobile.mode != 'forward' or mobile.gaps or self.name_span not in mobile.brands.masks
                or packet['reading_progress']['reset']):
            self.name_span = None
        elif (packet['endpoint'] and packet['controller_evidence_suppressed']
              and mobile.generation == before_generation+1
              and not any(e['asr_delta'] for e in packet['asr_events'])):
            # A new exact spelling may repair only this still-masked name.
            # Existing PhoneBrands.confirm requires an independent native commit.
            mobile.brands.restart = mobile.generation

    def observe(self, mobile, packet, blocked):
        # Permit a single silent inference inside a witnessed feature. It can
        # preserve an outstanding prefix but cannot grant paint by itself.
        prior, self.pending = self.pending, None
        if not prior or blocked or packet['endpoint'] or packet['controller_evidence_suppressed']:
            return
        if not packet['asr_events']:
            self.pending = prior
            return
        if len(packet['asr_events']) != 1:
            return
        event = packet['asr_events'][0]
        owner = _identity(packet, event)
        end, start, old, transcript, suffix, empty = prior
        delta = event['asr_delta']
        if (not owner or owner[3] != 'window' or owner[1] != mobile.generation
                or owner[:2] != old[:2] or owner[2] != old[2]+3
                or not 0 < packet['capture_time_sec']-start <= 2.41
                or not packet['controller']['speech_active'] or event['padding_samples']
                or event['captured_samples'] != mobile.window_samples or event['input_samples'] != mobile.window_samples
                or event['capture_time_sec'] != packet['capture_time_sec']
                or event['transcript'] != transcript+delta or event['asr_delta'] != packet['asr_delta']
                or (not delta and empty) or (delta and not _ordinary(delta))):
            return
        self.pending = end, start, owner, event['transcript'], suffix+delta, empty or not delta

    def match(self, mobile, packet):
        if packet['follow_recovery']['following_local'] or mobile.gaps:
            self.pending = None
            return False
        if self.pending:
            end, _, _, _, suffix, _ = self.pending
            if (mobile.cursor != end+2 or mobile.mode != 'forward'
                    or packet['recognition_pos'] > end+2):
                self.pending = None
                return False
            if suffix in ('成','呈','成片','呈片'):
                return False
            self.pending = None
            # A literal next word must corroborate both substitutions. Only
            # the feature is granted here. Retain the verified overlap so
            # the next window can extend it under the normal literal rules.
            extra = suffix[2:]
            if (not 1 <= len(extra) <= 4 or suffix[:2] not in ('成片','呈片')
                    or not mobile.script.startswith(extra, end+6)
                    or packet['window_rms'] < .012 or not mobile.voiced
                    or mobile.voiced[-1][0][2] != packet['seq']
                    or mobile.layout.row_for(end+5) > mobile.guide+1):
                return False
            self.carry = len(extra)
            mobile.cursor = end+6
            mobile.reason = 'confirmed_feature'
            return True

        at = mobile.cursor
        entry = mobile.brands.names.get(at)
        if (not entry or mobile.mode or mobile.preview or not mobile.after_pause
                or packet['presentation']['action'] != 'base' or mobile.pending
                or not 3 <= len(mobile.voiced) <= 5 or mobile.brands.restart != mobile.generation
                or packet['recognition_pos'] != at or mobile.brands.held is not None
                or len(mobile.brands.masks) >= MAX_SPANS
                or not 0 < packet['capture_time_sec']-mobile.pause_time <= 3.01
                or not 0 <= mobile.layout.row_for(at)-mobile.guide <= 1):
            return False
        end, a, b, _, phrase, _ = entry
        if (phrase != '智能一键' or phrase in mobile.brands.ambiguous
                or not mobile.raw_script[b:].lstrip().startswith('智能一键成片')
                or not mobile.script.startswith('智能1键成片', end)
                or mobile.layout.row_for(end+1) > mobile.guide+1):
            return False
        heard = mobile._heard()
        match = _FEATURE.fullmatch(heard)
        if (not match or not _ordinary(match[1]) or match[1] in mobile.script
                or any(c in match[1] for c in '不非别没无未否勿拒禁')
                or not packet['asr_events'][0]['transcript'].endswith(heard)):
            return False
        owner = mobile.voiced[-1][0]
        self.name_span = [a, b]
        self.pending = end, packet['capture_time_sec'], owner, packet['asr_events'][0]['transcript'], match[2], False
        mobile.mode, mobile.cursor = 'forward', end+2
        mobile.reason = 'literal_feature_start'
        return True
