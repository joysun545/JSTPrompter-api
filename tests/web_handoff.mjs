// The DOM/font mocks below are the frozen responsive harness; these tests
// validate protocol, guide-only rendering and color equivalence, not a webcam.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {SpeechFollower as FrozenSpeechFollower} from '../web/speech.js';
import {SpeechFollower, PRESENTATION_PROTOCOL} from '../web/speech-presentation-v04310.js';
import {Prompter as ImportedPrompter} from '../web/prompter-presentation.js';
import {Prompter as ImportedFrozenPrompter} from '../web/prompter.js';
const root=new URL('../',import.meta.url);
function harness(script, projected=true) {
  let width=1000,clock=100,changes=0,styleReads=0,rectReads=0;
  class Classes {constructor(){this.items=new Set();}add(...v){v.forEach(x=>this.items.add(x));}remove(x){this.items.delete(x);}contains(x){return this.items.has(x);}toggle(x,v){const yes=v===undefined?!this.items.has(x):!!v;if(yes)this.items.add(x);else this.items.delete(x);return yes;}}
  class Element {
    constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.parentElement=null;this.classList=new Classes();this._text='';this.style={setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}};}
    set className(v){this.classList.items=new Set(v.split(/\s+/u));}get className(){return [...this.classList.items].join(' ');}
    append(...nodes){nodes.forEach(n=>{n.parentElement=this;this.children.push(n);});}
    replaceChildren(...nodes){this.children.forEach(n=>n.parentElement=null);this.children=[];this._text='';this.append(...nodes);}
    set textContent(v){this.children=[];this._text=String(v);}get textContent(){return this.children.length?this.children.map(n=>n.textContent).join(''):this._text;}
    setAttribute(){}addEventListener(){}removeEventListener(){}
    get clientWidth(){return width;}get clientHeight(){return 400;}
    get offsetTop(){return this.parentElement?this.parentElement.children.indexOf(this)*this.offsetHeight:0;}
    get offsetHeight(){return this.classList.contains('js-prompt-line')?parseFloat(computed(this).fontSize)*1.7:400;}
    get nextElementSibling(){if(!this.parentElement)return null;return this.parentElement.children[this.parentElement.children.indexOf(this)+1]||null;}
    getBoundingClientRect(){rectReads++;const size=parseFloat(computed(this).fontSize);let units=0;for(const c of Array.from(this.textContent)){if(/\p{M}/u.test(c))continue;units+=/[\p{P}\x00-\x7f]/u.test(c)?.55:1;}return {width:units*size+Math.max(0,Array.from(this.textContent).length-1)*size*.014};}
  }
  const document={createElement:t=>new Element(t),fullscreenElement:null,addEventListener(){},removeEventListener(){},fonts:{addEventListener(){},removeEventListener(){}}};
  function computed(element){let parent=element;while(parent&&!parent.classList.contains('js-prompt-screen'))parent=parent.parentElement;let size=Number.parseFloat(parent?.style['--prompt-size'])||32;if(document.fullscreenElement)size=Math.max(25.6,size);size=Number.parseFloat(parent?.style['--prompt-effective-size'])||size;return {fontSize:size+'px',fontFamily:'Test',fontWeight:'720',letterSpacing:size*.014+'px',paddingLeft:element.classList.contains('js-prompt-reel')?'14px':'0px',paddingRight:element.classList.contains('js-prompt-reel')?'14px':'0px'};}
  const sandbox={console,document,getComputedStyle:element=>{styleReads++;return computed(element);},window:{addEventListener(){},removeEventListener(){}},navigator:{sendBeacon(){}},
    ResizeObserver:class{constructor(fn){this.callback=fn;}observe(){}disconnect(){}},crypto:{randomUUID:()=> 'test-layout'},
    requestAnimationFrame:()=>1,cancelAnimationFrame(){},setTimeout:()=>1,clearTimeout(){},performance:{now:()=>clock},Blob,fetch:async()=>({ok:true,json:async()=>({active:true})})};
  vm.createContext(sandbox);
  const layout=fs.readFileSync(new URL('web/row-layout.js',root),'utf8').replaceAll('export ','');
  const prompter=fs.readFileSync(new URL('web/prompter.js',root),'utf8').replace(/^import .*row-layout.js.*\n/u,'').replaceAll('export ','');
  const presentation=fs.readFileSync(new URL('web/prompter-presentation.js',root),'utf8')
    .replace(/^import .*\n/gu,'').replace(/^export \* .*\n/gmu,'')
    .replace('export class Prompter extends FrozenPrompter','class ProjectedPrompter extends Prompter');
  vm.runInContext(layout+'\n'+prompter+'\n'+presentation+
    '\nglobalThis.FrozenPrompterClass=Prompter;globalThis.PrompterClass='+
    (projected?'ProjectedPrompter':'Prompter')+';',sandbox);
  const host=new Element('div'),p=new sandbox.PrompterClass(host,{onChange:()=>changes++});p.setScript(script,'测试');p.setOptions({mode:'speech'});
  return {p,document,host,sandbox,metrics:()=>({styleReads,rectReads}),resetMetrics:()=>{styleReads=0;rectReads=0;},changes:()=>changes,width:v=>{width=v;p.resize.callback();},clock:v=>{clock=v;},measured:row=>{p.measureLine.textContent=row;return p.measureLine.getBoundingClientRect().width;}};
}

const SCRIPT='清晨微风轻拂窗边，远处山色格外清晰，随后我们沿路返回。';
const HASH='a'.repeat(64), PROOF='b'.repeat(64);
const clone=value=>JSON.parse(JSON.stringify(value));
function wire(projected=true, lines=null) {
  const h=harness(lines?lines.join(''):SCRIPT,projected),p=h.p;
  if(lines)assert.deepEqual(Array.from(p.lines),lines);
  else assert.equal(p.lines.length,3);
  const events=[];
  const F=projected?SpeechFollower:FrozenSpeechFollower;
  const f=new F({onMatch:(index,frame)=>{
      events.push(['match',index]);
      if(frame)p.followPresentation(index,frame);else p.follow(index);
    },onProgress:value=>{events.push(['progress',clone(value)]);p.followProgress(value);},
    onTranscript:value=>events.push(['transcript',value])});
  const session={id:'unit',displayIndex:0,lineCount:p.lines.length,lines:Array.from(p.lines),
    readingProgress:null,seekPending:0,requestedIndex:null,transcript:'',queue:[],seq:0,stopping:false};
  f.session=session;f.running=true;f.drain=async()=>{};
  let lastRevision=p.seekRevision,lastIndex=p.index,lastLines=p.lines;
  p.onChange=value=>{
    const force=Number.isInteger(value.seekRevision)&&value.seekRevision!==lastRevision;
    if(value.lines!==lastLines||value.index!==lastIndex||force)f.seek(value.index,{force});
    lastRevision=value.seekRevision;lastIndex=value.index;lastLines=value.lines;
  };
  p.setPlaying(true);
  let validations=0;
  const valid=f.validReadingProgress;
  f.validReadingProgress=function(...args){validations++;return valid.apply(this,args);};
  return {...h,f,session,events,validations:()=>validations};
}
function progress(w,{epoch='unit:0:0',cursor=15,row=1,count=7,fresh=true,reset=false}={}) {
  return {epoch,cursor,line_index:row,raw_char_count:count,
    raw_line_length:Array.from(w.session.lines[row]).length,
    advanced:fresh,fresh,reset,source:fresh?'committed':'hold'};
}
function packet(w,{seq=0,base=0,visible=base,action='base',green,epoch,
                   proof=action==='grant'||action==='hold'?PROOF:null,event}={}) {
  green=green||progress(w,{epoch:epoch||'unit:0:0'});
  const identity=event||(proof?['unit',Number(green.epoch.split(':')[1]),1,1,'window']:null);
  const result={seq,text_mode:'delta',transcript:'清晨微风',asr_delta:'山色格外清',
    display_line_index:base,reading_cursor:green.cursor,reading_progress:green,
    controller_tick:true,inference_update:true,endpoint:false,controller_evidence_suppressed:false,
    controller:{speech_active:true,resume_guard:false,fresh_match:green.fresh,
      trusted_match:false,switched:false,transition_count_this_update:0,cue_state:'PREPARE_NEXT'},
    asr_events:[{event_id:identity,kind:'window',is_final:false,asr_delta:'山色格外清'}]};
  result.presentation={protocol:PRESENTATION_PROTOCOL,enabled:true,grant_enabled:true,failure:null,session_id:'unit',
    seek_count:Number(green.epoch.split(':')[1]),epoch:green.epoch,seq,
    line_count:w.session.lineCount,layout_key:JSON.stringify(w.session.lines),layout_hash:HASH,
    base_line_index:base,visible_index:visible,cursor:green.cursor,
    reset:action==='epoch_reset',action,proof_id:proof,event_id:identity};
  return result;
}
function feed(w,value,options) {
  w.session.seq=value.seq+1;
  w.f.deliver(w.session,clone(value),options);
}
function legacy(value){const copy=clone(value);delete copy.presentation;return copy;}
function colors(w){return Array.from(w.p.reel.children,node=>
  Array.from(node.children,c=>c.classList.contains('is-read')));}
function equalColors(a,b){assert.deepEqual(colors(a),colors(b));
  assert.deepEqual(clone(a.p.readingProgress),clone(b.p.readingProgress));
  assert.equal(a.p.reel.children.flatMap(x=>x.children).filter(x=>x.classList.contains('is-reading')).length,0);}
function seed(w){feed(w,packet(w,{seq:0,green:progress(w,{cursor:8,row:0,count:9,reset:true})}));}
function grant(w){return packet(w,{seq:1,visible:1,action:'grant'});}

function inheritedValidatorsAndPaintAreUntouched() {
  assert.equal(SpeechFollower.prototype.validReadingProgress,FrozenSpeechFollower.prototype.validReadingProgress);
  assert.equal(ImportedPrompter.prototype.followProgress,ImportedFrozenPrompter.prototype.followProgress);
  assert.equal(ImportedPrompter.prototype.paintReading,ImportedFrozenPrompter.prototype.paintReading);
  const w=wire();const c=w.sandbox;
  assert.equal(c.PrompterClass.prototype.followProgress,c.FrozenPrompterClass.prototype.followProgress);
  assert.equal(c.PrompterClass.prototype.paintReading,c.FrozenPrompterClass.prototype.paintReading);
}
function completeRowCase({delta='画',quiet=true,projected=true,row='远处青山如画，'}={}) {
  const w=wire(projected,['清晨微风轻拂窗边，',row,'我们沿路返回。']);
  const epoch='unit:0:1',start=8,support=row.length-1,boundary=start+support;
  const prefix=boundary-delta.length,count=prefix-start;
  const prior=['unit',0,1,3,'window'],event=['unit',0,1,6,'window'];
  seed(w);
  for(const seq of [3,4,5]) {
    const first=seq===3;
    const frame=packet(w,{seq,action:first?'epoch_reset':'base',
      green:progress(w,{epoch,cursor:prefix,row:1,count,fresh:first,reset:first})});
    Object.assign(frame,{asr_delta:first?row.slice(count-2,count):'',
      audio_rms:.03,window_rms:first ? .08 : null,
      capture_time_sec:(seq+1)/5,inference_update:first,controller_tick:first,final:false});
    frame.asr_events=first?[{event_id:prior,kind:'window',is_final:false,asr_delta:frame.asr_delta,
      capture_time_sec:frame.capture_time_sec,window_rms:frame.window_rms,captured_samples:9600,padding_samples:0}]:[];
    Object.assign(frame.controller,{resume_guard:true,resume_confirmation_count:1,cue_state:'FOLLOW_CURRENT'});
    feed(w,projected?frame:legacy(frame));
  }
  const frame=packet(w,{seq:6,visible:1,action:'grant',event,
    green:progress(w,{epoch,cursor:boundary,row:2,count:0})});
  Object.assign(frame,{asr_delta:delta,capture_time_sec:1.4,window_rms:quiet ? .002 : .03,
    audio_rms:quiet ? .001 : .03,final:false});
  Object.assign(frame.asr_events[0],{asr_delta:delta,capture_time_sec:frame.capture_time_sec,
    window_rms:frame.window_rms,captured_samples:9600,input_samples:9600,padding_samples:0});
  Object.assign(frame.controller,{display_line_index:0,preparing_line_index:1,resume_confirmation_count:2,
    resume_reacquire_match:true,recovery_status:'recovered',reason:'reject_low_confidence_or_evidence',
    switch_candidate:true,transition_count_this_update:1,state_transition:'FOLLOW_CURRENT->PREPARE_NEXT',
    pause_duration_sec:quiet ? .4 : 0,pause_transition:null});
  const h=frame.presentation.handoff={kind:'verified_next_row_v1',proof_id:PROOF,prior_event_id:prior,
    boundary,prefix_cursor:prefix};
  const proof={...clone(h),guide:0,read_row:1,start,support,witnesses:3,epoch,
    layout_hash:HASH,reading_cursor:boundary,capture_time_sec:1.4,prior_capture_time_sec:.8,
    prior_window_rms:.08,prior_audio_rms:.03,event_id:clone(event)};
  frame.follow_recovery={complete_row_handoff:{enabled:true,failure:null,applied_count:1,last_application:proof}};
  return {w,frame,proof,event,epoch};
}
function completeNextRowOnlyMovesTheGuideByOne() {
  for(const options of [{quiet:true,delta:'画'},{quiet:false,delta:'如画'},
                        {quiet:true,row:'雨打芭蕉叶。',delta:'叶'},
                        {quiet:false,row:'清风吹过小山坡，',delta:'小山坡'}]) {
    const {w,frame,event,epoch}=completeRowCase(options);
    const {w:old}=completeRowCase({...options,projected:false});
    const show=p=>{
      feed(old,legacy(p));feed(w,p);equalColors(w,old);
      assert.equal(w.session.queue.length,0);assert.equal(w.session.seekPending,0);
      assert.equal(w.p.seekRevision,old.p.seekRevision);
    };
    assert.equal(w.p.index,0);equalColors(w,old);
    show(frame);
    assert.equal(old.p.index,0);assert.equal(w.p.index,1);assert.equal(w.session.presentationState.leading,true);
    assert.equal(w.session.presentationProofs.size,1);
    assert.ok(colors(w)[1].every(Boolean));assert.ok(!colors(w)[2].some(Boolean));
    const green=progress(w,{epoch,cursor:frame.reading_cursor,row:2,count:0,fresh:false});
    const hold=packet(w,{seq:7,visible:1,action:'hold',green,event});
    hold.controller.speech_active=false;hold.endpoint=true;
    show(hold);assert.equal(w.p.index,1);assert.equal(w.session.presentationState.seq,7);
    if(options.quiet) {
      show(packet(w,{seq:8,action:'epoch_reset',
        green:progress(w,{epoch:'unit:0:2',cursor:6,row:0,count:6,reset:true})}));
      assert.equal(w.p.index,0);
    } else {
      show(packet(w,{seq:8,base:1,action:'base_caught_up',green}));assert.equal(w.p.index,1);
    }
    assert.equal(w.session.presentationState.leading,false);
    assert.equal(w.session.presentationState.seq,8);
  }
}
function completeNextRowRejectsUnsafeOrUnboundEvidence() {
  const mutations=[
    p=>{delete p.presentation.handoff;p.controller.transition_count_this_update=0;},
    p=>delete p.follow_recovery,p=>p.follow_recovery.complete_row_handoff.failure='rejected',
    p=>p.follow_recovery.complete_row_handoff.enabled=false,p=>p.follow_recovery.complete_row_handoff.applied_count=0,
    (p,r)=>r.proof_id=HASH,(p,r)=>r.event_id[2]++,(p,r)=>r.epoch='unit:0:0',(p,r)=>r.layout_hash=PROOF,
    (p,r)=>{p.presentation.handoff.prior_event_id[3]--;r.prior_event_id[3]--;},
    (p,r)=>{p.presentation.handoff.prior_event_id[2]++;r.prior_event_id[2]++;},
    (p,r)=>r.prior_capture_time_sec=.6,(p,r)=>r.capture_time_sec=1.6,(p,r)=>r.start++,
    (p,r)=>r.support=4,(p,r)=>r.guide=1,(p,r)=>r.read_row=2,(p,r)=>r.reading_cursor--,
    (p,r)=>r.boundary++,(p,r)=>r.prefix_cursor--,(p,r)=>r.witnesses=2,
    (p,r)=>r.prior_window_rms=.011,(p,r)=>r.prior_audio_rms=.011,
    p=>p.final=true,p=>p.endpoint=true,p=>p.audio_rms=0,p=>p.controller.pause_duration_sec=.6,
    p=>p.window_rms=p.asr_events[0].window_rms=0,
    p=>p.audio_rms=p.window_rms,p=>p.audio_rms=p.window_rms+.001,
    p=>p.asr_events[0].captured_samples=9400,p=>p.asr_events[0].input_samples=9400,
    p=>p.asr_events[0].padding_samples=200,
    p=>p.asr_events[0].capture_time_sec=.8,p=>p.asr_events[0].window_rms=.04,
    p=>p.controller.pause_transition='pause',p=>p.controller.resume_guard=true,
    p=>p.controller.resume_confirmation_count=1,p=>p.controller.resume_reacquire_match=false,
    p=>p.controller.speech_active=false,p=>p.controller.fresh_match=false,
    p=>p.controller.recovery_status='recovering',p=>p.controller.cue_state='FOLLOW_CURRENT',
    p=>p.controller.state_transition=null,p=>p.controller.transition_count_this_update=0,
    p=>p.reading_progress.raw_char_count=1,p=>p.reading_progress.line_index=1,
    p=>p.reading_progress.reset=true,p=>p.controller_evidence_suppressed=true,
    p=>p.asr_events[0].asr_delta='话',p=>p.asr_delta=p.asr_events[0].asr_delta='话',
  ];
  for(const change of mutations) {
    const {w,frame,proof}=completeRowCase();change(frame,proof);feed(w,frame);
    assert.equal(w.p.index,0,String(change));assert.equal(w.session.presentationProofs?.size||0,0);
  }
  for(const change of [p=>p.audio_rms=.007,p=>p.window_rms=p.asr_events[0].window_rms=.007,
                       p=>p.controller.pause_duration_sec=.2,(p,r)=>r.witnesses=2]) {
    const {w,frame,proof}=completeRowCase({delta:'如画',quiet:false});
    change(frame,proof);feed(w,frame);assert.equal(w.p.index,0,String(change));
  }
  for(const row of ['远处A山如画，','远处9山如画，','青山如画，','远处青山碧水如画，']) {
    const {w,frame}=completeRowCase({row});feed(w,frame);assert.equal(w.p.index,0,row);
  }
}
function grantHoldAndCatchupDoNotChangeColorsOrCreateSeekEcho() {
  const old=wire(false),w=wire();seed(old);seed(w);equalColors(old,w);
  const first=grant(w);feed(old,legacy(first));feed(w,first);
  assert.equal(old.p.index,0);assert.equal(w.p.index,1);equalColors(old,w);
  assert.equal(w.session.queue.length,0);assert.equal(w.p.seekRevision,old.p.seekRevision);
  const held=packet(w,{seq:2,visible:1,action:'hold',green:progress(w,{fresh:false})});
  held.controller.speech_active=false;held.endpoint=true;
  feed(old,legacy(held));feed(w,held);assert.equal(w.p.index,1);equalColors(old,w);
  const caught=packet(w,{seq:3,base:1,visible:1,action:'base_caught_up',proof:null,
    green:progress(w,{cursor:16,row:1,count:9})});
  let calls=0;const seek=w.p.seek.bind(w.p);w.p.seek=(...args)=>{calls++;return seek(...args);};
  feed(old,legacy(caught));feed(w,caught);assert.equal(calls,0);equalColors(old,w);
  assert.equal(w.session.queue.length,0);assert.equal(w.validations(),4);
  assert.equal(w.events.slice(-2)[0][0],'match');assert.equal(w.events.at(-1)[0],'progress');
  w.p.step(1);assert.equal(w.session.queue.length,1);assert.equal(w.session.queue[0].type,'seek');
  assert.equal(w.session.seekPending,1);
}
function explicitEpochResetRestoresTheOldGuideAndColors() {
  for(const paused of [false,true]) {
    const old=wire(false),w=wire();seed(old);seed(w);
    feed(old,legacy(grant(w)));feed(w,grant(w));
    if(paused) {
      const hold=packet(w,{seq:2,visible:1,action:'hold',green:progress(w,{fresh:false})});
      hold.controller.speech_active=false;hold.endpoint=true;
      feed(old,legacy(hold));feed(w,hold);
    }
    const reset=packet(w,{seq:paused?3:2,base:0,visible:0,action:'epoch_reset',
      green:progress(w,{epoch:'unit:0:1',cursor:5,row:0,count:5,reset:true})});
    feed(old,legacy(reset));feed(w,reset);
    assert.equal(w.p.index,0);assert.equal(old.p.index,0);equalColors(old,w);
    assert.equal(w.session.queue.length,0);assert.equal(w.session.seekPending,0);
    assert.equal(w.p.seekRevision,old.p.seekRevision);
  }
}
function missingOrBrokenProjectionOnlyRevokesOnAnAcceptedReadingReset() {
  for(const broken of ['missing','wrong_epoch','invalid']) {
    const old=wire(false),w=wire();seed(old);seed(w);feed(old,legacy(grant(w)));feed(w,grant(w));
    const reset=packet(w,{seq:2,base:0,visible:0,action:'epoch_reset',
      green:progress(w,{epoch:'unit:0:1',cursor:5,row:0,count:5,reset:true})});
    if(broken==='missing')delete reset.presentation;
    else if(broken==='wrong_epoch')reset.presentation.epoch='foreign:0:1';
    else reset.presentation=null;
    feed(old,legacy(reset));feed(w,reset);
    assert.equal(w.p.index,0);equalColors(old,w);assert.equal(w.session.queue.length,0);
    const after=packet(w,{seq:3,base:0,action:'base',green:progress(w,{epoch:'unit:0:1',cursor:5,row:0,count:5,fresh:false})});
    feed(old,legacy(after));feed(w,after);assert.equal(w.p.index,0);equalColors(old,w);
    assert.equal(w.session.presentationState.leading,false);
  }
}
function malformedFramesCannotGrant() {
  const mutations=[
    p=>p.presentation.session_id='foreign',p=>p.presentation.seek_count=4,
    p=>p.presentation.epoch='unit:0:4',p=>p.presentation.seq++,
    p=>p.seq=Number.MAX_SAFE_INTEGER+1,p=>p.presentation.layout_key='["wrong"]',
    p=>p.presentation.layout_hash='bad',p=>p.presentation.visible_index=2,
    p=>p.presentation.action='unknown',p=>p.presentation.proof_id='not-a-proof',
    p=>p.presentation.enabled=false,p=>p.presentation.grant_enabled=false,
    p=>p.presentation.failure='optional observer failed',p=>p.controller.resume_guard=true,
    p=>p.controller.transition_count_this_update=1,p=>p.controller.cue_state='SHOW_NEXT',
    p=>p.asr_events[0].is_final=true,p=>delete p.asr_events[0].is_final,
    p=>p.asr_events[0].text_mode='tail_revision',p=>p.text_mode='tail_revision',
    p=>p.presentation.event_id[2]='1',p=>p.presentation.event_id[3]=0,
    p=>p.presentation.event_id[4]='endpoint',p=>p.asr_events=[],
    p=>p.reading_progress.raw_line_length++,p=>p.reading_progress.epoch='foreign:0:0',
  ];
  for(const change of mutations){const w=wire();seed(w);const p=grant(w);change(p);feed(w,p);
    assert.equal(w.p.index,0);assert.equal(w.session.presentationProofs?.size||0,0);}
}
function noOptionalFrameOrInvalidHoldCannotMoveBackWithinEpoch() {
  for(const invalid of [false,true]) {
    const w=wire();seed(w);feed(w,grant(w));
    const p=packet(w,{seq:2,visible:0,action:'hold',green:progress(w,{fresh:false})});
    if(!invalid)delete p.presentation;
    const before=colors(w);feed(w,p);assert.equal(w.p.index,1);assert.deepEqual(colors(w),before);
  }
}
function forgedReadingResetDoesNotRevoke() {
  const mutations=[p=>p.reading_progress.epoch='foreign:0:1',p=>p.reading_progress.reset=false,
    p=>p.reading_progress.epoch='unit:0:0',p=>p.reading_progress.raw_line_length++];
  for(const change of mutations){const w=wire();seed(w);feed(w,grant(w));
    const p=packet(w,{seq:2,visible:0,action:'epoch_reset',green:progress(w,{epoch:'unit:0:1',cursor:5,row:0,count:5,reset:true})});
    delete p.presentation;change(p);const before=colors(w);feed(w,p);
    assert.equal(w.p.index,1);assert.deepEqual(colors(w),before);}
}
function finalStoppingAndPendingSeekKeepOriginalSkipOrder() {
  for(const kind of ['final','stopping','seekPending']) {
    const w=wire();seed(w);const before=colors(w),n=w.validations();
    const p=grant(w);p.transcript='末尾新文字';
    if(kind!=='final')w.session[kind]=true;
    feed(w,p,kind==='final'?{final:true}:undefined);
    assert.equal(w.p.index,0);assert.deepEqual(colors(w),before);
    assert.equal(w.validations(),n);assert.equal(w.session.transcript,'末尾新文字');
    assert.equal(w.session.presentationProofs?.size||0,0);
  }
}
function proofReuseAndStaleFrameAreNotNewAuthority() {
  const w=wire();seed(w);const p=grant(w);feed(w,p);feed(w,p);
  assert.equal(w.p.index,1);assert.equal(w.session.presentationProofs.size,1);
  const again=packet(w,{seq:2,base:1,visible:2,action:'grant',proof:PROOF,
    event:['unit',0,1,2,'window'],green:progress(w,{cursor:23,row:2,count:7})});
  feed(w,again);assert.equal(w.p.index,1);assert.equal(w.session.presentationProofs.size,1);
}
function directPrompterEntryRejectsUnknownOrUnsafeMetadata() {
  const w=wire();seed(w);feed(w,grant(w));
  const baseline={...grant(w).presentation,authorized:true,progress:progress(w),seq:2};
  for(const change of [p=>p.action='unknown',p=>p.seq=NaN,p=>p.cursor=-1,
    p=>p.action='base_caught_up',p=>p.epoch='unit:0:1']) {
    const frame=clone(baseline);frame.visible_index=2;change(frame);
    assert.equal(w.p.followPresentation(2,frame),false);assert.equal(w.p.index,1);
  }
}
function oldServicePathIsExactlyInherited() {
  const old=wire(false),w=wire();
  const frames=[packet(w,{seq:0,green:progress(w,{cursor:4,row:0,count:4,reset:true})}),
    packet(w,{seq:1,base:1,green:progress(w,{cursor:15,row:1,count:7})}),
    packet(w,{seq:2,base:1,green:progress(w,{fresh:false})}),
    packet(w,{seq:3,base:2,green:progress(w,{cursor:24,row:2,count:9})})];
  for(const frame of frames){const p=legacy(frame);feed(old,p);feed(w,p);equalColors(old,w);
    assert.deepEqual(w.events,old.events);assert.equal(w.p.index,old.p.index);}
}
function nativeApiTraceKeepsEveryDOMReadingColor(activePath, baselinePath, mode='active') {
  const restore=value=>JSON.parse(JSON.stringify(value).replaceAll('<session>','unit'));
  const active=restore(JSON.parse(fs.readFileSync(activePath,'utf8')));
  const baseline=restore(JSON.parse(fs.readFileSync(baselinePath,'utf8')));
  let packets=0,resets=0,grants=0,manualSeeks=0;
  const results=[];
  for(const item of active.cases) {
    const old=baseline.cases.find(x=>x.name===item.name);assert.ok(old,item.name);
    const lines=item.lines;
    assert.ok(Array.isArray(lines)&&lines.length);
    const a=wire(true,lines),b=wire(false,lines);
    const seeks=[...(item.seeks||[])],oldSeeks=[...(old.seeks||[])];let seekIndex=0;
    assert.equal(seeks.length,oldSeeks.length,'manual seek count must match actual old API trace');
    const firstArrivals={},oldArrivals={},firstSamples={},oldSamples={};
    const acknowledgeSeek=(w,payload)=>{
      w.p.seek(payload.startIndex,false,false);
      assert.equal(w.session.queue.length,1,'explicit manual seek must retain a real API request');
      assert.equal(w.session.queue[0].type,'seek');w.session.queue.shift();
      w.session.displayIndex=payload.startIndex;w.session.seekPending--;
      w.session.requestedIndex=null;feed(w,payload);
    };
    assert.equal(item.frames.length,old.frames.length);
    for(let i=0;i<item.frames.length;i++) {
      const actual=item.frames[i],reference=old.frames[i];
      while(seekIndex<seeks.length&&seeks[seekIndex].seq<actual.seq) {
        const ack=seeks[seekIndex],oldAck=oldSeeks[seekIndex++];
        assert.equal(ack.seq,oldAck.seq);assert.equal(ack.startIndex,oldAck.startIndex);
        assert.deepEqual(ack.reading_progress,oldAck.reading_progress);
        acknowledgeSeek(a,ack);acknowledgeSeek(b,oldAck);equalColors(a,b);manualSeeks++;
      }
      assert.equal(actual.seq,reference.seq);
      const p=actual.frontend_payload,q=reference.frontend_payload;
      assert.ok(p&&q,'trace must contain unmodified actual API fields');
      assert.deepEqual(p.reading_progress,q.reading_progress,'server progress must be equal before DOM check');
      feed(b,q);feed(a,p);packets++;
      equalColors(a,b);
      if(mode==='off')assert.equal(a.p.index,b.p.index,'disabled channel must retain every original guide position');
      assert.equal(a.session.queue.length,0,'automatic presentation must not echo remote seek');
      assert.equal(a.session.seekPending,0);
      assert.equal(a.session.readingProgress.value.epoch,b.session.readingProgress.value.epoch);
      const action=p.presentation?.action;
      if(action==='grant'){
        assert.equal(a.p.index,p.presentation.visible_index,'actual API grant must reach visible guide');grants++;
      }
      if(action==='epoch_reset'){
        assert.equal(a.p.index,p.presentation.base_line_index,'actual reading reset must revoke old view lead');resets++;
      }
      if(firstArrivals[a.p.index]===undefined){firstArrivals[a.p.index]=actual.t;firstSamples[a.p.index]=p.audio_samples;}
      if(oldArrivals[b.p.index]===undefined){oldArrivals[b.p.index]=reference.t;oldSamples[b.p.index]=q.audio_samples;}
    }
    const beforeA=colors(a),beforeB=colors(b),na=a.validations(),nb=b.validations();
    feed(a,item.stop,{final:true});feed(b,old.stop,{final:true});
    assert.deepEqual(colors(a),beforeA);assert.deepEqual(colors(b),beforeB);
    assert.equal(a.validations(),na);assert.equal(b.validations(),nb);equalColors(a,b);
    if(mode==='active'&&['window_view','garden_walk','evening_hills'].includes(item.name)) {
      assert.equal(oldSamples[1]-firstSamples[1],9600,'independent visible benefit must remain one600ms/9600sample window');
    }
    results.push({case:item.name,packets:item.frames.length,firstArrivals,oldArrivals});
  }
  if(mode==='off'){assert.equal(grants,0);assert.equal(resets,0);}
  console.log('PASS native-API-to-DOM',JSON.stringify({mode,cases:active.cases.length,packets,grants,resets,manualSeeks,results}));
}
const checks=[inheritedValidatorsAndPaintAreUntouched,grantHoldAndCatchupDoNotChangeColorsOrCreateSeekEcho,
  completeNextRowOnlyMovesTheGuideByOne,completeNextRowRejectsUnsafeOrUnboundEvidence,
  explicitEpochResetRestoresTheOldGuideAndColors,missingOrBrokenProjectionOnlyRevokesOnAnAcceptedReadingReset,
  malformedFramesCannotGrant,noOptionalFrameOrInvalidHoldCannotMoveBackWithinEpoch,
  forgedReadingResetDoesNotRevoke,finalStoppingAndPendingSeekKeepOriginalSkipOrder,
  proofReuseAndStaleFrameAreNotNewAuthority,directPrompterEntryRejectsUnknownOrUnsafeMetadata,
  oldServicePathIsExactlyInherited];
for(const check of checks){await check();console.log('PASS',check.name);}
console.log('PASS',checks.length,'presentation protocol / guide-only DOM checks (mocked DOM)');
const activeArg=process.argv.find(x=>x.startsWith('--native-active='));
const baseArg=process.argv.find(x=>x.startsWith('--native-baseline='));
if(activeArg||baseArg){assert.ok(activeArg&&baseArg);nativeApiTraceKeepsEveryDOMReadingColor(activeArg.slice(16),baseArg.slice(18));}
const offArg=process.argv.find(x=>x.startsWith('--native-off='));
if(offArg){assert.ok(baseArg);nativeApiTraceKeepsEveryDOMReadingColor(offArg.slice(13),baseArg.slice(18),'off');}
