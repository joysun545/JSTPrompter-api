// Exercise StudioMedia itself. All devices, codec output and storage are simulated.
import assert from 'node:assert/strict';
import {StudioMedia} from '../web/media.js';

const win = globalThis.window = new EventTarget();
const calls = [], draws = [], saved = [], uploads = [];
let mobile = true, supported;
class Track extends EventTarget {
  constructor(kind, settings = {}) {
    super();
    Object.assign(this, {kind, settings, readyState: 'live', label: kind});
  }
  getSettings() { return this.settings; }
  stop() { this.readyState = 'ended'; }
}
globalThis.MediaStream = class {
  constructor(tracks) { this.tracks = tracks; }
  getTracks() { return this.tracks; }
  getVideoTracks() { return this.tracks.filter(t => t.kind === 'video'); }
};
const devices = Object.assign(new EventTarget(), {
  async enumerateDevices() { return []; },
  async getUserMedia(c) {
    calls.push(c);
    if (!c.video) return new MediaStream([new Track('audio')]);
    const facingMode = c.video.deviceId ? 'environment' : 'user';
    return new MediaStream([new Track('video', {width: 1920, height: 1080, frameRate: 30, facingMode})]);
  }
});
Object.defineProperty(globalThis, 'navigator', {value: {mediaDevices: devices}, configurable: true});
class Video extends EventTarget {
  callbacks = 0;
  async play() {
    this.videoWidth = 1920; this.videoHeight = 1080;
    this.readyState = 1; this.dispatchEvent(new Event('loadedmetadata'));
    this.readyState = 2; this.dispatchEvent(new Event('loadeddata'));
  }
  requestVideoFrameCallback(fn) {
    this.callbacks++;
    if (!mobile) queueMicrotask(fn); // hidden mobile preview never receives a compositor callback
    return this.callbacks;
  }
}
globalThis.document = {
  createElement(tag) {
    assert.equal(tag, 'canvas');
    return {
      getContext() { return {drawImage(...args) { draws.push(args); }}; },
      captureStream() { return new MediaStream([new Track('video')]); }
    };
  }
};
win.MediaRecorder = globalThis.MediaRecorder = class {
  static isTypeSupported(type) { return type === supported; }
  constructor(stream, {mimeType}) {
    assert.deepEqual(stream.getTracks().map(t => t.kind), ['video', 'audio']);
    this.mimeType = mimeType;
  }
  start(ms) { assert.equal(ms, 1000); this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    this.ondataavailable({data: new Blob(['A'])});
    this.ondataavailable({data: new Blob(['B'])});
    this.onstop();
  }
};
globalThis.fetch = async (path, opts) => {
  if (opts.method === 'PUT') uploads.push([path, await opts.body.text()]);
  else if (path === '/api/recordings') saved.push(JSON.parse(opts.body));
  else {
    assert.equal(path, '/api/recordings/test/finish');
    assert.equal(JSON.parse(opts.body).count, 2);
  }
  return {ok: true, json: async () => ({id: 'test', ready: 1})};
};

const video = new Video(), media = new StudioMedia(video);
assert.equal(media.constraints('video', '').video.facingMode, undefined); // no matchMedia
win.matchMedia = () => ({matches: mobile});
assert.deepEqual(media.constraints('audio', ''), {audio: {}, video: false});
assert.deepEqual(media.constraints('video', '', undefined, 'native'), {audio: false, video: true});
await media.enable('both');
assert.equal(calls[0].video.facingMode.ideal, 'user');
assert.ok(video.muted && video.playsInline && video.autoplay);
const mic = media.audioStream, first = video.srcObject.getTracks()[0];
await media.select('video', 'rear-id');
assert.equal(first.readyState, 'ended');
assert.equal(media.audioStream, mic);
assert.equal(calls.at(-1).video.deviceId.exact, 'rear-id');
assert.equal(calls.at(-1).video.facingMode, undefined);
assert.equal(video.callbacks, 0);
assert.ok(media.getDiagnostics().some(x => x.requestedFacingMode === 'user'));
assert.ok(media.getDiagnostics().some(x => x.actualFacingMode === 'environment'));
assert.ok(!JSON.stringify(media.getDiagnostics()).includes('rear-id'));

for (supported of ['video/mp4', 'video/webm;codecs=vp8,opus']) {
  await media.record({title: '拍摄'});
  await assert.rejects(media.select('video', ''), /停止录制/);
  const result = await media.stop();
  assert.equal(result.ready, 1);
  assert.deepEqual(saved.at(-1), {title: '拍摄', mime: supported, width: 1080, height: 1920, fps: 30});
  assert.equal(draws[0][0], video);
  assert.deepEqual(draws[0].slice(1), [656.25, 0, 607.5, 1080, 0, 0, 1080, 1920]);
  assert.deepEqual(uploads.slice(-2), [['/api/recordings/test/chunks/0', 'A'], ['/api/recordings/test/chunks/1', 'B']]);
}
mobile = false;
await media.select('video', '');
assert.equal(video.callbacks, 1);
assert.deepEqual(calls.at(-1), {audio: false, video: {width: {ideal: 1920}, height: {ideal: 1080}, frameRate: {ideal: 30}}});
await media.disable();
media.dispose();
console.log('PASS simulated mobile camera, preview, device switch, clean crop, MP4/WebM chunks and desktop defaults');
