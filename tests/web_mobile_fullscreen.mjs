// Fallback coverage with a minimal DOM. Real rendering requires device testing.
import assert from 'node:assert/strict';
import {Prompter} from '../web/prompter-presentation.js';

function fakeNode(parentElement, id, inert=false) {
  const classes = new Set();
  const el = {parentElement, id, children: [], inert, isConnected:true, clientWidth:320,
    classList: {
      toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
      contains(name) { return classes.has(name); }
    },
    focus() { document.activeElement = el; }};
  parentElement?.children.push(el);
  return el;
}
for (const kind of ['native', 'rejected', 'missing', 'disabled']) {
  const body = fakeNode(null,'body'), main = fakeNode(body,'main'), side = fakeNode(body,'rail');
  const old = fakeNode(body,'disabled',true), toast = fakeNode(body,'toast');
  const stage = fakeNode(main,'stage'), open = fakeNode(main,'open');
  const doc = globalThis.document = Object.assign(new EventTarget(), {
    body, activeElement:open, fullscreenElement:null, fullscreenEnabled:kind!=='disabled',
    async exitFullscreen(){ this.fullscreenElement=null; },
  });
  const prompter = Object.assign(Object.create(Prompter.prototype), {
    fullscreenTarget:stage, playButton:fakeNode(stage,'play'), recordButton:fakeNode(stage,'rec'),
    handleFullscreen() {}, recordingState:{recording:true}, playing:true,
  });
  let requests=0;
  if (kind!=='missing') stage.requestFullscreen = async () => {
    requests++;
    if (kind==='rejected') throw Error('not available');
    doc.fullscreenElement=stage;
  };
  await Promise.all([prompter.toggleFullscreen(), ...(['native','rejected'].includes(kind)
    ? [prompter.toggleFullscreen()] : [])]);
  assert.equal(requests, ['native','rejected'].includes(kind) ? 1 : 0);
  assert.equal(prompter.isFullscreen(),true);
  assert.equal(stage.classList.contains('page-full'),kind!=='native');
  assert.equal(side.inert,kind!=='native');
  assert.equal(toast.inert,false);
  prompter.setFullscreenControls({record:'3秒取消',recordDisabled:false,playDisabled:true});
  assert.equal(prompter.recordButton.textContent,'3秒取消');
  assert.equal(prompter.playButton.disabled,true);
  prompter.setFullscreenControls({record:'停止录制',recordDisabled:false,playDisabled:false});
  assert.equal(prompter.recordButton.textContent,'停止录制');
  assert.equal(prompter.recordButton.disabled,false);
  assert.equal(prompter.playButton.textContent,'暂停');
  await prompter.toggleFullscreen();
  assert.equal(prompter.isFullscreen(),false);
  assert.equal(side.inert,false);
  assert.equal(old.inert,true);
  assert.equal(doc.activeElement,open);
  assert.ok(prompter.recordingState.recording && prompter.playing);
  assert.equal(prompter.fullscreenTarget,stage);
}
console.log('PASS native, rejected, missing and disabled fullscreen, focus, controls and capture state');
