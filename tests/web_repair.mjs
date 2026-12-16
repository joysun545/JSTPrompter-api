import assert from 'node:assert/strict';
import {SpeechFollower} from '../web/speech.js';
import {Prompter} from '../web/prompter.js';

const f=new SpeechFollower();
const seq=[];
f.onRepair=visible=>seq.push(visible);
const frame={cursor:161,epoch:'s:0:0',reset:false,advanced:false};
const s=f.session={timeline:{},readingProgress:{value:frame}};
const send=(at,d=2,extra={},opts={})=>f.checkRepair(s,
  {cursor:frame.cursor,sampleEndMs:at,deltaChars:d,...extra},
  {voiceActive:true,inference_update:true,reading_progress:frame,...opts});
for(let i=0;i<8;i++)send(i*600,0);
for(let i=8;i<13;i++)send(i*600,1,{}, {voiceActive:false});
send(8000);send(8600);
assert.deepEqual(seq,[]);
send(9200);
assert.deepEqual(seq,[true]);
frame.cursor++;frame.advanced=true;send(9800);
assert.deepEqual(seq,[true,false]);
frame.advanced=false;
send(10400);send(11000);send(11600);send(12000,0,{endpoint:true});
send(12600);send(13200);send(13800);send(15400,0);
send(16000);send(16600);send(17200,1,{suppressed:true});
assert.deepEqual(seq,[true,false,true,false,true,false]);
frame.cursor=0;send(18000);send(18600);send(19200);assert.equal(seq.at(-1),false);send(19800);assert.equal(seq.at(-1),true);
const reel={}, taps=[];
const row={cueIndex:4,parentElement:reel};
const p=Object.assign(Object.create(Prompter.prototype),{
  options:{mode:'speech'},rowView:{enabled:true},playing:true,reel,lines:Array(6),
  repairNote:{},screen:{classList:{toggle(){}}},seek:(i,smooth)=>taps.push([i,smooth])});
const click={target:{closest:()=>row},clientX:4,clientY:3,detail:1};
p.tapRepair(click);
p.setRepair(true);
assert.equal(p.repairNote.hidden,false);
p.repairDown={line:row,x:55,y:3,at:performance.now()};
p.tapRepair(click);
p.tapRepair({...click,detail:2});
assert.equal(taps.length,0);
p.repairDown={line:row,x:3,y:3,at:performance.now()};
p.tapRepair(click);
p.tapRepair(click);
assert.deepEqual(taps,[[4,false]]);
assert.ok(p.playing && p.repairNote.hidden);
p.rowView.enabled=false;
p.setRepair(true);
p.tapRepair(click);
assert.equal(taps.length,1);
console.log('PASS live speech only, pause and reset, no drag or duplicate taps, recording independent');
