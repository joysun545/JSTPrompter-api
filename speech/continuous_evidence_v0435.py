"""Read-only, layout-independent continuous alignment evidence (shadow only).

Stable exact observations are positional anchors.  A bounded ordinary-edit
suffix can reconnect to them without rewriting ASR, matcher state or cues.
Every query position, including edits, retains a public-bound physical source.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import copy
import json
import math
import re
import unicodedata

from speech.alignment_v0423 import _alignment
from speech.reading_progress_v0423 import _LineMap


@dataclass(frozen=True)
class EvidencePolicy:
    min_anchor_exact: int = 4
    max_anchor_exact: int = 12
    min_exact_support: int = 8
    max_tail_chars: int = 12
    max_forward_growth: int = 8
    max_edit_cost: float = 2.0
    max_edit_operations: int = 2
    min_quality: float = .75
    min_right_exact: int = 2
    min_right_sources: int = 2
    anchor_max_age_sec: float = 3.0
    local_veto_radius_chars: int = 48
    ambiguity_score_margin: float = .8


def _identity(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _native(value):
    if not isinstance(value, (list, tuple)) or not value or value[-1] != 'window':
        return None
    if len(value) == 5:
        if not isinstance(value[0], str) or not value[0]:
            return None
        value = value[1:]
    integer = lambda v: type(v) is int and v >= 0
    if len(value) == 4 and all(integer(v) for v in value[:3]):
        return tuple(value)
    if len(value) == 3 and value[0] == 'captured' and integer(value[1]):
        return tuple(value)
    return None


def _ordinary(mapping):
    """Only one-to-one Han atoms may participate in new edit recovery."""
    values = [False] * len(mapping.canonical)
    for a, b, r0, r1, canonical in mapping.groups:
        raw = mapping.raw[r0:r1]
        if (b-a == len(raw) == len(canonical) == 1
                and '\u3400' <= raw <= '\u9fff'
                and not canonical.isdigit()
                and unicodedata.normalize('NFKC', raw).lower() == canonical):
            values[a] = True
    return values


def _fixed_paths(query, target):
    """Global start, whole query, optional target suffix; no free leading jump."""
    n, m = len(query), len(target)
    costs = [[0.] * (m+1) for _ in range(n+1)]
    back = [[''] * (m+1) for _ in range(n+1)]
    for i in range(1, n+1): costs[i][0], back[i][0] = i*.85, 'i'
    for j in range(1, m+1): costs[0][j], back[0][j] = j*.85, 'd'
    for i in range(1, n+1):
        for j in range(1, m+1):
            same = query[i-1] == target[j-1]
            costs[i][j], back[i][j] = min((
                (costs[i-1][j-1] + (0 if same else 1), '=' if same else 's'),
                (costs[i-1][j]+.85, 'i'), (costs[i][j-1]+.85, 'd')),
                key=lambda item:item[0])
    for end in range(1, m+1):
        i, j, ops = n, end, []
        while i or j:
            op = back[i][j]
            if op in ('=', 's'):
                ops.append((i-1,i,j-1,j,op=='='));i-=1;j-=1
            elif op == 'i':ops.append((i-1,i,j,j,False));i-=1
            elif op == 'd':ops.append((i,i,j-1,j,False));j-=1
            else:break
        yield costs[n][end], end, list(reversed(ops))


class ContinuousEvidenceLedger:
    """A shadow observer. No method assigns a field on a supplied object."""
    def __init__(self, matcher, policy=None, *, expected_session=None, expected_seek=None):
        self.expected_session = expected_session
        self.expected_seek = expected_seek
        self.policy = policy or EvidencePolicy()
        if not isinstance(self.policy, EvidencePolicy):raise TypeError('EvidencePolicy required')
        if expected_session is not None and (not isinstance(expected_session,str) or not expected_session):
            raise ValueError('Expected session must be a nonempty string')
        if expected_seek is not None and (type(expected_seek) is not int or expected_seek<0):
            raise ValueError('Expected seek must be a nonnegative integer')
        self.script = str(matcher.script)
        lines = list(getattr(matcher, 'alignment_lines', getattr(matcher, 'raw_lines', [])))
        raw_script = ''.join(lines)
        self._script_ordinary = _ordinary(_LineMap(raw_script))
        if len(self._script_ordinary) != len(self.script):
            self._script_ordinary = [False] * len(self.script)
        # First release declines editing an authored punctuation-delimited
        # quantity/identifier clause. Thus a unit typo is not detached from its
        # preceding number. This is protection, not a unit/model vocabulary.
        self._protected = set()
        offset = 0
        for part in re.findall(r'[^，。！？；、,:;!?\n]+|[，。！？；、,:;!?\n]', raw_script):
            value = _LineMap(part).canonical
            if any(c.isdigit() or (c.isascii() and c.isalnum()) for c in value):
                self._protected.update(range(offset, offset+len(value)))
            offset += len(value)
        self._seen = set()
        self._known = {}
        self._anchors = {}
        self._committed_exact = {}
        self._history_conflicted = False
        self._scope = self._basis = self._session = None
        self._last_raw = self._last_text = ''
        self._last_cursor = None
        self._issued = None
        self._token = 0
        self._count = 0
        self._last = None
        self._reason = 'initial'

    def reset(self, reason='explicit_reset'):
        self._known.clear();self._anchors.clear();self._committed_exact.clear()
        self._history_conflicted = False
        self._scope = self._basis = self._session = None
        self._last_raw = self._last_text = ''
        self._last_cursor = None
        self._issued = None
        self._last = None
        self._reason = str(reason)
        # Physical event identities remain consumed across reading epochs.

    def before(self, matcher, text, mode='delta', event_id=None):
        self._token += 1
        value = {'token':self._token, 'cursor':matcher.cursor,
                 'raw':matcher.raw_transcript, 'transcript':matcher.transcript,
                 'path':tuple(tuple(op) for op in matcher._path),
                 'text':text, 'mode':mode, 'event_id':copy.deepcopy(event_id),
                 'basis':id(getattr(matcher, 'inner', matcher))}
        self._issued = copy.deepcopy(value)
        return value

    def _external_binding(self, public, native):
        session = public[0] if isinstance(public,(list,tuple)) and len(public)==5 else None
        if self.expected_session is not None and session!=self.expected_session:return False
        if self.expected_seek is not None:
            if native is None or len(native)!=4 or native[0]!=self.expected_seek:return False
        return True

    @staticmethod
    def _floor(matcher):
        return max(int(getattr(matcher, k, 0)) for k in
                   ('_evidence_floor','_prefix_evidence_floor','_context_evidence_floor'))

    def _physical(self, matcher, queries):
        sources = set()
        spans = getattr(matcher, '_source_event_spans', [])
        for query in queries:
            if not 0 <= query < len(matcher.transcript):return None
            owners = [(lo,hi,name) for lo,hi,name in spans if lo <= query < hi]
            if not owners:return None
            for lo,hi,name in owners:
                known = self._known.get(name)
                if (known is None or not 0 <= lo < hi <= len(matcher.transcript)
                        or not known[0] <= query < known[1]):return None
                sources.add(name)
        return sources

    def _remember(self, matcher, matched, now):
        if not getattr(matched, 'advanced', False):return
        cursor = int(matcher.cursor)
        path = list(matcher._path)
        # A parent row-local recovery may replace its _path. Keep the recent
        # exact observation mappings independently: an already committed pair
        # must never silently acquire another manuscript coordinate.
        for op in path:
            q0,q1,t0,t1,exact = op
            if (not exact or q1-q0 != 1 or t1-t0 != 1 or t1>cursor
                    or q0<self._floor(matcher)
                    or matcher.transcript[q0:q1]!=self.script[t0:t1]
                    or self._physical(matcher,[q0]) is None):continue
            if q0 in self._committed_exact and self._committed_exact[q0]!=t0:
                self._history_conflicted = True
            else:self._committed_exact[q0]=t0
        history = 2*(self.policy.max_anchor_exact+self.policy.max_tail_chars)
        qfloor=max(self._floor(matcher),len(matcher.transcript)-history)
        tfloor=max(0,cursor-history)
        self._committed_exact={q:t for q,t in self._committed_exact.items()
                               if q>=qfloor or t>=tfloor}
        # A tentative insertion consumes no new manuscript position. It may
        # be reconsidered in the open tail; exact committed pairs never move.
        while path and path[-1][2] == path[-1][3] == cursor:path.pop()
        if not path or path[-1][3] != cursor:return
        run = []
        for op in reversed(path):
            q0,q1,t0,t1,exact = op
            if (not exact or q1-q0 != 1 or t1-t0 != 1
                    or matcher.transcript[q0:q1] != self.script[t0:t1]):break
            if run and (q1 != run[-1][0] or t1 != run[-1][2]):break
            run.append(tuple(op))
            if len(run) == self.policy.max_anchor_exact:break
        run.reverse()
        for size in range(self.policy.min_anchor_exact, len(run)+1):
            ops = run[-size:];q0,q1=ops[0][0],ops[-1][1];t0,t1=ops[0][2],ops[-1][3]
            if q0 < self._floor(matcher):continue
            if not all(self._script_ordinary[t0:t1]):continue
            ordinary = _ordinary(_LineMap(matcher.raw_transcript))
            if len(ordinary) != len(matcher.transcript) or not all(ordinary[q0:q1]):continue
            witnesses = self._physical(matcher, range(q0,q1))
            if witnesses is None or len(witnesses) < 2:continue
            key=(q0,q1,t0,t1)
            self._anchors.setdefault(key, {'q0':q0,'q1':q1,'t0':t0,'t1':t1,
                'operations':ops, 'time':float(now)})

    def _competing(self, matcher, query, t0, t1, count, cost, quality):
        p=self.policy;pad=len(query)-1
        lo=max(0,t0-p.local_veto_radius_chars-pad)
        hi=min(len(self.script),t1+p.local_veto_radius_chars+pad)
        score=count-cost*1.3+quality*2
        for other_cost,a,b,ops in _alignment(query,self.script[lo:hi]):
            a+=lo;b+=lo
            if (a,b)==(t0,t1):continue
            if not ops or not ops[-1][4]:continue
            real=sum(bool(op[4]) for op in ops)
            q=real/max(len(query),b-a,1)
            if (real >= p.min_exact_support and
                    real-other_cost*1.3+q*2 >= score-p.ambiguity_score_margin):return True
        return False

    def _propose(self, matcher, matched, before, now, current_source):
        p=self.policy;transcript=matcher.transcript;query_ordinary=_ordinary(_LineMap(matcher.raw_transcript))
        if len(query_ordinary) != len(transcript):return None
        if self._history_conflicted:return None
        candidates=[]
        for anchor in self._anchors.values():
            q0,qa,t0,ta=(anchor[k] for k in ('q0','q1','t0','t1'))
            if (not 0 <= now-anchor['time'] <= p.anchor_max_age_sec
                    or q0 < self._floor(matcher) or not 0 < len(transcript)-qa <= p.max_tail_chars
                    or ta > before['cursor'] or not all(query_ordinary[q0:])):continue
            tail=transcript[qa:]
            target=self.script[ta:min(len(self.script),ta+len(tail)+p.max_edit_operations)]
            for cost,size,relative in _fixed_paths(tail,target):
                end=ta+size
                if (not 0 < cost <= p.max_edit_cost or end < matcher.cursor
                        or end-before['cursor'] > p.max_forward_growth
                        or not relative or not relative[-1][4]
                        or not all(self._script_ordinary[t0:end])):continue
                tailops=[(qa+a,qa+b,ta+c,ta+d,exact) for a,b,c,d,exact in relative]
                edits=[op for op in tailops if not op[4]]
                if len(edits)>p.max_edit_operations:continue
                if any(any(t in self._protected for t in range(c,d)) or
                       (c==d and (c in self._protected or c-1 in self._protected))
                       for a,b,c,d,exact in edits):continue
                operations=anchor['operations']+tailops
                support,conflicts=matcher._supported(operations)
                if conflicts:continue
                pairs=set(support);count=len({t for _,t in pairs})
                quality=count/max(len(transcript)-q0,end-t0,1)
                if count<p.min_exact_support or quality<p.min_quality:continue
                # Preserve every true pair already committed in this tail.
                locked={(op[0],op[2]) for op in matcher._path if op[4]
                        and op[1]-op[0]==op[3]-op[2]==1 and ta<=op[2]<matcher.cursor}
                if not locked <= pairs:continue
                historical={(q,t) for q,t in self._committed_exact.items()
                            if q0<=q<len(transcript) or t0<=t<end}
                if not historical <= pairs:continue
                witnesses=self._physical(matcher,range(q0,len(transcript)))
                if witnesses is None:continue
                last_edit=max(i for i,op in enumerate(tailops) if not op[4])
                right=tailops[last_edit+1:]
                if (len(right)<p.min_right_exact or any(not op[4] for op in right)
                        or not right[-1][0]>=len(before['transcript'])):continue
                right_sources=self._physical(matcher,[op[0] for op in right])
                if right_sources is None or len(right_sources)<p.min_right_sources or current_source not in right_sources:continue
                if end==matcher.cursor:
                    old_support = int(getattr(matched,'controller_evidence_chars',0))
                    if (not matched.advanced or not 0 < old_support < p.min_exact_support
                            or count <= old_support):continue
                    kind='evidence_reconnect'
                else:kind='read_recovery'
                query=transcript[q0:]
                if self._competing(matcher,query,t0,end,count,cost,quality):continue
                candidates.append({'kind':kind,'candidate_cursor':end,
                    'anchor_span':[t0,ta],'anchor_query_span':[q0,qa],
                    'query_span':[q0,len(transcript)],'target_span':[t0,end],
                    'operations':operations,'exact_support':count,'cost':cost,
                    'quality':quality,'fresh_support':sum(q>=len(before['transcript']) for q,t in pairs),
                    'right_exact':len(right),'post_edit_witness_ids':sorted(right_sources),
                    'witness_ids':sorted(witnesses),'capture_time_sec':float(now),
                    'external_session_bound':self.expected_session is not None,
                    'external_seek_bound':self.expected_seek is not None,
                    'fully_external_bound':self.expected_session is not None and self.expected_seek is not None})
        if not candidates:return None
        candidates.sort(key=lambda v:(-v['candidate_cursor'],-v['exact_support'],v['cost']))
        best=candidates[0]
        # Different anchored endpoints with comparable evidence are not a
        # license to select the furthest manuscript location.
        score=lambda v:v['exact_support']-v['cost']*1.3+v['quality']*2
        if any(v['candidate_cursor']!=best['candidate_cursor'] and
               score(v)>=score(best)-p.ambiguity_score_margin for v in candidates[1:]):return None
        return best

    def observe(self, matcher, matched, before, inference_event=None, *, now=0.0,
                active=True, paused=False, resume_guard=False, basis_id=None):
        self._last=None
        if not math.isfinite(float(now)):
            self.reset('invalid_time');return None
        if not active or paused or resume_guard:
            self.reset('pause_or_resume');return None
        basis=id(getattr(matcher,'inner',matcher)) if basis_id is None else basis_id
        if self._basis is not None and basis!=self._basis:self.reset('reading_basis_changed')
        if self._last_cursor is not None and matcher.cursor<self._last_cursor:self.reset('reading_cursor_rebased')
        event=inference_event if isinstance(inference_event,dict) else None
        if event is None:
            self._reason='buffer_no_new_evidence';return None
        if (event.get('is_final') or event.get('kind') in ('endpoint','stop')
                or event.get('text_mode','delta')!='delta'):
            self.reset('boundary_or_revision');return None
        # The real service does not call matcher.add_event for an empty
        # model window. Authenticate its public snapshot and consume its ID,
        # while contributing neither query ownership nor new proof.
        if before is None and event.get('asr_delta', event.get('text')) == '':
            pub = event.get('event_id');native = _native(pub)
            session = pub[0] if isinstance(pub,(list,tuple)) and len(pub)==5 else None
            key = (session,native)
            if (native is None or not self._external_binding(pub,native) or event.get('kind')!='window'
                    or event.get('transcript')!=matcher.raw_transcript
                    or (self._last_raw and matcher.raw_transcript!=self._last_raw)):
                self.reset('unbound_empty_window');return None
            if key in self._seen:
                self._reason='duplicate_empty_window';return None
            self._seen.add(key)
            if ((self._scope is not None and native[:-2]!=self._scope)
                    or (self._session is not None and session!=self._session)):
                self.reset('empty_window_generation_changed');return None
            self._reason='empty_window_no_new_evidence';return None
        if before is None or self._issued is None or before!=self._issued:
            self.reset('missing_model_observation');return None
        snap=self._issued;self._issued=None
        native=_native(snap['event_id']);public=_native(event.get('event_id'))
        pub=event.get('event_id');session=pub[0] if isinstance(pub,(list,tuple)) and len(pub)==5 else None
        key=(session,native)
        if key in self._seen:
            self._reason='duplicate_event';return None
        self._seen.add(key)
        if (native is None or native!=public or not self._external_binding(pub,native) or snap['mode']!='delta' or event.get('kind')!='window'
                or event.get('asr_delta',event.get('text'))!=snap['text']
                or not isinstance(snap['text'],str)
                or matcher.raw_transcript!=snap['raw']+snap['text']
                or event.get('transcript')!=matcher.raw_transcript
                or not matcher.transcript.startswith(snap['transcript'])
                or snap['basis']!=id(getattr(matcher,'inner',matcher))
                or matched is None or getattr(matched,'cursor',None)!=matcher.cursor
                or bool(getattr(matched,'advanced',False))!=(matcher.cursor>snap['cursor'])):
            self.reset('unbound_or_revised_event');return None
        if self._session is not None and session!=self._session:
            self.reset('session_changed')
        scope=native[:-2]
        if self._scope is not None and scope!=self._scope:self.reset('source_generation_changed')
        if self._last_raw and (not snap['raw'].startswith(self._last_raw) or not snap['transcript'].startswith(self._last_text)):
            self.reset('nonappend_transcript')
        self._basis,self._scope,self._session=basis,scope,session
        self._last_raw,self._last_text=matcher.raw_transcript,matcher.transcript
        self._last_cursor=matcher.cursor
        fresh=max(0,int(getattr(matcher,'last_event_fresh_chars',0)))
        if not fresh:
            self._reason='empty_window_no_new_evidence';return None
        if len(matcher.transcript)-len(snap['transcript'])!=fresh:
            self.reset('fresh_span_mismatch');return None
        source=_identity(snap['event_id'])
        self._known[source]=(len(snap['transcript']),len(matcher.transcript))
        retained={name for lo,hi,name in matcher._source_event_spans}
        self._known={name:span for name,span in self._known.items() if name in retained}
        self._anchors={k:v for k,v in self._anchors.items()
                       if 0<=now-v['time']<=self.policy.anchor_max_age_sec
                       and v['q0']>=self._floor(matcher)}
        proof=self._propose(matcher,matched,snap,float(now),source)
        self._remember(matcher,matched,float(now))
        self._last=copy.deepcopy(proof)
        if proof is not None:self._count+=1;self._reason='qualified_shadow_proof'
        else:self._reason='no_qualified_continuous_proof'
        return copy.deepcopy(proof)

    def diagnostics(self):
        return {'mode':'shadow_only','external_session_bound':self.expected_session is not None,
                'external_seek_bound':self.expected_seek is not None,
                'fully_external_bound':self.expected_session is not None and self.expected_seek is not None,
                'proof_count':self._count,'reason':self._reason,
                'last_proof':copy.deepcopy(self._last),'policy':asdict(self.policy),
                'historical_exact_pairs':len(self._committed_exact),
                'history_conflicted':self._history_conflicted}
