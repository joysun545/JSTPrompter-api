// Exercise the studio click listener with its actual workflow and transport.
// Only DOM, user media, HTTP and timers are simulated.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {SpeechFollower} from '../web/speech-presentation-v04310.js';
import {CaptureWorkflow} from '../web/workflow.js';

const studio=fs.readFileSync(new URL('../web/studio.js',import.meta.url),'utf8');
const code=studio.slice(studio.indexOf('const exportButton ='),studio.indexOf('async function init()'));
const bindExport=Function('$','document','media','workflow','prompt','follower','runtimeErrors',
  'notify','URL','setTimeout','clearTimeout','navigator','workspace','compactScreen',code);
const success=()=>Response.json({version:'0.4.3.10',latest_speech:{rows:[{text:'完成'}]}});
const prior=globalThis.fetch;

function harness(phone=false) {
  const files=[],requests=[],notices=[],timers=new Set(),urls=new Map();
  const button={textContent:'导出运行记录',disabled:false,
    setAttribute(k,v){this[k]=v;},removeAttribute(k){delete this[k];},
    addEventListener(name,handler){assert.equal(name,'click');this.click=handler;}};
  const url={createObjectURL(blob){const id=Symbol();urls.set(id,blob);return id;},
    revokeObjectURL(id){urls.delete(id);}};
  const document={body:{append(){}},createElement:()=>({remove(){},click(){
    if(document.fail)throw Error('blocked');
    files.push({name:this.download,blob:urls.get(this.href)});
  }})};
  const schedule=(fn,ms)=>{const timer={fn,ms};timers.add(timer);return timer;};
  const fire=ms=>{
    const timer=[...timers].find(t=>t.ms===ms);
    assert.ok(timer);timers.delete(timer);timer.fn();
  };
  const media={recording:false,events:[],snapshot(){return {cameras:[],microphones:[],recording:this.recording};},
    getDiagnostics(){return this.events.slice();},async enable(){},async record(){this.recording=true;},
    async stop(){this.recording=false;this.events.push({stage:'save_finished'});}};
  const prompt={lines:['第一段'],snapshot(){return {index:0,mode:'manual',lines:this.lines};},setPlaying(){}};
  const follower=new SpeechFollower();
  const workflow=new CaptureWorkflow({media,prompt,follower});
  const h={button,media,prompt,follower,workflow,files,requests,notices,document,fire,reply:success,
    async report(){return JSON.parse(await files.at(-1).blob.text());},
    unlocked(){
      assert.equal(button.disabled,false);assert.equal(button.textContent,'导出运行记录');
      assert.equal(button['aria-busy'],undefined);
      while(timers.size)fire(phone?60000:1000);
      assert.equal(urls.size,0);
    }};
  globalThis.fetch=(path,options)=>{requests.push({path,...options});return h.reply(options);};
  bindExport(id=>{assert.equal(id,'exportDiagnostics');return button;},document,media,workflow,prompt,
    follower,[],(message,error,link)=>{notices.push(message);h.link=link;},url,schedule,
    id=>timers.delete(id),{userAgent:'mock'},
    {diagnostics:()=>({revision:'M1.2',layout:phone?'phone':'desktop'})},{matches:phone});
  return h;
}

async function duplicateClicksDuringBodyReadAndNewTake() {
  const h=harness();
  let finish;
  h.reply=()=>new Response(new ReadableStream({start(c){finish=()=>{
    c.enqueue(new TextEncoder().encode('{"version":"test","latest_speech":null}'));c.close();
  };}}),{headers:{'Content-Type':'application/json'}});
  const pending=h.button.click();
  assert.equal(h.button.disabled,true);
  assert.equal(h.button['aria-busy'],'true');
  assert.match(h.button.textContent,/正在导出/);
  await Promise.all(Array.from({length:10},()=>h.button.click()));
  assert.equal(h.requests.length,1);
  const [request]=h.requests;
  assert.equal(request.path,'/api/diagnostics/latest');
  assert.equal(request.method,'GET');assert.equal(request.cache,'no-store');
  assert.equal(request.headers,undefined); // Browser handles gzip negotiation.
  h.prompt.lines=['第二段'];
  await h.workflow.toggleRecord();
  assert.equal(h.media.recording,true);
  finish();await pending;h.unlocked();
  assert.equal(h.files.length,1);
  assert.equal(h.files[0].blob.type,'application/json');
  assert.match(h.files[0].name,/^JoySun_V04310_Workbench_\d+\.json$/);
  const report=await h.report();
  assert.equal(report.version,'test');assert.equal(report.workflow.recording,false);
  assert.deepEqual(report.prompt.displayLines,['第一段']);
  assert.equal(report.speechTransport.events.at(-1).result,'ok');
  h.reply=success;
  const saving=h.workflow.stopRecording(),again=h.button.click();
  assert.match(h.button.textContent,/等待保存/);
  assert.equal(h.requests.length,1);
  await Promise.all([saving,again,h.button.click()]);h.unlocked();
  assert.equal(h.requests.length,2);assert.equal(h.files.length,2);
  const next=await h.report();
  assert.deepEqual(next.media,[{stage:'save_finished'}]);
  assert.deepEqual(next.prompt.displayLines,['第二段']);
  assert.deepEqual(next.server.latest_speech.rows,[{text:'完成'}]);
}

async function waitForSpeechStopAndIgnoreFastDoubleClick() {
  const h=harness();
  let finish;
  h.follower.session={stopPromise:new Promise(resolve=>{finish=resolve;})};
  const pending=h.button.click({detail:1});
  assert.match(h.button.textContent,/等待保存/);
  assert.equal(h.requests.length,0);
  await h.button.click({detail:1});
  finish();
  await pending;h.unlocked();
  await h.button.click({detail:2});
  assert.equal(h.requests.length,1);
  assert.equal(h.files.length,1);
  await h.button.click({detail:1});h.unlocked();
  assert.equal(h.files.length,2);
}

async function conflictSkipsDownloadAndErrorsAllowRetry() {
  const h=harness();
  h.reply=()=>Response.json({error:'busy'},{status:409,headers:{'Retry-After':'2'}});
  await h.button.click();h.unlocked();
  assert.equal(h.files.length,0);assert.match(h.notices.at(-1),/已有运行记录正在导出/);
  h.reply=()=>new Response('<html>private-error</html>',{status:502,headers:{'Content-Type':'text/html'}});
  await h.button.click();h.unlocked();
  const local=await h.report();
  assert.match(local.server.error,/HTTP 502/);assert.doesNotMatch(local.server.error,/private-error/);
  assert.deepEqual(local.prompt.displayLines,['第一段']);assert.match(h.notices.at(-1),/本地诊断/);
  h.reply=success;h.document.fail=true;
  await h.button.click();h.unlocked();
  assert.equal(h.files.length,1);assert.match(h.notices.at(-1),/导出失败/);
  h.document.fail=false;
  await h.button.click();h.unlocked();
  assert.equal(h.files.length,2);assert.equal(h.requests.length,4);
}

async function timeoutDoesNotCancelSaveOrBlockRetry() {
  const h=harness();
  let save;
  h.media.stop=()=>new Promise(resolve=>{save=resolve;});
  const saving=h.workflow.stopRecording(),waiting=h.button.click();
  h.fire(60000);await waiting;h.unlocked();
  assert.equal(h.workflow.phase,'stopping');assert.equal(h.requests.length,0);
  assert.match((await h.report()).server.error,/超时/);
  save();await saving;
  h.reply=({signal})=>new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(signal.reason)));
  const stuck=h.button.click();
  h.fire(60000);await stuck;h.unlocked();
  assert.equal(h.requests[0].signal.aborted,true);
  const local=await h.report();
  assert.match(local.server.error,/超时/);assert.equal(local.speechTransport.events.at(-1).result,'aborted');
  h.reply=success;
  await h.button.click();h.unlocked();
  assert.equal(h.requests.length,2);assert.equal(h.files.length,3);
  assert.ok((await h.report()).server.latest_speech);
}

async function phoneReportContainsOriginalDataAndLayout() {
  const h=harness(true);
  h.follower.transport.audioCapture={adaptive:true,receivedSamples:15023,acceptedSamples:15023};
  await h.button.click();
  const report=await h.report();
  assert.deepEqual(report.speechTransport.audioCapture,h.follower.transport.audioCapture);
  assert.deepEqual(report.display,{revision:'M1.2',layout:'phone'});
  assert.equal(report.server.latest_speech.rows[0].text,'完成');
  assert.equal(report.prompt.displayLines[0],'第一段');
  assert.ok(h.link.download.endsWith('.json'));
  h.link.click();
  assert.equal(h.files.length,2);
  assert.equal(h.files[0].blob,h.files[1].blob);
  assert.equal(h.requests.length,1);
  h.unlocked();
}

try {
  for(const test of [phoneReportContainsOriginalDataAndLayout,duplicateClicksDuringBodyReadAndNewTake,waitForSpeechStopAndIgnoreFastDoubleClick,
    conflictSkipsDownloadAndErrorsAllowRetry,timeoutDoesNotCancelSaveOrBlockRetry]) {
    await test();
    console.log('PASS',test.name);
  }
} finally {globalThis.fetch=prior;}
