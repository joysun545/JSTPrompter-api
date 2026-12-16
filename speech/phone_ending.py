"""Validate a delayed last syllable without using a pause as a turn signal."""
from speech.lexical_paint import _ordinary
from speech.tail_paint import _identity


def _live(packet, generation, samples):
    events = packet['asr_events']
    if len(events) != 1 or packet['endpoint'] or packet['controller_evidence_suppressed']:
        return None
    e = events[0]
    owner = _identity(packet, e)
    if (owner and owner[1] == generation and owner[3] == 'window'
            and e['input_samples'] == e['captured_samples'] == samples and not e['padding_samples']
            and e['capture_time_sec'] == packet['capture_time_sec']
            and e['asr_delta'] == packet['asr_delta'] and e['transcript'].endswith(e['asr_delta'])
            and packet['controller']['speech_active'] and packet.get('trusted_match')
            and packet.get('fresh_match') and packet.get('matcher_advanced')
            and packet.get('matcher_confidence', 0) >= .8):
        return e


def _prefix_matches(target, heard, *, turning=False):
    # Only an interior adverbial particle may differ. Never relax the final pair.
    if len(target) != len(heard) or not _ordinary(target) or not _ordinary(heard):
        return False
    different = [i for i, (a,b) in enumerate(zip(target, heard)) if a != b]
    if not different:
        return True
    i = different[0]
    return len(different) == 1 and 0 < i <= len(target)-(1 if turning else 2) and target[i] == '地' and heard[i] == '的'


class PhoneEnding:
    def __init__(self, layout):
        self.last = len(layout.ends)-1
        self.total = len(layout.script)
        self.prefix = layout.norm_lines[-1][:-1]
        self.enabled = True
        self.proof = None
        self.recent = None

    def pace(self, mobile, packet, prev):
        # Only during actual fresh speech. Cap even a two-line lag at one turn.
        p = packet['reading_progress']
        end = p['cursor']
        row = mobile.layout.row_for(max(0, end-1))
        if (not self.enabled or prev != mobile.guide or mobile.mode or mobile.gaps
                or not self.last-1 <= row <= self.last or not 1 <= row-prev <= 2
                or not p['advanced'] or not p['fresh'] or p['source'] != 'committed'
                or p.get('unconfirmed_numbers') or packet['recognition_pos'] != end
                or packet['reading_cursor'] != end or packet['follow_recovery']['following_local']
                or packet['presentation']['action'] != 'base'
                or not _live(packet, mobile.generation, mobile.window_samples)):
            return
        literal = mobile.script[mobile.layout.starts[row]:end]
        if (len(literal) < 3 or not _prefix_matches(literal, packet["transcript"][-len(literal):], turning=True)
                or mobile.script.find(literal) != mobile.script.rfind(literal)):
            return
        mobile.guide += 1
        mobile.reason = 'final_row_catchup'

    def _confirm(self, mobile, packet, prior):
        if not prior or packet['recognition_pos'] != self.total or packet['reading_cursor'] != self.total:
            return False
        seq, time, generation, epoch, transcript = prior
        events = packet['asr_events']
        candidate = packet['candidate']
        glyph = mobile.script[-1]
        if (not 1 <= len(events) <= 2 or not packet['controller_evidence_suppressed']
                or packet['reading_progress']['epoch'] != epoch or mobile.generation != generation+1
                or not 0 < packet['seq']-seq <= 3 or not 0 < packet['capture_time_sec']-time <= .61
                or not packet.get('matcher_advanced') or packet.get('matcher_confidence') != 1
                or packet.get('matcher_reason') != 'anchored_short_continuation_v0423'
                or candidate['start'] != self.total-1 or candidate['end'] != self.total
                or candidate.get('confidence') != 1 or candidate.get('rejection')
                or packet['asr_delta'] != glyph or packet['transcript'] != transcript+glyph):
            return False
        # The service may flush with an empty real window and a padded endpoint
        # at the same sequence number. No other text may share that reply.
        for event in events:
            owner = _identity(packet, event)
            final = event is events[-1]
            if (not owner or owner[1] != generation or owner[3] != ('endpoint' if final else 'window')
                    or event['capture_time_sec'] != packet['capture_time_sec']
                    or event['asr_delta'] != (glyph if final else '')
                    or event['transcript'] != (packet['transcript'] if final else transcript)):
                return False
        return True

    def apply(self, mobile, packet, trace, conflict):
        p = packet['reading_progress']
        wire = packet['presentation']
        if (not self.enabled or conflict or mobile.mode or mobile.gaps or p['reset']
                or p.get('unconfirmed_numbers') or packet['follow_recovery']['following_local']
                or packet['follow_recovery'].get('atomic_quantity_gate')
                or wire['action'] != 'base' or wire.get('failure')):
            self.proof = self.recent = None
            return
        if not packet['asr_events']:
            return
        prior, self.proof = self.proof, None
        recent, self.recent = self.recent, None
        if packet['endpoint']:
            if (wire['visible_index'] != self.last or p['cursor'] != self.total-1
                    or not self._confirm(mobile, packet, prior)):
                return
            # Use the existing pending-paint mechanism to keep the final frame
            # on subsequent silence ticks. Recognition and cue state stay intact.
            mobile.preview = mobile.paint_at(self.total, p['epoch'], True, 'committed')
            updated = dict(mobile.preview)
            if p.get('unconfirmed_spans'):
                updated['unconfirmed_spans'] = p['unconfirmed_spans']
            packet['reading_progress'] = updated
            wire['cursor'] = trace['paint_cursor'] = self.total
            trace['reason'] = 'confirmed_last_glyph'
            return
        event = _live(packet, mobile.generation, mobile.window_samples)
        if (not event or not p['advanced'] or not p['fresh'] or p['source'] != 'committed'
                or packet['recognition_pos'] != p['cursor'] or packet['reading_cursor'] != p['cursor']
                or not _ordinary(packet['asr_delta'])):
            return
        seq = packet['seq']
        transcript = packet['transcript']
        if event['window_rms'] >= .012:
            self.recent = seq, mobile.generation, p['epoch'], transcript, packet['asr_delta']
        if (not recent or wire['visible_index'] != self.last or p['cursor'] != self.total-1
                or not 3 <= len(self.prefix) <= 12 or not _ordinary(mobile.script[-1])
                or mobile.script.find(self.prefix) != mobile.script.rfind(self.prefix)
                or recent[:3] != (seq-3, mobile.generation, p['epoch'])
                or transcript != recent[3] + packet['asr_delta']
                or not _prefix_matches(self.prefix, (recent[4]+packet['asr_delta'])[-len(self.prefix):])):
            return
        self.proof = seq, packet['capture_time_sec'], mobile.generation, p['epoch'], transcript
