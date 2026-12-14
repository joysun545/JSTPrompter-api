// The actual browser transport, simulated HTTP replies and no camera or model.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {SpeechFollower} from '../web/speech-presentation-v04310.js';
import {CaptureWorkflow} from '../web/workflow.js';

const studio=fs.readFileSync(new URL('../web/studio.js',import.meta.url),'utf8');
const prior=globalThis.fetch;
const first='a'.repeat(16), second='b'.repeat(16);
const reply=(data,instance=first,status=200)=>Response.json(data,{status,headers:{'X-JSTP-Instance':instance}});
const html=(status=502,type='text/html')=>new Response('<html>private-body</html>',{status,headers:{'Content-Type':type}});

async function badResponseIsDiagnosedWithoutLeakingContent() {
  for(const stage of ['prepare','start','audio','seek','stop']) {
    for(const [response,code] of [
      [html(),'html'],[html(200,'application/json'),'html'],
      [new Response('{"private-body":',{status:200}),'invalid_json'],
      [reply({error:'private-body'},first,429),'http'],
      [reply({error:'private-body'},'private-header',503),'http']
    ]) {
      const {transport}=new SpeechFollower();
      globalThis.fetch=async()=>response;
      const seq=stage==='audio'?2:null;
      await assert.rejects(transport.request(stage,'/private-path',{},seq),error=>{
        assert.match(error.message,/失败/);
        assert.ok(error.message.includes('HTTP '+response.status));
        assert.doesNotMatch(error.message,/Unexpected token|private-|<html>/);
        return !(error instanceof TypeError);
      });
      const report=transport.diagnostics(), [event]=report.events;
      assert.equal(event.result,code);
      assert.equal(event.status,response.status);
      assert.equal(event.stage,stage);
      assert.equal(event.seq,seq);
      assert.ok(event.elapsedMs>=0);
      assert.doesNotMatch(JSON.stringify(report),/private-|<html>/);
    }
  }
}

async function networkRetryRetainsSequenceAndLogsOnlyConfirmedProgress() {
  const follower=new SpeechFollower();
  const frame=new ArrayBuffer(6400), sent=[];
  const session=follower.session={id:'private-session',seq:0,abort:new AbortController(),
    lines:['甲乙丙'],lineCount:1,displayIndex:0,queue:[{type:'audio',body:frame}]};
  globalThis.fetch=async(url,{body})=>{
    sent.push({url,body});
    if(sent.length===1)throw new TypeError('private-network-cause');
    if(sent.length===2)return reply({seq:0,display_line_index:0,transcript:'private-text',
      reading_progress:{epoch:'private-session:0:0',cursor:2,line_index:0,raw_char_count:2,
        raw_line_length:3,advanced:true,fresh:true,reset:false,source:'committed'}});
    if(url.endsWith('/latest'))return reply({},second);
    return html();
  };
  await follower.drain(session);
  assert.equal(sent.length,2);
  assert.equal(sent[0].url,sent[1].url);
  assert.equal(sent[0].body,sent[1].body);
  assert.equal(session.seq,1);
  session.queue.push({type:'audio',body:frame});
  await assert.rejects(follower.drain(session),/HTTP 502/);
  assert.equal(sent.length,3);
  assert.equal(session.seq,1);
  await follower.transport.request('diagnostics','/api/diagnostics/latest',{method:'GET'});
  const report=follower.transport.diagnostics();
  assert.equal(report.lastAudio.packets,1);
  assert.equal(report.lastAudio.attempt,2);
  assert.equal(report.lastAudio.cursor,2);
  assert.equal(report.lastAudio.lineIndex,0);
  assert.equal(report.lastAudio.rawCharCount,2);
  assert.equal(report.events[0].result,'network');
  assert.equal(report.events[1].status,502);
  assert.equal(report.events[1].seq,1);
  assert.equal(report.events[1].lastAudio.packets,1);
  assert.equal(report.instanceChanges.length,1);
  assert.equal(report.instanceChanges[0].from,first);
  assert.equal(report.instanceChanges[0].to,second);
  assert.doesNotMatch(JSON.stringify(report),/private-|甲乙丙/);
}

async function speechFailuresLeaveTheSharedTrackAndOriginalErrorIntact() {
  for(const action of ['audio','finalization']) {
    const messages=[], sent=[];
    const follower=new SpeechFollower({onStatus:text=>messages.push(text)});
    const track={stop:()=>assert.fail('speech stopped shared microphone')};
    const session=follower.session={id:'private-session',abort:new AbortController(),track,seq:0,queue:[]};
    follower.running=true;
    globalThis.fetch=async url=>{
      sent.push(url);
      if(action==='finalization')return reply({final:true,error:'private-finalization'});
      return url.endsWith('/stop')?reply({error:'private-session'},second,404):html(502);
    };
    if(action==='audio') {
      session.queue.push({type:'audio',body:new ArrayBuffer(6400)});
      await follower.drain(session).catch(error=>follower.fail(session,error.message));
      assert.match(messages.at(-1),/HTTP 502/);
      assert.deepEqual(follower.transport.diagnostics().events.map(e=>e.status),[502,404]);
    } else {
      await follower.stop();
      assert.match(messages.at(-1),/尾包识别/);
      assert.equal(follower.transport.diagnostics().events.at(-1).result,'finalization');
    }
    assert.equal(sent.filter(url=>url.endsWith('/stop')).length,1);
    assert.equal(follower.running,false);
    assert.equal(follower.session,null);
    assert.doesNotMatch(messages.join(' '),/private-|Unexpected token/);
  }
}

async function recordStopDuringManualRetryStillSavesExactlyOnce() {
  let resolveResponse,requests=0,saves=0,recording=true;
  const follower=new SpeechFollower(), status={};
  const media={snapshot:()=>({recording,audioOn:true}),stop:async()=>{recording=false;saves++;}};
  const prompt={snapshot:()=>({mode:'speech',playing:false,lines:['甲乙']}),setPlaying:v=>assert.equal(v,false)};
  // Execute the real studio callbacks, including both the disabled flag and
  // the click handler. Only browser DOM and network delay are simulated.
  const prepareSpeech=Function('follower','$','syncControls',
    studio.slice(studio.indexOf('let speechPreparation='),studio.indexOf('workflow = new CaptureWorkflow'))+
    '\nreturn prepareSpeech;')(follower,()=>status,()=>{});
  const workflow=new CaptureWorkflow({media,follower,prompt,prepareSpeech});
  globalThis.fetch=async()=>{requests++;return new Promise(resolve=>{resolveResponse=resolve;});};
  const pending=workflow.startPrompt();
  const button={};
  const recordToggle=Function('media','workflow','$',`
    const phase='idle', current={}, playPending=true, modePending=false, pendingMedia=false;
    const s=media.snapshot();
    ${studio.slice(studio.indexOf("$('record').disabled ="),studio.indexOf("$('record').classList.toggle"))}
    ${studio.slice(studio.indexOf('async function recordToggle()'),studio.indexOf('function canChangeScript()'))}
    return recordToggle;`)(media,workflow,()=>button);
  assert.equal(button.disabled,false);
  await recordToggle();
  await pending;
  assert.equal(saves,1);
  assert.equal(recording,false);
  assert.equal(requests,1);
  resolveResponse(html());
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(requests,1);
  assert.equal(saves,1);
  assert.equal(follower.running,false);
  assert.match(status.textContent,/准备语音模型失败.*HTTP 502/);
  assert.doesNotMatch(status.textContent,/Unexpected token|private-|<html>/);
  assert.equal(follower.transport.diagnostics().events.at(-1).stage,'prepare');
  assert.match(studio,/speechTransport:follower\.transport\.diagnostics\(\)/);
}

try {
  for(const test of [badResponseIsDiagnosedWithoutLeakingContent,speechFailuresLeaveTheSharedTrackAndOriginalErrorIntact,
      networkRetryRetainsSequenceAndLogsOnlyConfirmedProgress,recordStopDuringManualRetryStillSavesExactlyOnce]) {
    await test();
    console.log('PASS',test.name);
  }
} finally {globalThis.fetch=prior;}
