"""Protect a mixed-language name separately from the following feature."""
import re

from speech.lexical_paint import _ordinary

# Read the original spacing. In "AI。JoySun 智能" the canonical runs touch.
_NAME = re.compile(r'(?<![a-zA-Z0-9_.-])([a-zA-Z]{3,16})[ \t]*(智能一键|智能编导|智能剪辑|智能提词)')
_PREFIX = re.compile(r'(?<![a-zA-Z0-9])([A-Z]{2,6})[。！？、，,. \t]+$')
_PHRASE = re.compile(r'([\u3400-\u9fff]{2,4})智[能冷]一键成')
MAX_SPANS = 64


class PhoneBrands:
    def __init__(self, layout, raw):
        self.window_seconds = .6
        self.names = {}
        self.restart = None
        self.masks = []
        self.held = self.previous = self.pending = None
        self.voice = ''
        inventory = {}
        for match in _NAME.finditer(raw):
            word, phrase = match.groups()
            a, b = match.span(1)
            start = layout.canonical_at_raw(a)
            end = layout.canonical_at_raw(b)
            if (not layout.script.startswith(word.lower(), start)
                    or end-start != len(word) or raw[a-1:a].isdigit()):
                continue
            prefix = _PREFIX.search(raw[max(0,a-24):a])
            self.names[start] = (end, a, b, word.lower(), phrase, prefix[1].lower() if prefix else '')
            inventory.setdefault(phrase, set()).add(word.lower())
        self.ambiguous = {k for k,v in inventory.items() if len(v)>1}
        self.last_voice = None
        self.empty = False

    def observe_sample(self, event, interrupted):
        if event is None:
            if interrupted:
                self.voice = ''
                self.last_voice = None
            return
        now, seq = event['capture_time_sec'], event['event_id'][3]
        if self.last_voice:
            time, previous = self.last_voice
            if abs(now-time-self.window_seconds) > 1e-5 or seq != previous+3:
                self.voice = ''
        self.last_voice = now, seq
        text = ''.join(event['asr_delta'].lower().split())
        weak = event['window_rms'] < .012
        if weak or not text:
            # Never start a spelling on a weak fragment. Bridge one active
            # window only if it is surrounded by letters in this same run.
            if (not self.voice or not re.search('[a-z]$', self.voice) or self.empty
                    or (weak and not re.fullmatch('[a-z]{1,6}', text))):
                self.voice = ''
                return
        if self.empty and not re.match('[a-z]', text):
            self.voice = ''
        self.empty = not text or weak
        self.voice = (self.voice+text)[-72:]
        if not ''.join(event['transcript'][-180:].lower().split()).endswith(self.voice):
            self.voice = ''

    def joined(self, mobile, packet):
        """A long mixed delta may exceed the normal local matcher's reach."""
        at = self.held if self.held is not None else mobile.cursor
        entry = self.names.get(at)
        if (not entry or not mobile.after_pause or mobile.mode or mobile.gaps
                or packet['recognition_pos'] != at or mobile.guide != mobile.layout.row_for(at)
                or not at <= mobile.cursor < entry[0]
                or not 2 <= len(mobile.voiced) <= 4 or mobile.voiced[0][0][1] != self.restart
                or packet['capture_time_sec']-mobile.pause_time > 3.01):
            return False
        end, _, b, name, phrase, _ = entry
        if phrase != '智能一键' or not mobile.raw_script[b:].lstrip().startswith('智能一键成片'):
            return False
        heard = ''.join(mobile._heard().lower().split())
        if not heard.startswith(name+'智能一键成片') or heard != self.voice:
            return False
        extra = heard[len(name)+6:]
        if extra and (len(extra) > 5 or not _ordinary(extra)):
            return False
        pos = end+6+len(extra)
        if (not mobile.script.startswith('智能1键成片'+extra, end)
                or mobile.layout.row_for(pos-1) > mobile.guide+2):
            return False
        mobile.mode, mobile.cursor, mobile.reason = 'forward', pos, 'brand_joined'
        return True

    def _exact(self, entry):
        _, _, _, word, phrase, prefix = entry
        # An acronym adjacent in the manuscript may share a single ASR run.
        names = '(?:'+prefix+')?'+word if prefix else word
        # Only test the immediate boundary of this English word. A following
        # lexical 1 in the feature cannot confirm a digit or a quantity.
        heard = self.voice.replace('智能1','智能一') if phrase == '智能一键' else self.voice
        return re.search(r'(?<![a-z0-9])'+names+r'(?![a-z0-9])[^a-z0-9]{0,12}$', heard)

    def recover(self, mobile, packet, at):
        """Allow only the feature, never a transliteration of the name."""
        entry = self.names.get(at)
        if not entry or not mobile.after_pause or len(mobile.voiced) < 3:
            return None
        end, _, b, _, phrase, _ = entry
        if (phrase != '智能一键' or phrase in self.ambiguous or len(self.masks) >= MAX_SPANS
                or not mobile.raw_script[b:].lstrip().startswith('智能一键成片')
                or not mobile.script.startswith('智能1键成片', end)
                or mobile.layout.row_for(at) != mobile.guide
                or mobile.layout.row_for(end+3) > mobile.guide+1
                or packet['recognition_pos'] != at or packet['capture_time_sec']-mobile.pause_time > 3.01
                or mobile.voiced[0][0][1] != self.restart):
            return None
        heard = mobile._heard()
        match = _PHRASE.fullmatch(heard)
        if (not match or not _ordinary(match[1]) or match[1] in mobile.script
                or any(c in match[1] for c in '不非别没无未否')
                or not packet['asr_events'][0]['transcript'].endswith(heard)):
            return None
        self.pending = (at, end+4, heard, packet['capture_time_sec'])
        return end+4, 'brand_feature_only'

    def continue_literal(self, mobile, packet):
        """Bridge only '成片' plus a unique, freshly read next-row prefix."""
        if not self.pending:
            return False
        at, pos, heard, time = self.pending
        if (mobile.cursor != at or packet['recognition_pos'] != at or not mobile.after_pause
                or packet['capture_time_sec']-time > 2.41 or not mobile._heard().startswith(heard)):
            self.pending = None
            return False
        literal = '成'+mobile._heard()[len(heard):]
        end = pos+len(literal)
        if (not 5 <= len(literal) <= 9 or not _ordinary(literal) or not literal.startswith('成片')
                or not mobile.script.startswith(literal, pos)
                or mobile.script.find(literal) != mobile.script.rfind(literal)
                or mobile.layout.row_for(end-1) > mobile.guide+2
                or not packet['asr_events'][0]['transcript'].endswith(literal)):
            return False
        self.pending = None
        mobile.mode, mobile.cursor, mobile.reason = 'forward', end, 'brand_continuation'
        return True

    def confirm(self, mobile, packet):
        if not mobile.after_pause or not self.masks or not self.voice:
            return False
        a, b = self.masks[-1]
        end = mobile.layout.canonical_at_raw(b)
        progress = packet['reading_progress']
        if (not progress['fresh'] or progress['cursor'] != end
                or self.voice != mobile.raw_script[a:b].lower()
                or not self.last_voice or self.last_voice[1] != packet['seq']
                or self.restart != mobile.generation
                or abs(packet['presentation']['visible_index']-mobile.layout.raw_row_for(a)) > 1
                or any(y > a for _,y in mobile.gaps)):
            return False
        self.masks.pop()
        self.voice = ''
        mobile.cursor, mobile.mode = end, None
        mobile.guide = min(mobile.guide, packet['presentation']['visible_index'])
        mobile.reason = 'confirmed_spelling'
        return True

    def protect(self, mobile, packet, trace):
        p = packet['reading_progress']
        cur = p['cursor']
        if self.previous is None or p['reset']:
            self.held = None
            self.previous = cur
            self.masks = [gap for gap in self.masks if gap[1] <= mobile.raw(cur)]
            if p['reset']:
                self.voice = ''
                self.pending = None
        old = self.previous
        prior = p.get('unconfirmed_spans', [])
        if cur > old and p['advanced'] and p['fresh']:
            for start in range(old, cur):
                entry = self.names.get(start)
                if not entry:
                    continue
                end, a, b, _, _, _ = entry
                if cur < end:
                    self.held = start
                    break
                self.held = None
                exact = self._exact(entry)
                self.voice = ''  # Evidence for one occurrence is consumed once.
                if exact or any(x < b and y > a for x,y in prior + self.masks):
                    continue
                if len(prior)+len(self.masks) >= MAX_SPANS:
                    self.held = start
                    trace['brand_limit'] = True
                    break
                self.masks.append([a,b])
                trace['brand_unconfirmed'] = [a,b]
        if self.held is not None and cur >= self.held:
            cur = self.held
            held = mobile.paint_at(cur, p['epoch'], cur>old, 'committed')
            # A held name can follow an earlier misheard number. The client
            # requires all prior exclusions on every subsequent frame.
            for key in ('unconfirmed_numbers', 'unconfirmed_spans'):
                if key in p:
                    held[key] = p[key]
            p = held
            packet['presentation']['cursor'] = cur
            trace['paint_cursor'] = cur
            trace['brand_pending'] = True
        self.previous = cur
        if self.masks:
            p = dict(p, unconfirmed_spans=sorted(prior + self.masks))
        packet['reading_progress'] = p
