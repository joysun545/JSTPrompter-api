import assert from 'node:assert/strict';
import {CaptureWorkflow} from '../web/workflow.js';
const tick=()=>new Promise(r=>setImmediate(r));
async function until(check){for(let i=0;i<100;i++){if(check())return;await tick();}throw Error('state not reached');}
function harness({prepare=null,enable=null,attach=null,sleep=null,mode='speech',finished=false,index=3}={}) {
  const state={mode,finished,index,playing:false,lines:['甲','乙','丙','丁','戊']};
  const calls={enable:0,record:0,save:0,attach:0,stop:0,prepare:0,seeks:[]};const notices=[],phases=[];
  const media={recording:false,audioOn:true,
    snapshot(){return {recording:this.recording,audioOn:this.audioOn};},audioStream:{live:true},
    async enable(){calls.enable++;if(enable)await enable();},
    async record(){calls.record++;this.recording=true;},
    async stop(){calls.save++;this.recording=false;return {ready:1};}};
  const prompt={snapshot:()=>({...state}),seek(i){state.index=i;state.finished=false;},
    setPlaying(value){if(value && state.finished){state.index=0;state.finished=false;}state.playing=value;}};
  const follower={running:false,seek(i){calls.seeks.push(i);},async start(stream,lines,i){calls.attach++;assert.equal(stream,media.audioStream);assert.equal(i,state.index);if(attach)await attach();this.running=true;},
    async stop(){calls.stop++;this.running=false;}};
  const workflow=new CaptureWorkflow({media,prompt,follower,
    prepareSpeech:async(signal)=>{calls.prepare++;if(prepare)await prepare(signal);return {loaded:true};},
    onNotice:(...args)=>notices.push(args),onPhase:p=>phases.push(p),sleep});
  return {workflow,media,prompt,follower,state,calls,notices,phases};
}
async function prepareFailureKeepsRecording(){
 const h=harness({prepare:async()=>{throw Error('model unavailable');}});
 await h.workflow.toggleRecord();assert.equal(h.media.recording,true);assert.equal(h.calls.record,1);
 assert.equal(h.calls.save,0);assert.equal(h.state.mode,'speech');assert.equal(h.state.index,3);
 assert.equal(h.state.playing,false);assert.ok(h.notices[0][0].includes('model unavailable'));
}
async function attachFailureKeepsRecording(){
 const h=harness({attach:async()=>{throw Error('speech session failed');}});
 await h.workflow.toggleRecord();await until(()=>h.notices.length>0);assert.equal(h.media.recording,true);assert.equal(h.calls.save,0);
 assert.equal(h.state.index,3);assert.equal(h.follower.running,false);
 assert.ok(h.notices[0][0].includes('录像继续中'));
}
async function cameraFailureIsExplicitAndRetryable(){
 let attempt=0;const h=harness({enable:async()=>{if(!attempt++)throw Error('camera denied');}});
 await assert.rejects(h.workflow.toggleRecord(),/camera denied/);assert.equal(h.calls.record,0);
 assert.equal(h.workflow.phase,'idle');assert.equal(h.workflow.recordTask,null);
 await h.workflow.toggleRecord();assert.equal(h.media.recording,true);
}
async function retrySpeechDoesNotRecreateTake(){
 let attempt=0;const h=harness({prepare:async()=>{if(!attempt++)throw Error('first load failed');}});
 await h.workflow.toggleRecord();assert.equal(h.state.playing,false);
 await h.workflow.startPrompt();assert.equal(h.state.playing,true);assert.equal(h.follower.running,true);
 assert.equal(h.calls.record,1);assert.equal(h.calls.save,0);assert.equal(h.state.index,3);
}
async function cancelledCountdownNeverStartsRecorder(){
 let entered=false;const h=harness({sleep:async(ms,signal)=>{entered=true;await new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(new DOMException('cancel','AbortError')),{once:true}));}});
 const pending=h.workflow.toggleRecord({countdown:3});await until(()=>entered);
 h.workflow.cancelStart();await pending;assert.equal(h.calls.record,0);assert.equal(h.calls.attach,0);
 assert.equal(h.workflow.phase,'idle');
}
async function cancelledLoadNeverStartsGhostRecorder(){
 let attempt=0;const h=harness({prepare:async(signal)=>{if(attempt++)return;await new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(new DOMException('cancel','AbortError')),{once:true}));}});
 const pending=h.workflow.toggleRecord();await until(()=>h.calls.prepare===1);
 h.workflow.cancelStart();await pending;assert.equal(h.calls.record,0);
 await h.workflow.toggleRecord();assert.equal(h.calls.record,1);await until(()=>h.follower.running);assert.equal(h.follower.running,true);
}
async function duplicateRecordClickIsCancellationNotTwoTakes(){
 let entered=false;const h=harness({sleep:async(ms,signal)=>{entered=true;await new Promise((r,j)=>signal.addEventListener('abort',()=>j(new DOMException('cancel','AbortError')),{once:true}));}});
 const first=h.workflow.toggleRecord({countdown:3});await until(()=>entered);
 await h.workflow.toggleRecord({countdown:3});await first;
 assert.equal(h.calls.record,0);assert.equal(h.workflow.phase,'idle');
}
async function normalStopSavesOnceAndKeepsPosition(){
 const h=harness();await h.workflow.toggleRecord();assert.equal(h.media.recording,true);
 await h.workflow.toggleRecord();assert.equal(h.calls.save,1);assert.equal(h.state.index,3);
 assert.equal(h.state.playing,false);assert.equal(h.workflow.phase,'idle');
}
async function followingFailureDoesNotStopRecording(){
 const h=harness();await h.workflow.toggleRecord();await until(()=>h.follower.running);h.follower.running=false;
 await h.workflow.stopPrompt();assert.equal(h.calls.save,0);assert.equal(h.media.recording,true);
 await h.workflow.toggleRecord();assert.equal(h.calls.save,1);
}
async function finishedPromptStartsAtChosenRow(){
 for(const mode of ['auto','speech']){
  const h=harness({mode,finished:true,index:3});await h.workflow.toggleRecord();await until(()=>h.state.playing);
  assert.equal(h.state.index,3);assert.equal(h.state.playing,true);assert.equal(h.media.recording,true);
 }
}
async function synchronousModesCanRestartAfterPause(){
 const h=harness({mode:'auto'});
 for(let i=0;i<3;i++){await h.workflow.startPrompt();assert.equal(h.state.playing,true);assert.equal(h.workflow.promptTask,null);await h.workflow.stopPrompt();}
 h.state.finished=true;await h.workflow.startPrompt();assert.equal(h.state.index,0,'Normal auto Play keeps its original completed-script restart behavior');await h.workflow.stopPrompt();
}
async function cancelledAttachmentCannotResumePromptLate(){
 let release;const gate=new Promise(r=>release=r);const h=harness({attach:()=>gate});
 const pending=h.workflow.startPrompt();await until(()=>h.calls.attach===1);
 await h.workflow.stopPrompt();release();await pending;
 assert.equal(h.state.playing,false);assert.equal(h.follower.running,false);assert.equal(h.state.index,3);
}
async function diagnosticsDescribeMediaAndSpeechSeparately(){
 const h=harness();await h.workflow.toggleRecord();await until(()=>h.follower.running);
 const report=h.workflow.getDiagnostics();assert.equal(report.recording,true);assert.equal(report.following,true);
 assert.ok(report.events.some(x=>x.stage==='recording_started'));
}
async function slowSpeechAttachmentNeverBlocksRecordingStop(){
 let release;const gate=new Promise(r=>release=r);const h=harness({attach:()=>gate});
 await h.workflow.toggleRecord();await until(()=>h.calls.attach===1);
 assert.equal(h.media.recording,true);assert.equal(h.workflow.phase,'idle');
 await h.workflow.stopRecording();assert.equal(h.calls.save,1);assert.equal(h.media.recording,false);
 release();await until(()=>h.workflow.promptTask===null);
 assert.equal(h.state.playing,false);assert.equal(h.follower.running,false);
}
async function selectionDuringPrepareBecomesRecognitionStart(){
 let release;const gate=new Promise(r=>release=r);const h=harness({prepare:()=>gate});
 let actualIndex=-1;h.follower.start=async(stream,lines,index)=>{actualIndex=index;h.follower.running=true;};
 const started=h.workflow.startPrompt();await until(()=>h.calls.prepare===1);h.prompt.seek(4);release();await started;
 assert.equal(actualIndex,4);assert.equal(h.state.index,4);assert.equal(h.state.playing,true);
}
async function selectionDuringAttachmentIsReconciled(){
 let release;const gate=new Promise(r=>release=r);const h=harness({attach:()=>gate});
 const started=h.workflow.startPrompt();await until(()=>h.calls.attach===1);h.prompt.seek(4);release();await started;
 assert.deepEqual(h.calls.seeks,[4]);assert.equal(h.state.index,4);assert.equal(h.state.playing,true);
}
async function backgroundPromptCompletionNotifiesControls(){
 const h=harness();const updates=[];h.workflow.onPromptState=()=>updates.push({starting:h.workflow.startingPrompt,playing:h.state.playing});
 await h.workflow.toggleRecord();await until(()=>h.workflow.promptTask===null);
 assert.deepEqual(updates.at(-1),{starting:false,playing:true});
 await h.workflow.stopPrompt();assert.deepEqual(updates.at(-1),{starting:false,playing:false});
}
for(const test of [backgroundPromptCompletionNotifiesControls,selectionDuringPrepareBecomesRecognitionStart,selectionDuringAttachmentIsReconciled,slowSpeechAttachmentNeverBlocksRecordingStop,prepareFailureKeepsRecording,attachFailureKeepsRecording,cameraFailureIsExplicitAndRetryable,
 retrySpeechDoesNotRecreateTake,cancelledCountdownNeverStartsRecorder,cancelledLoadNeverStartsGhostRecorder,
 duplicateRecordClickIsCancellationNotTwoTakes,normalStopSavesOnceAndKeepsPosition,followingFailureDoesNotStopRecording,
 finishedPromptStartsAtChosenRow,synchronousModesCanRestartAfterPause,cancelledAttachmentCannotResumePromptLate,
 diagnosticsDescribeMediaAndSpeechSeparately]){
 await test();console.log('PASS',test.name);
}
console.log('PASS 17 integrated recording/speech workflow checks');
