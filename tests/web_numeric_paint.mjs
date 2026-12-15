// Actual speech/projection and renderer with only the DOM and audio host mocked.
import assert from 'node:assert/strict';
import {SpeechFollower, PRESENTATION_PROTOCOL} from '../web/speech-presentation-v04310.js';
import {Prompter} from '../web/prompter-presentation.js';
import {validateUnconfirmedNumbers} from '../web/row-layout.js';

function element() {
  const classes=new Set();
  return {children:[],style:{setProperty(){},removeProperty(){}},classList:{
    add:x=>classes.add(x),contains:x=>classes.has(x),
    toggle:(x,enabled)=>enabled ? classes.add(x) : classes.delete(x)},
    setAttribute(){},addEventListener(){},append(...args){this.children.push(...args);},
    replaceChildren(...args){this.children=args;},clientHeight:360,offsetTop:0,offsetHeight:40};
}
globalThis.document={createElement:element,addEventListener(){},removeEventListener(){}};
globalThis.ResizeObserver=class {observe(){} disconnect(){}};
globalThis.cancelAnimationFrame=()=>{};

const lines=['清晨抵达河畔，','🐦共有42只白天鹅，','还有小燕子16只。'];
const a={line_index:1,start:3,end:5}, b={line_index:2,start:5,end:7};
const run='session:0:0';
function point(line,count,cursor,ranges,epoch=run) {
  return {epoch, cursor, line_index:line, raw_char_count:count,raw_line_length:Array.from(lines[line]).length,
    advanced:true,fresh:true,reset:false,source:'committed',
    ...(ranges===undefined ? {} : {unconfirmed_numbers:structuredClone(ranges)})};
}
function setup() {
  const p=new Prompter(element());
  p.setOptions({mode:'speech'});p.setScript(lines.join(''));p.setPlaying(true);
  assert.deepEqual(p.lines,lines);
  const follower=new SpeechFollower({
    onMatch:(i,f)=>f ? p.followPresentation(i,f) : p.follow(i),
    onProgress:g=>p.followProgress(g)
  });
  const s=follower.session={id:'session',lines,lineCount:lines.length,displayIndex:0,seq:0};
  const send=(reading_progress,mutate=()=>{})=>{
    const seq=s.seq++,{cursor,epoch,line_index:i}=reading_progress;
    const packet={seq,display_line_index:i,reading_progress,presentation:{
      protocol:PRESENTATION_PROTOCOL,session_id:s.id,seek_count:Number(epoch.split(':')[1]),
      epoch,seq,cursor,line_count:s.lineCount,layout_key:JSON.stringify(lines),layout_hash:'a'.repeat(64),
      base_line_index:i,visible_index:i,reset:reading_progress.reset,
      action:reading_progress.reset?'epoch_reset':'base'
    }};
    mutate(packet);
    const before=structuredClone(packet);
    follower.deliver(s,packet);
    assert.deepEqual(packet,before);
  };
  const read=()=>p.reel.children.flatMap(row=>row.children)
    .filter(c=>c.classList.contains('is-read')).map(c=>c.textContent).join('');
  return {send,read,p,s};
}

async function startAdvertisesSupport() {
  globalThis.AudioContext=class {sampleRate=16000;audioWorklet={addModule(){}};
    resume(){} close(){} createMediaStreamSource(){return {connect:n=>n,disconnect(){}};}};
  globalThis.MediaStream=class {};
  globalThis.AudioWorkletNode=class {port={postMessage:()=>this.port.onmessage({data:{type:'flushed'}})};
    connect(){} disconnect(){}};
  const f=new SpeechFollower();
  const track={readyState:'live',getSettings:()=>({sampleRate:48000}),addEventListener(){},removeEventListener(){}};
  f.transport.request=async(stage,url,options)=>{
    if(stage==='stop')return {final:true};
    assert.equal(stage,'start');
    const body=JSON.parse(options.body);
    assert.equal(body.capture.numericPaintVersion,1);
    assert.equal(body.capture.contextSampleRate,16000);
    assert.equal(body.capture.trackSettings.sampleRate,48000);
    assert.deepEqual(body.lines,lines);
    return {id:'session'};
  };
  await f.start({getAudioTracks:()=>[track]},lines);
  await f.stop();
}

function ordinaryTextContinuesThroughReflowAndStop() {
  const {send,read,p,s}=setup();
  const lease=p.acquireLayout('speech');
  send(point(0,5,5));
  assert.equal(read(),'清晨抵达河');
  const recovered=point(1,8,13,[a]);
  send(recovered);
  assert.equal(read(),'清晨抵达河畔，🐦共有只白天');
  const snapshot=p.snapshot().readingProgress;
  recovered.unconfirmed_numbers[0].start=0;
  assert.deepEqual(snapshot.unconfirmed_numbers,[a]);
  assert.deepEqual(s.readingProgress.value.unconfirmed_numbers,[a]);
  send({...point(1,8,13,[a]),fresh:false,advanced:false,source:'hold'});
  send(point(2,2,16,[a]));
  assert.equal(read(),'清晨抵达河畔，🐦共有只白天鹅，还有');
  send(point(2,9,22,[a,b]));
  const expected=lines.join('').replace(/[0-9]/gu,'');
  assert.equal(read(),expected);
  p.setPlaying(false);p.renderedLines=null;p.render();
  assert.equal(read(),expected);
  assert.equal(p.seekRevision,0);
  p.measureGeometry=()=>({width:60,size:10,profile:{key:'narrow'}});
  p.measuredText=text=>Array.from(text).length*10;
  p.releaseLayout(lease);
  assert.ok(p.lines.length>lines.length);
  const visible=p.lines.slice(p.first,p.last+1).join('');
  assert.ok(visible.includes('42') && visible.includes('16'));
  assert.equal(read(),visible.replace(/[0-9]/gu,''));
  assert.deepEqual(snapshot.unconfirmed_numbers,[a]);
  for(const gap of p.snapshot().readingProgress.unconfirmed_numbers)
    assert.match(Array.from(p.lines[gap.line_index]).slice(gap.start,gap.end).join(''),/^(42|16)$/u);
  p.setPlaying(true);
  assert.equal(read(),'');
  assert.equal(p.snapshot().readingProgress,null);
}

function malformedFramesNeverRemoveAnExclusion() {
  const {send,read,p,s}=setup();
  send(point(0,5,5));
  for (const list of [null,{},[null],[{}],[{...a,end:4}],[{...a,start:4}],[{...a,start:-1}],
                      [{...a,line_index:0}],[{...a,start:3.5}],[{...a,end:99}],[b],[a,a]]) {
    const bad=point(1,8,13,list);
    send(bad);
    assert.equal(p.followProgress(bad),false);
    assert.equal(s.readingProgress.value.cursor,5);
    assert.equal(read(),'清晨抵达河');
  }
  for (const corrupt of [v=>v.presentation.cursor++,v=>v.presentation.seq++,
                          v=>v.presentation.session_id='old',v=>v.presentation.layout_key='[]',
                          v=>v.presentation.epoch='session:0:2',v=>delete v.presentation])
    send(point(1,8,13,[a]),corrupt);
  assert.equal(s.readingProgress.value.cursor,5);
  send(point(1,8,13,[a]));
  assert.equal(read(),'清晨抵达河畔，🐦共有只白天');
  for(const list of [undefined,[],[b],[b,a],[a,a]]) {
    send(point(2,9,22,list));
    assert.equal(read(),'清晨抵达河畔，🐦共有只白天');
    assert.equal(s.readingProgress.value.cursor,13);
  }
  send(point(2,9,22,[a,b]));
  assert.equal(read(),lines.join('').replace(/[0-9]/gu,''));
}

function explicitResetAndLegacyFrames() {
  const {send,read,p}=setup();
  send(point(0,5,5));send(point(1,8,13,[a]));
  send({...point(0,0,0,undefined,'session:0:1'),reset:true});
  assert.equal(read(),'');
  send(point(1,8,13,undefined,'session:0:1'));
  assert.equal(read(),'清晨抵达河畔，🐦共有42只白天');
  send(point(2,9,22,[b],'session:0:1'));
  p.seek(0);
  assert.equal(read(),'');
  assert.equal(p.snapshot().readingProgress,null);
  p.setScript('切换台词。');
  assert.equal(p.snapshot().readingProgress,null);
}

function numericSpansAreWholeAndAppendOnly() {
  for (const [text,start,end] of [['型号A42',3,5],['温度-42',3,5],['剩余3.42',4,6],
                                  ['数字42.7',2,4],['共1,042',3,6],['量1234567890',1,11],['共042只',1,4]]) {
    const frame=point(0,text.length,text.length,[{line_index:0,start,end}]);
    assert.equal(validateUnconfirmedNumbers([text],frame,null),null);
  }
  const many = Array.from({length:33},(_,i)=>({line_index:i,start:0,end:1}));
  const full = {...point(0,1,33,many),line_index:32};
  assert.equal(validateUnconfirmedNumbers(Array(33).fill('1只'),full,null),null);
  assert.equal(validateUnconfirmedNumbers(lines,point(1,8,13,[a]),point(1,6,11)),null);
  for (const frame of [{source:'hold'},{source:'exact_prefix'},{fresh:false},{advanced:false},{reset:true}])
    assert.equal(validateUnconfirmedNumbers(lines,{...point(1,8,13,[a]),...frame},point(0,5,5)),null);
}

for(const test of [startAdvertisesSupport,ordinaryTextContinuesThroughReflowAndStop,
                  malformedFramesNeverRemoveAnExclusion,explicitResetAndLegacyFrames,numericSpansAreWholeAndAppendOnly]){
  await test();
  console.log('PASS',test.name);
}

// M1.2 recovery may skip a raw manuscript span without inferring the words.
{
  const {send,read,p}=setup();
  const source=Array.from(lines.join(''));
  const spans=[[2,5]];
  const first={...point(1,3,8),unconfirmed_spans:spans};
  send(first);
  const saved=read();
  assert.equal(saved,source.slice(0,2).join('')+source.slice(5,Array.from(lines[0]).length+3).join(''));
  for(const bad of [null,[],[[2,2]],[[2,4]],[[2,5],[4,6]],[[2,5],[7,900]]]) {
    send({...point(1,6,11),unconfirmed_spans:bad});
    assert.equal(read(),saved);
  }
  send({...point(1,6,11),unconfirmed_spans:spans});
  assert.ok(read().length>saved.length);
  assert.equal(p.seekRevision,0);
  send({...point(0,2,2,undefined,'session:0:1'),reset:true});
  assert.equal(read(),source.slice(0,2).join(''));
  p.dispose();
}

// Longer phone manuscripts must preserve both the older and newer exclusions.
{
  const f=new SpeechFollower();
  for(const spanLimit of [16,64]){
    const lines=['长'.repeat(130)];
    const session={id:'session',lines,lineCount:1,spanLimit};
    const spans=Array.from({length:spanLimit},(_,i)=>[2*i,2*i+1]);
    const p={...point(0,130,130),raw_line_length:130,unconfirmed_spans:spans};
    assert.deepEqual(f.validReadingProgress(session,p).unconfirmed_spans,spans);
    assert.equal(f.validReadingProgress(session,{...p,unconfirmed_spans:[...spans,[128,129]]}),null);
    assert.equal(f.validReadingProgress(session,{...p,unconfirmed_spans:spans.slice(1)}),null);
  }
}
