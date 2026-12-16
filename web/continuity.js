// Sample time for matching, monotonic browser time for network and rendering.
// Streaming totals cover the full take even after the detailed trace rolls over.
const quantile = values => {
  const xs=values.filter(Number.isFinite).sort((a,b)=>a-b);
  return xs.length ? xs[Math.ceil(.95*xs.length)-1] : null;
};
const actions=new Set(['recent_phrase_repeat','unique_reread','verified_live_anchor',
  'unique_forward','verified_after_repeat','unverified_after_repeat']);

export class Continuity {
  constructor() {
    this.summary={manualRequests:0,manualApplied:0,autoRecoveries:0,recentRepeats:0,
      deliberateRewinds:0,independentAnchors:0,maxCursorStep:0,maxCursorStepSeq:null,
      longestNoProgressMs:0,longestNoProgressSeq:null,longestLiveMismatchMs:0,
      longestResumeGapMs:null,longestResumeGapSeq:null,longestRecoveryMs:null,maxPendingPackets:0,peakCaptureDriftMs:0};
    this.events=[];
    this.dropped=0;
    this.prev=null;
    this.run=null;
  }

  log(kind,p,fields={}) {
    if(this.events.length>=96){this.events.shift();this.dropped++;}
    this.events.push({kind,seq:p.seq,sampleEndMs:p.sampleEndMs,atMs:p.dispatchedMs,...fields});
  }

  manual(accepted,seq,index,atMs) {
    this.summary[accepted?'manualApplied':'manualRequests']++;
    this.log(accepted?'seekApplied':'seekRequest',{seq,dispatchedMs:atMs},{guide:index});
    this.prev=this.run=null;
  }

  record(p,action,reset) {
    const m=this.summary;
    if(actions.has(action)) p.followAction=action;
    m.maxPendingPackets=Math.max(m.maxPendingPackets,p.pendingPackets||0);
    m.peakCaptureDriftMs=Math.max(m.peakCaptureDriftMs,p.captureDriftMs||0);
    if(p.suppressed || !Number.isSafeInteger(p.cursor))return;
    const prev=this.prev, at=p.sampleEndMs;
    if(reset || !prev || p.cursor<prev.cursor) {
      if(prev && p.cursor<prev.cursor && action==='unique_reread') {
        m.deliberateRewinds++;
        this.log('distantRewind',p,{from:prev.cursor,to:p.cursor});
      }
      this.prev={cursor:p.cursor,at};
      this.run=null;
      return;
    }
    const step=p.cursor-prev.cursor;
    if(step>0) {
      if(prev.sawDelta && at-prev.at>(m.longestResumeGapMs||0)) {
        m.longestResumeGapMs=at-prev.at;
        m.longestResumeGapSeq=p.seq;
      }
      if(step>m.maxCursorStep) {
        m.maxCursorStep=step;m.maxCursorStepSeq=p.seq;
      }
      if(this.run?.offered) {
        const waitMs=at-this.run.first;
        m.autoRecoveries++;
        m.longestRecoveryMs=Math.max(m.longestRecoveryMs||0,waitMs);
        this.log('autoResume',p,{waitMs,from:prev.cursor,to:p.cursor,repeat:this.run.repeat});
      }
      if(action==='verified_live_anchor' || action==='unique_forward' || action==='verified_after_repeat')
        m.independentAnchors++;
      this.prev={cursor:p.cursor,at};
      this.run=null;
      return;
    }
    // Include intervening pauses but never the trailing silence after the
    // last recognition result. Measure continuous live evidence separately.
    if(p.deltaChars)prev.sawDelta=true;
    if(p.deltaChars && at-prev.at>m.longestNoProgressMs) {
      m.longestNoProgressMs=at-prev.at;
      m.longestNoProgressSeq=p.seq;
    }
    if(p.endpoint || (this.run && at-this.run.last>1500)) this.run=null;
    if(p.endpoint || !p.live || !p.deltaChars)return;
    if(!this.run)this.run={first:at,last:at,repeat:false,offered:false};
    this.run.last=at;
    m.longestLiveMismatchMs=Math.max(m.longestLiveMismatchMs,at-this.run.first);
    if(p.repairOffered && !this.run.offered) {
      this.run.offered=true;
      this.log('stationary',p,{cursor:p.cursor,firstMs:this.run.first});
    }
    if(action==='recent_phrase_repeat' && !this.run.repeat) {
      this.run.repeat=true;
      m.recentRepeats++;
      this.log('possibleRepeat',p,{cursor:p.cursor});
    }
  }

  snapshot(packets,visual) {
    const paint=new Map(packets.map(p=>[p.seq,p.receiveMs]));
    const recentPaint=visual.filter(e=>e.kind==='paint' && paint.has(e.seq))
        .map(e=>e.atMs-paint.get(e.seq)).filter(n=>n>=0);
    const maxPaintBatch=visual.reduce((best,e)=>e.kind==='paint' && e.newLetters>best ? e.newLetters : best,0);
    return {...this.summary,events:this.events.slice(),droppedEvents:this.dropped,
      recent:{maxPaintBatch,packets:packets.length,queueP95Ms:quantile(packets.map(p=>p.queueMs)),
        roundTripP95Ms:quantile(packets.map(p=>p.roundTripMs)),
        paintP95Ms:quantile(recentPaint)}};
  }
}
