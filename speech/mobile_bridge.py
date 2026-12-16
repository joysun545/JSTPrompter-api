"""Extra evidence for adjacent phrases, enabled only for mobile protocol 16."""
import json

from speech.alignment_v0433 import WebTextAlignmentV0433
from speech.lexical_paint import _ordinary
from speech.mobile_continuity import _NEGATIONS

# Only paired with literal neighbours. These are not global replacements.
PAIRS = ('得的地', '它他她', '放方', '再在', '做作', '已以')
DENY = '无勿非没不别未禁否莫拒免'


def safe_han(text):
    return _ordinary(text) and not any(c in text for c in DENY)


def negated(left):
    return (any(c in left[-3:] for c in DENY)
            or left.endswith(_NEGATIONS+('取消','避免','难以','暂缓')))


def sounds_alike(a,b):
    return any(a in group and b in group for group in PAIRS)


class AdjacentMatcher(WebTextAlignmentV0433):
    # (window ID, delta) of at most six successive voiced packets.
    recent = ()

    def note_window(self, identity, delta, rms, full):
        if not full or not delta or not .007 <= rms <= 1 or not self._window_identity(identity):
            self.recent = ()
            return
        if self.recent:
            prior = self.recent[-1][0]
            if prior[:-2] != identity[:-2] or prior[-2]+3 != identity[-2]:
                self.recent = ()
        self.recent = (*self.recent[-5:], (identity,delta,rms))

    pending_start = pending_end = 0
    skipped_tail = None

    def add_event(self, text, mode="delta", event_id=None):
        before = self.cursor
        result = super().add_event(text, mode=mode, event_id=event_id)
        self.check_tail(before)
        candidate = getattr(result, 'recovery_candidate', None)
        if result.advanced and candidate and candidate.get('adjacent_mobile'):
            self.pending_start = self.cursor
            self.pending_end = self.ends[candidate['row']]
        if self.cursor >= self.pending_end:
            self.pending_end = 0
        return result

    def check_tail(self, before):
        # The continuous observer can accept a new row after add_event.
        # Check its independent advance against exactly the same tail.
        if before is None or not self.pending_start <= before < self.pending_end or self.cursor <= before:
            return
        last = min(self.cursor, self.pending_end)
        start = len(self.transcript)-(self.cursor-before)
        query = self.transcript[start:start+last-before]
        target = self.script[before:last]
        if (len(query) != len(target) or negated(self.transcript[:start])
                or any(a != b and not sounds_alike(a,b) for a,b in zip(query,target))):
            self.skipped_tail = (before,last)
        if self.cursor >= self.pending_end:
            self.pending_end = 0

    def _verified_tail(self, before, item):
        if item['end'] <= before:
            return False
        # A new bridge cannot lend confidence to a negation or quantity
        # that substitutes the remaining syllables, even across windows.
        last = min(self.pending_end, item['end'])
        path = [(q, t) for q, qq, t, tt, _ in item['operations']
                if before <= t < last and qq == q+1 and tt == t+1]
        if [t for _, t in path] != list(range(before, last)):
            return False
        q0 = path[0][0]
        return (not negated(self.transcript[:q0]) and
                all(q == q0+j and (self.transcript[q] == self.script[t]
                                  or sounds_alike(self.transcript[q],self.script[t]))
                    for j, (q,t) in enumerate(path)))

    def seek(self, index):
        self.skipped_tail = None
        self.pending_end = 0
        self.recent = ()
        super().seek(index)

    def endpoint_boundary(self):
        self.recent = ()
        super().endpoint_boundary()

    def _recovery_candidates(self, before):
        candidates = super()._recovery_candidates(before)
        if before < self.pending_end:
            return [c for c in candidates if self._verified_tail(before, c)]
        if candidates or not self._short_transition_active or len(self.recent) < 2:
            return candidates
        current = self._line_for(before)
        if (current+1 == len(self.starts) or self.recent[-1][2] < .012
                or list(self.recent[-1][0]) != json.loads(self._short_transition_source)):
            return []
        # Test only the exact expected row start. Do not search later lines
        # or accept an isolated word near another occurrence.
        start, middle = self.starts[current], self.ends[current]
        if not 3 <= middle-start <= 8 or not start <= before < middle:
            return []
        heard = ''.join(x[1] for x in self.recent)
        floor = max(self._evidence_floor,self._prefix_evidence_floor,self._context_evidence_floor)
        for end in range(middle+2, min(self.ends[current+1],middle+5)+1):
            size = end-start
            q = len(self.transcript)-size
            if q < floor or size <= self.last_event_fresh_chars or len(heard) < size:
                continue
            target = self.script[start:end]
            query = self.transcript[q:]
            if (not safe_han(target) or not safe_han(query) or query != heard[-size:]
                    or not self.raw_transcript.endswith(query) or negated(self.raw_transcript[:-size])
                    or not all(self._short_transition_script_ordinary[start:end])
                    or self.script.find(target) != self.script.rfind(target)
                    or (target != query and query in self.script)):
                continue
            edits = [i for i,(a,b) in enumerate(zip(query,target)) if a != b]
            if (len(edits)>1 or query[-2:] != target[-2:]
                    or any(i == 0 or start+i < before or not sounds_alike(query[i],target[i]) for i in edits)):
                continue
            operations = [(q+i,q+i+1,start+i,start+i+1,i not in edits) for i in range(size)]
            support, conflicts = self._supported(operations)
            owners = self._window_witnesses(support)
            if conflicts or len(support)<5 or not owners or len(owners)<2:
                continue
            if self._short_transition_source not in owners:
                continue
            score = len(support)-1.3*len(edits)+2*len(support)/size
            return [dict(row=current+1,start=start,end=end,query_start=q,support=len(support),
                         quality=len(support)/size,cost=len(edits),score=score-.8,evidence_score=score,
                         operations=operations,conflicts=[],anchored_current_row=False,
                         adjacent_mobile=True,physical_witnesses=len(owners))]
        return []
