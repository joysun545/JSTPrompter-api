// Offline checks of the actual worklet and ASR transport. No microphone needed.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {SpeechFollower} from '../web/speech-presentation-v04310.js';
const source=fs.readFileSync(new URL('../web/speech-worklet.js',import.meta.url),'utf8');
const sr=16000;
let seed=1709;
function noise(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/2147483648-1;}
function testFrame(amplitude,shape='voice',len=3200){
  const result=new Float32Array(len);
  for(let i=0;i<len;i++){
    const t=i/sr;
    result[i]=amplitude*(shape==='noise'?noise():shape==='hum'?Math.sin(2*Math.PI*50*t):
      (.15+.85*Math.sin(2*Math.PI*2*t)**2)*Math.sin(2*Math.PI*188*t));
  }
  return result;
}
const rms=a=>Math.sqrt(a.reduce((s,x)=>s+x*x,0)/a.length)/32768;
const legacy=x=>Math.round(Math.max(-1,Math.min(1,x))*(x<0?32768:32767));
function setup(compact,packetSamples=3200){
  let W;
  const msgs=[];
  const ctx={currentFrame:0,sampleRate:sr,Float32Array,Int16Array,ArrayBuffer,
    AudioWorkletProcessor:class {port={postMessage:(data,transfer)=>msgs.push(structuredClone(data,{transfer}))}},
    registerProcessor:(name,cls)=>{assert.equal(name,'joysun-pcm');W=cls;}};
  vm.runInNewContext(source,ctx);
  const w=new W({processorOptions:{compact,packetSamples}});
  function push(x,n=128) {
    const snap=x.slice();
    for(let i=0;i<x.length;i+=n){
      const chunk=x.subarray(i,i+n),out=new Float32Array(chunk.length);
      assert.ok(w.process([[chunk]],[[out]]));
      assert.ok(out.every(v=>v===0));
      ctx.currentFrame+=chunk.length;
    }
    assert.deepEqual(snap,x);
  }
  function flush(){
    w.port.onmessage({data:{type:'flush'}});
    const stats=msgs.at(-1).stats;
    const frames=msgs.filter(m=>m instanceof ArrayBuffer).map(m=>new Int16Array(m));
    assert.equal(stats.samples,frames.reduce((sum,m)=>sum+m.length,0));
    assert.ok(frames.slice(0,-1).every(m=>m.length===packetSamples));
    return {frames,stats};
  }
  return {ctx,w,push,flush};
}
const weak=testFrame(.013), strong=testFrame(.24), hot=testFrame(.85);
const bare=Int16Array.from(weak,legacy);
for(const compact of [undefined,false,true]){
  const state=setup(compact);
  const samples=[testFrame(0),testFrame(.009,'noise'),testFrame(.009,'hum'),weak,weak,strong,hot,testFrame(0),weak.slice(0,113)];
  for(const x of samples)state.push(x);
  const {frames,stats}=state.flush();
  assert.equal(frames.length,samples.length);
  for(const [i,x]of samples.entries()){
    if(compact && (i===3||i===4)){
      assert.ok(rms(frames[i])>.012 && rms(bare)<.007);
      assert.ok(rms(frames[i])<=3*rms(bare)+1/32768);
    } else assert.deepEqual(frames[i],Int16Array.from(x,legacy));
  }
  assert.equal(stats.boostedPackets,compact?2:0);
  assert.equal(stats.clippedSamples,0);
  assert.ok(stats.maxGain<=3);
}
{
  const x=setup(true);
  x.push(new Float32Array(6400));
  x.w.process([[]],[[new Float32Array(128)]]);
  x.ctx.currentFrame+=128+384;
  x.push(Float32Array.of(2,-2,.9,-.9));
  const {stats,frames}=x.flush();
  assert.equal(stats.emptyBlocks,1);assert.equal(stats.emptyFrames,128);
  assert.equal(stats.skippedFrames,384);assert.equal(stats.samples,6404);
  assert.equal(stats.clippedSamples,2);assert.deepEqual([...frames.at(-1)].slice(0,2),[32767,-32768]);
}
for(const compact of [false,true]){
  globalThis.document={body:{classList:{contains:name=>name==='phone'&&compact}}};
  globalThis.MediaStream=class {};
  globalThis.AudioContext=class {
    constructor(options){assert.equal(options.sampleRate,sr);this.sampleRate=sr;this.currentTime=0}
    resume(){} close(){} audioWorklet={addModule(){}};
    createMediaStreamSource(){return {connect:n=>n,disconnect(){}}}
  };
  globalThis.AudioWorkletNode=class {
    constructor(context,name,opts){assert.equal(opts.processorOptions.compact,compact)}
    port={postMessage:()=>this.port.onmessage({data:{type:'flushed',stats:{
      private:'private-id',samples:3200,emptyBlocks:1,boostedPackets:compact?1:0}}})};
    connect(){} disconnect(){}
  };
  globalThis.fetch=async(url,opts)=>{
    if(url.endsWith('/start')){
      const {capture}=JSON.parse(opts.body);
      assert.equal(capture.compactRows,compact);
      assert.equal(capture.followRevision,compact?16:12);
      assert.equal(capture.requestedWindowMs,compact?600:undefined);
      assert.equal(capture.trackSettings.sampleRate,48000);
      assert.equal(capture.contextSampleRate,16000);
      return Response.json({id:'private-id'});
    }
    if(url.endsWith('/stop'))return Response.json({final:true});
    assert.equal(opts.priority,compact?'high':undefined);
    return Response.json({seq:0,display_line_index:0});
  };
  const f=new SpeechFollower();
  await f.start({getAudioTracks:()=>[{readyState:'live',getSettings:()=>({sampleRate:48000}),
    addEventListener(){},removeEventListener(){},stop(){assert.fail('shared track stopped')}}]},['甲乙']);
  const session=f.session;
  assert.equal(session.spanLimit,compact?64:16);
  session.context.currentTime=.2;
  session.node.port.onmessage({data:new ArrayBuffer(6400)});
  await f.stop();
  const trace=f.transport.diagnostics().audioCapture;
  const timeline=f.transport.diagnostics().phoneTimeline;
  if(compact) {
    assert.ok(timeline.stopRequestMs>=0 && timeline.originUnixMs>0);
    assert.equal(timeline.packets.length,1);
    const row=timeline.packets[0];
    assert.equal(row.sampleEndMs,200);
    assert.equal(row.seq,0);
    assert.ok(row.queueMs>=0 && row.roundTripMs>=0 && row.dispatchedMs>=row.receiveMs);
    assert.equal(row.serviceMs,null);
    assert.ok(!JSON.stringify(timeline).includes('private'));
    for(let i=0;i<5200;i++) session.timeline.add('visual',{seq:i});
    const capped=f.transport.diagnostics().phoneTimeline;
    assert.ok(capped.visual.length<=4800);
    assert.equal(capped.visual.length+capped.dropped.visual,5200);
  } else assert.equal(timeline,undefined);
  assert.equal(trace.acceptedSamples,3200);
  assert.equal(trace.receivedSamples,3200);
  assert.equal(trace.unconfirmedSamples,0);
  assert.equal(trace.contextMs,200);
  assert.equal(trace.emptyBlocks,1);
  assert.equal(trace.boostedPackets,compact?1:0);
  assert.ok(trace.flushed);
  assert.ok(!JSON.stringify(trace).includes('private'));
}
console.log('PASS phone weak voice, noise, silence, strong PCM, tail, gaps, 48k track/16k context, diagnostics');
{
  const x=setup(true,2560);
  const voice=testFrame(.23,'voice',7697);
  x.push(voice);const {frames,stats}=x.flush();
  assert.deepEqual(frames.map(f=>f.length),[2560,2560,2560,17]);
  assert.equal(stats.samples,7697);
  assert.deepEqual(Int16Array.from(frames.flatMap(f=>Array.from(f))),Int16Array.from(voice,legacy));
  console.log('PASS 160 ms packets, 480 ms cadence, no PCM gaps, tail exact');
}
