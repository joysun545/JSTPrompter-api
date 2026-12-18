import { workspaceFetch } from './session.js';
import {compactQuery} from './mobile.js';
// Capture happens in the browser. Only the clean recording is uploaded, never the prompt UI.
const preferredDevices = 'joysun.capture.devices.v1';
const kindName = {video: '摄像头', audio: '麦克风'};
const ratios = {'9:16': [9, 16], '16:9': [16, 9], '3:4': [3, 4], '1:1': [1, 1]};
const ACQUIRE_TIMEOUT_MS = 12000;
const PREVIEW_TIMEOUT_MS = 9000;
const PLAY_TIMEOUT_MS = 5000;
const RECORDER_STOP_TIMEOUT_MS = 2500;
const FINALIZE_TIMEOUT_MS = 100000;
const MAX_VIDEO_OPEN_ATTEMPTS = 4;
const HANDOFF_STORAGE = 'joysun.capture.handoff.v1';
const HANDOFF_INTERVAL_MS = 1200;

function mobileLayout() {
  return Boolean(globalThis.window?.matchMedia?.(compactQuery)?.matches);
}

function stopStream(stream) {
  stream?.getTracks().forEach(track => { if (track.readyState !== 'ended') track.stop(); });
}

function lifecycleError() {
  const error = new Error('当前页面的设备操作已取消，请在当前页面重新开启设备。');
  error.name = 'AbortError';
  return error;
}

function readHandoff() {
  try {
    const value = JSON.parse(sessionStorage.getItem(HANDOFF_STORAGE) || 'null');
    if (!value || typeof value.pageId !== 'string' || value.pageId.length > 80 ||
        !Number.isFinite(value.releasedAt) || value.releasedAt > Date.now() + 1000) return null;
    return {pageId: value.pageId, releasedAt: value.releasedAt,
      cameraLive: value.cameraLive === true, audioLive: value.audioLive === true,
      pendingVideo: value.pendingVideo === true, pendingAudio: value.pendingAudio === true,
      provisionalCount: Math.max(0, Math.min(8, Number(value.provisionalCount) || 0)),
      stoppedTrackCount: Math.max(0, Math.min(16, Number(value.stoppedTrackCount) || 0)),
      persisted: value.persisted === true};
  } catch { return null; }
}

function timeLimit(promise, milliseconds, message, onTimeout = () => {}) {
  let timer;
  const expired = new Promise((_, reject) => {
    timer = setTimeout(() => {
      onTimeout();
      const error = new Error(message);
      error.name = 'TimeoutError';
      reject(error);
    }, milliseconds);
  });
  return Promise.race([promise, expired]).finally(() => clearTimeout(timer));
}

function readSelection() {
  try {
    const saved = JSON.parse(localStorage.getItem(preferredDevices) || '{}');
    return {video: String(saved.video || ''), audio: String(saved.audio || '')};
  } catch {
    return {video: '', audio: ''};
  }
}

function liveTrack(stream) {
  return stream?.getTracks().find(track => track.readyState === 'live') || null;
}

function outputSize(ratio, shortEdge) {
  const [w, h] = ratios[ratio];
  const factor = shortEdge / Math.min(w, h);
  return {width: Math.round(w * factor / 2) * 2, height: Math.round(h * factor / 2) * 2};
}

function drawCentered(context, frame, sourceWidth, sourceHeight, width, height) {
  const scale = Math.max(width / sourceWidth, height / sourceHeight);
  const cropWidth = width / scale;
  const cropHeight = height / scale;
  context.drawImage(frame, (sourceWidth - cropWidth) / 2, (sourceHeight - cropHeight) / 2,
    cropWidth, cropHeight, 0, 0, width, height);
}

function friendlyDeviceError(error, kind) {
  const label = kindName[kind];
  const descriptions = {
    NotAllowedError: '权限未开启，请允许此网页访问设备，并检查系统隐私设置。',
    NotFoundError: '未找到所选设备，请检查连接或在设备列表中重新选择。',
    OverconstrainedError: '当前设备不可用，请重新选择设备或调低采集参数。',
    NotReadableError: '无法启动采集，可能被其他程序占用，或设备连接、驱动初始化失败。',
    AbortError: '启动中断，可能与设备连接、驱动或其他采集程序有关。',
    TimeoutError: '启动等待超时，请检查设备后重试。',
    CapturePendingError: '上一次启动仍在等待系统返回，请稍后重试；若一直没有返回，请关闭当前页面后重新打开。'
  };
  return new Error(label + (descriptions[error.name] || ('启动失败：' + error.message)), {cause: error});
}

async function request(path, options = {}, timeout = 18000) {
  const controller = new AbortController();
  const parent = options.signal;
  const abort = () => controller.abort();
  parent?.addEventListener('abort', abort, {once: true});
  if (parent?.aborted) controller.abort();
  const timer = setTimeout(abort, timeout);
  try {
    const response = await workspaceFetch(path, {...options, signal: controller.signal});
    if (!response.ok) {
      const problem = await response.json().catch(() => null);
      const detail = problem?.error || problem?.detail;
      throw new Error(typeof detail === 'string' ? detail : '录像服务返回 ' + response.status);
    }
    return response;
  } finally {
    clearTimeout(timer);
    parent?.removeEventListener('abort', abort);
  }
}

function jsonPost(value) {
  return {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(value)};
}

function chooseRecorder(stream, width, height, fps) {
  const types = ['video/mp4;codecs=avc1,mp4a.40.2', 'video/webm;codecs=vp8,opus',
    'video/webm;codecs=vp9,opus', 'video/mp4', 'video/webm'];
  const videoBitsPerSecond = Math.round(Math.min(32000000, Math.max(2500000, width * height * fps * 0.12)));
  for (const mimeType of types) {
    if (!MediaRecorder.isTypeSupported(mimeType)) continue;
    try {
      return new MediaRecorder(stream, {mimeType, videoBitsPerSecond, audioBitsPerSecond: 128000});
    } catch (error) {
      if (error.name !== 'NotSupportedError') throw error;
    }
  }
  throw new Error('浏览器没有可用的录像编码器。请在 Edge 或 Chrome 中打开本应用。');
}

async function waitForFrame(video, {stream = video.srcObject, requireMetadata = false, signal} = {}) {
  if (!requireMetadata && video.readyState >= 2 && video.videoWidth && video.videoHeight) return;
  await new Promise((resolve, reject) => {
    let metadata = !requireMetadata;
    let frameRequest = null;
    let settled = false;
    const cleanup = () => {
      clearTimeout(timer);
      for (const name of ['loadedmetadata', 'loadeddata', 'canplay']) video.removeEventListener(name, check);
      video.removeEventListener('error', failed);
      signal?.removeEventListener('abort', aborted);
      if (frameRequest !== null) video.cancelVideoFrameCallback?.(frameRequest);
    };
    const finish = error => {
      if (settled) return;
      settled = true;
      cleanup();
      error ? reject(error) : resolve();
    };
    const failed = () => {
      const error = new Error('摄像头预览解码失败，请重新启用设备。');
      error.name = 'PreviewError';
      finish(error);
    };
    const aborted = () => finish(new Error('摄像头预览启动已取消。'));
    const check = event => {
      if (video.srcObject !== stream || settled) return;
      if (event?.type === 'loadedmetadata') metadata = true;
      if (!metadata || !video.videoWidth || !video.videoHeight || video.readyState < 2) return;
      // The preview is hidden until activation. Mobile browsers can suspend
      // compositor callbacks for a hidden video even after decoding a frame.
      // Still require the new stream, metadata, decoded data and play().
      if (!video.requestVideoFrameCallback || mobileLayout()) return finish();
      if (frameRequest === null) frameRequest = video.requestVideoFrameCallback(() => {
        frameRequest = null;
        if (video.srcObject === stream && video.videoWidth && video.videoHeight) finish();
      });
    };
    const timer = setTimeout(() => {
      const error = new Error('摄像头未返回有效画面，请检查设备后重新启用。');
      error.name = 'TimeoutError';
      finish(error);
    }, PREVIEW_TIMEOUT_MS);
    for (const name of ['loadedmetadata', 'loadeddata', 'canplay']) video.addEventListener(name, check);
    video.addEventListener('error', failed, {once: true});
    signal?.addEventListener('abort', aborted, {once: true});
    if (signal?.aborted) aborted();
    else check();
  });
}

// The frame-driven path also processes a camera when the browser preview is in the background.
function cleanVideoTrack(source, video, width, height, fps, onFailure) {
  const settings = source.getSettings();
  if (settings.width === width && settings.height === height &&
      (!settings.frameRate || settings.frameRate <= fps + 0.1)) {
    return {track: source, close() {}};
  }
  if (window.MediaStreamTrackProcessor && window.MediaStreamTrackGenerator && window.VideoFrame && window.OffscreenCanvas) {
    const canvas = new OffscreenCanvas(width, height);
    const context = canvas.getContext('2d', {alpha: false, desynchronized: true});
    if (!context) throw new Error('无法创建视频画布，请重新打开浏览器。');
    const generator = new MediaStreamTrackGenerator({kind: 'video'});
    const reader = new MediaStreamTrackProcessor({track: source}).readable.getReader();
    const writer = generator.writable.getWriter();
    let closing = false;
    let heldInput = null;
    let heldOutput = null;
    let lastTimestamp = -Infinity;
    const pump = async () => {
      try {
        while (!closing) {
          const {value: frame, done} = await reader.read();
          if (done) break;
          if (closing) { frame.close(); break; }
          heldInput = frame;
          try {
            if (frame.timestamp - lastTimestamp < 1000000 / fps * 0.9) continue;
            lastTimestamp = frame.timestamp;
            drawCentered(context, frame, frame.displayWidth, frame.displayHeight, width, height);
            const output = new VideoFrame(canvas, {timestamp: frame.timestamp});
            heldOutput = output;
            try { await writer.write(output); }
            finally { if (heldOutput === output) { heldOutput = null; output.close(); } }
          } finally { if (heldInput === frame) { heldInput = null; frame.close(); } }
        }
        if (!closing) onFailure('摄像头的视频流已结束');
      } catch (error) {
        if (!closing) onFailure('处理拍摄画面时中断：' + error.message);
      }
    };
    pump();
    return {track: generator, close() {
      if (closing) return;
      closing = true;
      // Page teardown cannot wait for a blocked writer's asynchronous finally.
      if (heldOutput) { const frame = heldOutput; heldOutput = null; frame.close(); }
      if (heldInput) { const frame = heldInput; heldInput = null; frame.close(); }
      reader.cancel().catch(() => {});
      writer.abort().catch(() => {});
      generator.stop();
    }};
  }
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d', {alpha: false});
  if (!context || !canvas.captureStream) throw new Error('浏览器不支持按所选比例录制，请使用 Edge 或 Chrome。');
  const draw = () => {
    if (video.readyState >= 2 && video.videoWidth) {
      drawCentered(context, video, video.videoWidth, video.videoHeight, width, height);
    }
  };
  draw();
  const track = canvas.captureStream(fps).getVideoTracks()[0];
  const timer = setInterval(draw, 1000 / fps);
  let closed = false;
  return {track, foregroundOnly: true, close() {
    if (closed) return;
    closed = true; clearInterval(timer); if (track.readyState !== 'ended') track.stop();
  }};
}

export class StudioMedia {
  constructor(videoElement, {onChange = () => {}, onLevel = () => {}, onNotice = () => {}, onPageHide = () => {}} = {}) {
    this.video = videoElement;
    this.video.muted = true;
    this.video.autoplay = true;
    this.video.playsInline = true;
    this.onChange = onChange;
    this.onLevel = onLevel;
    this.onNotice = onNotice;
    this.preferences = readSelection();
    this.streams = {video: null, audio: null};
    this.devices = [];
    this.quality = {ratio: '9:16', height: 1080, fps: 30};
    this.operations = Promise.resolve();
    this.session = null;
    this.lastSaved = null;
    this.meter = null;
    this.refreshId = 0;
    this.captureDiagnostics = [];
    this.pendingDownloads = new Set();
    this.pendingAcquisitions = {video: null, audio: null};
    this.captureProfile = null;
    this.pageId = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
    this.generation = 0;
    this.disposed = false;
    this.lifecycleAbort = new AbortController();
    this.provisionalStreams = new Set();
    this.previewAborts = new Set();
    this.setupCaptures = new Set();
    this.setupAborts = new Set();
    this.previousRelease = readHandoff();
    this.handoffPending = Boolean(this.previousRelease?.cameraLive || this.previousRelease?.pendingVideo);
    this.lastRelease = null;
    this.onDeviceChange = () => {
      if (!this.disposed) this.refresh().catch(error => { if (!this.disposed) this.onNotice(error.message); });
    };
    navigator.mediaDevices?.addEventListener('devicechange', this.onDeviceChange);
    this.preventLoss = event => {
      if (this.session || this.pendingDownloads.size) { event.preventDefault(); event.returnValue = ''; }
    };
    window.addEventListener('beforeunload', this.preventLoss);
    this.pageHide = event => {
      if (this.disposed) return;
      const summary = this.dispose({persisted: Boolean(event.persisted)});
      try { Promise.resolve(onPageHide(summary)).catch(() => {}); } catch {}
    };
    this.pageShow = event => { if (event.persisted) this.restore(); };
    window.addEventListener('pagehide', this.pageHide);
    window.addEventListener('pageshow', this.pageShow);
    if (this.previousRelease) this.diagnose('lifecycle', 'previous_page_release', {
      ...this.previousRelease, previousPageId: this.previousRelease.pageId, pageId: this.pageId});
  }

  current(generation) { return !this.disposed && this.generation === generation; }

  assertCurrent(generation) { if (!this.current(generation)) throw lifecycleError(); }

  getLifecycleDiagnostics() {
    return {pageId: this.pageId, generation: this.generation, disposed: this.disposed,
      previousRelease: this.previousRelease ? {...this.previousRelease} : null,
      lastRelease: this.lastRelease ? {...this.lastRelease} : null};
  }

  dispose({persisted = false} = {}) {
    if (this.disposed) return this.lastRelease;
    const provisional = [...this.provisionalStreams];
    const allStreams = [this.streams.video, this.streams.audio, this.video.srcObject, ...provisional];
    const tracks = new Set(allStreams.flatMap(stream => stream?.getTracks() || []));
    const summary = {pageId: this.pageId, releasedAt: Date.now(),
      cameraLive: Boolean(liveTrack(this.streams.video) || allStreams.some(stream => stream?.getVideoTracks?.().some(track => track.readyState === 'live'))),
      audioLive: Boolean(liveTrack(this.streams.audio)),
      pendingVideo: Boolean(this.pendingAcquisitions.video), pendingAudio: Boolean(this.pendingAcquisitions.audio),
      provisionalCount: provisional.length, stoppedTrackCount: 0, persisted};
    this.disposed = true;
    this.generation++;
    this.refreshId++;
    this.lifecycleAbort.abort();
    for (const token of Object.values(this.pendingAcquisitions)) {
      if (token) { token.abandoned = true; token.cancel?.(); }
    }
    for (const controller of this.previewAborts) controller.abort();
    this.previewAborts.clear();
    for (const controller of this.setupAborts) controller.abort();
    this.setupAborts.clear();
    for (const capture of this.setupCaptures) { try { capture.close(); } catch {} }
    this.setupCaptures.clear();
    const session = this.session;
    this.session = null;
    if (session) {
      // beforeunload already warns about an unfinished recording. A confirmed
      // departure releases hardware synchronously; it cannot promise a save.
      session.finished = true;
      clearTimeout(session.stopTimer);
      session.saveAbort.abort();
      session.recorder.onstop = session.recorder.onerror = session.recorder.ondataavailable = null;
      if (session.recorder.state !== 'inactive') { try { session.recorder.stop(); } catch {} }
      try { session.capture.close(); } catch {}
      session.pieces.length = 0;
      session.reject(lifecycleError());
    }
    this.streams = {video: null, audio: null};
    this.captureProfile = null;
    try { this.video.pause?.(); } catch {}
    this.video.srcObject = null;
    for (const track of tracks) {
      if (track.readyState !== 'ended') { try { track.stop(); summary.stoppedTrackCount++; } catch {} }
    }
    this.provisionalStreams.clear();
    try { this.stopMeter(); } catch {}
    navigator.mediaDevices?.removeEventListener?.('devicechange', this.onDeviceChange);
    this.lastRelease = summary;
    this.diagnose('lifecycle', 'pagehide_released', {...summary, generation: this.generation});
    try { sessionStorage.setItem(HANDOFF_STORAGE, JSON.stringify(summary)); } catch {}
    return {...summary};
  }

  restore() {
    if (!this.disposed) return;
    this.disposed = false;
    this.generation++;
    this.lifecycleAbort = new AbortController();
    this.operations = Promise.resolve();
    this.previousRelease = this.lastRelease;
    this.handoffPending = Boolean(this.previousRelease?.cameraLive || this.previousRelease?.pendingVideo);
    navigator.mediaDevices?.addEventListener?.('devicechange', this.onDeviceChange);
    this.diagnose('lifecycle', 'pageshow_restored', {pageId: this.pageId, generation: this.generation});
    this.emit();
  }

  async waitForHandoff(generation) {
    this.assertCurrent(generation);
    if (!this.handoffPending) return;
    this.handoffPending = false;
    const waitMs = Math.max(0, Math.min(HANDOFF_INTERVAL_MS,
      (this.previousRelease?.releasedAt || 0) + HANDOFF_INTERVAL_MS - Date.now()));
    this.diagnose('lifecycle', 'camera_handoff_wait', {pageId: this.pageId,
      previousPageId: this.previousRelease?.pageId, waitMs});
    if (waitMs) await new Promise((resolve, reject) => {
      const signal = this.lifecycleAbort.signal;
      const cancelled = () => { clearTimeout(timer); signal.removeEventListener('abort', cancelled); reject(lifecycleError()); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', cancelled); resolve(); }, waitMs);
      signal.addEventListener('abort', cancelled, {once: true});
      if (signal.aborted) cancelled();
    });
    this.assertCurrent(generation);
  }

  get audioStream() {
    return liveTrack(this.streams.audio) ? this.streams.audio : null;
  }

  snapshot() {
    const details = kind => {
      const track = liveTrack(this.streams[kind]);
      return track ? {...track.getSettings(), label: track.label} : null;
    };
    return {
      cameras: this.devices.filter(d => d.kind === 'videoinput'),
      microphones: this.devices.filter(d => d.kind === 'audioinput'),
      cameraId: this.preferences.video, microphoneId: this.preferences.audio,
      videoOn: Boolean(liveTrack(this.streams.video)), audioOn: Boolean(this.audioStream),
      recording: this.session?.phase === 'recording', saving: this.session?.phase === 'saving',
      captureProfile: this.captureProfile, cameraAcquiring: Boolean(this.pendingAcquisitions.video),
      startedAt: this.session?.startedAt || 0, actualVideo: details('video'), actualAudio: details('audio'),
      lastSaved: this.lastSaved, captureDiagnostics: this.getDiagnostics(), lifecycle: this.getLifecycleDiagnostics(), ...this.quality
    };
  }

  getDiagnostics() { return this.captureDiagnostics.map(row => ({...row})); }

  diagnose(kind, stage, details = {}) {
    // Device identifiers and raw constraint objects are intentionally excluded.
    const row = {time: new Date().toISOString(), kind, stage};
    for (const key of ['errorName', 'label', 'selectedDevice', 'late', 'fallback', 'phase',
      'profile', 'requestedWidth', 'requestedHeight', 'requestedFps', 'actualWidth',
      'actualHeight', 'actualFps', 'requestedFacingMode', 'actualFacingMode',
      'elapsedMs', 'attempt', 'pageId', 'previousPageId',
      'releasedAt', 'cameraLive', 'audioLive', 'pendingVideo', 'pendingAudio', 'provisionalCount',
      'stoppedTrackCount', 'persisted', 'generation', 'waitMs']) {
      if (details[key] !== undefined) row[key] = details[key];
    }
    this.captureDiagnostics.push(row);
    if (this.captureDiagnostics.length > 80) this.captureDiagnostics.shift();
  }

  saveSelection(kind, id) {
    this.preferences[kind] = id;
    try { localStorage.setItem(preferredDevices, JSON.stringify(this.preferences)); } catch {}
  }

  emit() { if (!this.disposed) this.onChange(this.snapshot()); }

  async refresh(generation = this.generation) {
    this.assertCurrent(generation);
    const id = ++this.refreshId;
    if (!navigator.mediaDevices?.enumerateDevices) {
      throw new Error('当前页面无法访问设备，请在 Edge 或 Chrome 中通过 HTTPS 打开工作台。');
    }
    const devices = await navigator.mediaDevices.enumerateDevices();
    this.assertCurrent(generation);
    if (id === this.refreshId) {
      this.devices = devices;
      this.emit();
    }
    return this.snapshot();
  }

  schedule(task) {
    const generation = this.generation;
    const next = this.operations.then(() => { this.assertCurrent(generation); return task(generation); });
    this.operations = next.catch(() => {});
    return next;
  }

  checkIdle() {
    if (this.session) throw new Error('请先停止录制并等待保存，再调整采集设备。');
  }

  constraints(kind, id, quality = this.quality, profile = 'requested') {
    const specific = id ? {deviceId: {exact: id}} : {};
    if (kind === 'audio') return {audio: specific, video: false};
    if (profile === 'native') return {audio: false, video: id ? specific : true};
    // An explicit device always wins. Phones without a front camera can
    // still satisfy this optional preference with their available camera.
    if (!id && mobileLayout()) specific.facingMode = {ideal: 'user'};
    const landscape = outputSize('16:9', quality.height);
    return {audio: false, video: {...specific, width: {ideal: landscape.width},
      height: {ideal: landscape.height}, frameRate: {ideal: quality.fps}}};
  }

  async acquire(kind, id, profile = 'requested', generation = this.generation) {
    this.assertCurrent(generation);
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('请在支持媒体采集的浏览器中通过 HTTPS 打开工作台。');
    if (this.pendingAcquisitions[kind]) {
      this.diagnose(kind, 'native_request_pending', {profile, selectedDevice: Boolean(id)});
      const error = new Error('上一次' + kindName[kind] + '启动仍在等待系统返回。');
      error.name = 'CapturePendingError';
      throw error;
    }
    const constraints = this.constraints(kind, id, this.quality, profile);
    const requested = kind === 'video' && constraints.video !== true ? constraints.video : {};
    this.diagnose(kind, 'getUserMedia_start', {profile, selectedDevice: Boolean(id),
      requestedWidth: requested.width?.ideal, requestedHeight: requested.height?.ideal,
      requestedFps: requested.frameRate?.ideal, requestedFacingMode: requested.facingMode?.ideal});
    const started = performance.now();
    const token = {abandoned: false};
    const cancelled = new Promise((_, reject) => {
      token.cancel = () => { token.abandoned = true; reject(lifecycleError()); };
    });
    this.pendingAcquisitions[kind] = token;
    const pending = Promise.resolve().then(() => {
      this.assertCurrent(generation);
      return navigator.mediaDevices.getUserMedia(constraints);
    })
      .then(stream => {
        if (token.abandoned || !this.current(generation)) {
          stopStream(stream);
          this.diagnose(kind, 'late_stream_released', {late: true, profile});
        } else this.provisionalStreams.add(stream);
        return stream;
      }).finally(() => {
        if (this.pendingAcquisitions[kind] === token) this.pendingAcquisitions[kind] = null;
        if (token.abandoned && this.current(generation)) this.emit();
      });
    try {
      const stream = await timeLimit(Promise.race([pending, cancelled]), ACQUIRE_TIMEOUT_MS,
        kindName[kind] + '启动等待超时。', () => { token.abandoned = true; });
      this.assertCurrent(generation);
      const track = liveTrack(stream), settings = track?.getSettings?.() || {};
      this.diagnose(kind, 'getUserMedia_ready', {profile, label: track?.label || '',
        actualWidth: settings.width, actualHeight: settings.height, actualFps: settings.frameRate,
        actualFacingMode: kind === 'video' && mobileLayout() ? settings.facingMode : undefined,
        elapsedMs: Math.round(performance.now() - started)});
      return stream;
    } catch (error) {
      this.diagnose(kind, 'getUserMedia_error', {errorName: error.name, profile,
        elapsedMs: Math.round(performance.now() - started)});
      throw error;
    }
  }

  async activate(kind, id = this.preferences[kind], generation = this.generation) {
    this.assertCurrent(generation);
    if (kind === 'video') await this.waitForHandoff(generation);
    this.assertCurrent(generation);
    let old = this.streams[kind];
    let fresh = null;
    let selected = id;
    let defaultTried = !id;
    let handoverRetried = false;
    let profile = 'requested';
    let oldProfile = this.captureProfile;
    let lastError = null;
    let previewAbort = null;
    try {
      for (let attempt = 1; ; attempt++) {
        if (kind === 'video' && attempt > MAX_VIDEO_OPEN_ATTEMPTS) throw lastError;
        this.diagnose(kind, 'activate_attempt', {profile, attempt, selectedDevice: Boolean(selected)});
        try { fresh = await this.acquire(kind, selected, profile, generation); this.assertCurrent(generation); break; }
        catch (error) {
          this.assertCurrent(generation);
          lastError = error;
          if (!defaultTried && ['NotFoundError', 'OverconstrainedError'].includes(error.name)) {
            defaultTried = true;
            selected = '';
            this.diagnose(kind, 'default_device_fallback', {fallback: true, errorName: error.name});
            this.onNotice('上次选择的' + kindName[kind] + '不可用，正在尝试系统默认设备。');
            continue;
          }
          if (kind === 'video' && ['NotReadableError', 'AbortError'].includes(error.name)) {
            if (!handoverRetried && liveTrack(old)) {
              handoverRetried = true;
              this.diagnose(kind, 'exclusive_switch_release_old', {label: liveTrack(old).label, errorName: error.name});
              // Some USB drivers cannot open a second camera while the first
              // is live. Release only the old video; the microphone stays live.
              this.release('video');
              old = null;
              oldProfile = null;
              this.emit();
              await new Promise(resolve => setTimeout(resolve, 250));
              this.assertCurrent(generation);
              continue;
            }
            if (profile !== 'native') {
              profile = 'native';
              this.diagnose(kind, 'compatibility_profile_fallback', {
                profile, selectedDevice: Boolean(selected), errorName: error.name, fallback: true});
              this.onNotice('正在以设备默认采集参数重试摄像头；录像输出设置保持不变。');
              await new Promise(resolve => setTimeout(resolve, 250));
              this.assertCurrent(generation);
              continue;
            }
          }
          throw error;
        }
      }
      const track = liveTrack(fresh);
      if (!track) throw new Error(kindName[kind] + '未返回可用的输入轨道。');
      if (kind === 'video') {
        previewAbort = new AbortController();
        this.previewAborts.add(previewAbort);
        const frameReady = waitForFrame(this.video, {stream: fresh, requireMetadata: true, signal: previewAbort.signal});
        // Observe rejection immediately even if play() itself fails first.
        frameReady.catch(() => {});
        this.video.srcObject = fresh;
        this.diagnose(kind, 'preview_start', {label: track.label});
        await Promise.all([
          timeLimit(Promise.resolve().then(() => { this.assertCurrent(generation); return this.video.play(); }), PLAY_TIMEOUT_MS, '摄像头预览播放超时。'),
          frameReady
        ]);
        this.assertCurrent(generation);
        if (track.readyState !== 'live') throw new Error('摄像头在启动预览时已断开。');
        this.diagnose(kind, 'preview_frame_ready', {label: track.label});
      }
      this.streams[kind] = fresh;
      this.provisionalStreams.delete(fresh);
      if (kind === 'video') this.captureProfile = profile;
      if (kind === 'audio') {
        this.stopMeter();
        this.startMeter(fresh);
      }
      stopStream(old);
      this.saveSelection(kind, selected);
      track.addEventListener('ended', () => {
        if (!this.current(generation)) return;
        if (this.streams[kind] !== fresh) return;
        this.diagnose(kind, 'track_ended', {label: track.label});
        this.release(kind);
        this.captureInterrupted(kindName[kind] + '已断开，请重新选择设备。');
        this.refresh().catch(() => this.emit());
      }, {once: true});
      this.emit();
      return selected;
    } catch (error) {
      previewAbort?.abort();
      this.provisionalStreams.delete(fresh);
      stopStream(fresh);
      this.assertCurrent(generation);
      if (this.streams[kind] === fresh) this.streams[kind] = liveTrack(old) ? old : null;
      if (kind === 'video' && this.video.srcObject === fresh) {
        this.video.srcObject = liveTrack(old) ? old : null;
        if (this.video.srcObject) timeLimit(Promise.resolve().then(() => { this.assertCurrent(generation); return this.video.play(); }), PLAY_TIMEOUT_MS, '恢复摄像头预览超时。').catch(() => {});
      }
      if (kind === 'video') this.captureProfile = liveTrack(this.streams.video) ? oldProfile : null;
      this.diagnose(kind, 'activate_failed', {errorName: error.name});
      this.emit();
      throw friendlyDeviceError(error, kind);
    } finally {
      if (previewAbort) this.previewAborts.delete(previewAbort);
    }
  }

  captureInterrupted(message) {
    this.diagnose('recording', 'capture_interrupted', {phase: this.session?.phase || 'idle'});
    if (this.session?.phase === 'recording') {
      this.onNotice(message + ' 正在保存已录制片段。');
      this.stop().catch(error => this.onNotice(error.message));
    } else {
      this.onNotice(message);
    }
    this.emit();
  }

  enable(kind = 'both') {
    return this.schedule(async generation => {
      this.checkIdle();
      const errors = [];
      for (const input of kind === 'both' ? ['video', 'audio'] : [kind]) {
        if (!(input in kindName)) throw new Error('未知输入设备。');
        if (!liveTrack(this.streams[input])) {
          try { await this.activate(input, this.preferences[input], generation); }
          catch (error) { this.assertCurrent(generation); errors.push(error.message); }
        }
      }
      await this.refresh(generation);
      this.assertCurrent(generation);
      if (errors.length) throw new Error(errors.join(' '));
      return this.snapshot();
    });
  }

  release(kind) {
    const old = this.streams[kind];
    this.streams[kind] = null;
    if (kind === 'video') { this.video.srcObject = null; this.captureProfile = null; }
    if (kind === 'audio') this.stopMeter();
    old?.getTracks().forEach(t => t.stop());
  }

  disable(kind = 'both') {
    return this.schedule(() => {
      this.checkIdle();
      for (const input of kind === 'both' ? ['video', 'audio'] : [kind]) this.release(input);
      this.emit();
      return this.snapshot();
    });
  }

  select(kind, deviceId = '') {
    return this.schedule(async generation => {
      this.checkIdle();
      if (!(kind in kindName)) throw new Error('未知输入设备。');
      if (this.preferences[kind] !== deviceId && liveTrack(this.streams[kind])) {
        deviceId = await this.activate(kind, deviceId, generation);
      }
      this.assertCurrent(generation);
      this.saveSelection(kind, deviceId);
      await this.refresh(generation);
      this.assertCurrent(generation);
      return this.snapshot();
    });
  }

  configure(partial = {}) {
    return this.schedule(async generation => {
      this.checkIdle();
      const quality = {...this.quality, ...partial};
      quality.height = Number(quality.height);
      quality.fps = Number(quality.fps);
      if (!(quality.ratio in ratios) || ![720, 1080, 1440, 2160].includes(quality.height) ||
          ![24, 25, 30, 60].includes(quality.fps)) throw new Error('画幅、分辨率或帧率无效。');
      const camera = liveTrack(this.streams.video);
      if (camera && this.captureProfile !== 'native' &&
          (quality.height !== this.quality.height || quality.fps !== this.quality.fps)) {
        const {width, height, frameRate} = this.constraints('video', '', quality).video;
        try { await camera.applyConstraints({width, height, frameRate}); this.assertCurrent(generation); }
        catch (error) { throw friendlyDeviceError(error, 'video'); }
      }
      this.quality = quality;
      this.emit();
      return this.snapshot();
    });
  }

  startMeter(stream) {
    try {
      const context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      const source = context.createMediaStreamSource(stream);
      source.connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      const generation = this.generation;
      const timer = setInterval(() => {
        if (!this.current(generation)) return;
        analyser.getFloatTimeDomainData(samples);
        let energy = 0;
        for (const sample of samples) energy += sample * sample;
        const rms = Math.sqrt(energy / samples.length);
        this.onLevel(Math.max(0, Math.min(1, (20 * Math.log10(Math.max(0.001, rms)) + 60) / 60)));
      }, 90);
      this.meter = {context, source, timer};
      context.resume().catch(() => {});
    } catch {
      this.onNotice('麦克风已连接，当前浏览器无法显示输入电平。');
    }
  }

  stopMeter() {
    if (this.meter) {
      clearInterval(this.meter.timer);
      this.meter.source.disconnect();
      this.meter.context.close().catch(() => {});
      this.meter = null;
    }
    this.onLevel(0);
  }

  record({title = '口播录像'} = {}) {
    return this.schedule(async generation => {
      this.checkIdle();
      if (!window.MediaRecorder) throw new Error('当前浏览器不支持录像，请使用 Edge 或 Chrome。');
      for (const kind of ['video', 'audio']) {
        if (!liveTrack(this.streams[kind])) await this.activate(kind, this.preferences[kind], generation);
        this.assertCurrent(generation);
      }
      await this.refresh(generation);
      this.assertCurrent(generation);
      const previewAbort = new AbortController();
      this.previewAborts.add(previewAbort);
      try { await waitForFrame(this.video, {signal: previewAbort.signal}); }
      finally { this.previewAborts.delete(previewAbort); }
      this.assertCurrent(generation);
      const {width, height} = outputSize(this.quality.ratio, this.quality.height);
      const fps = this.quality.fps;
      let captureFailure = null;
      const capture = cleanVideoTrack(liveTrack(this.streams.video), this.video, width, height, fps,
        message => { captureFailure = message; if (this.current(generation)) this.captureInterrupted(message); });
      this.setupCaptures.add(capture);
      const setupAbort = new AbortController();
      this.setupAborts.add(setupAbort);
      let id = null;
      let createdSession = null;
      try {
        const stream = new MediaStream([capture.track, liveTrack(this.streams.audio)]);
        const recorder = chooseRecorder(stream, width, height, fps);
        const mime = recorder.mimeType;
        const response = await request('/api/recordings', {...jsonPost({title, mime, width, height, fps}), signal: setupAbort.signal});
        const created = await response.json();
        id = created.id;
        this.assertCurrent(generation);
        if (!created.id) throw new Error('服务器未创建录像文件。');
        const session = {id, title, mime, recorder, capture, pieces: [], sent: 0, upload: Promise.resolve(),
          uploadError: null, phase: 'recording', startedAt: Date.now(), startTick: performance.now(),
          saveAbort: new AbortController(), finishPromise: null, stopTimer: null, finished: false, generation};
        createdSession = session;
        session.done = new Promise((resolve, reject) => { session.resolve = resolve; session.reject = reject; });
        // Device removal can finalize without a consumer calling stop().
        session.done.catch(() => {});
        recorder.ondataavailable = event => {
          if (!event.data.size || session.finished || !this.current(generation)) return;
          session.pieces.push(event.data);
          session.upload = session.upload.then(async () => {
            if (session.uploadError) return;
            try { await this.sendChunks(session); } catch (error) { session.uploadError = error; }
          });
        };
        recorder.onerror = event => {
          if (!this.current(generation) || session.finished) return;
          this.diagnose('recording', 'recorder_error', {errorName: event.error?.name || 'MediaRecorderError'});
          this.onNotice('编码器中断，正在保留已录制内容。' + (event.error?.message || ''));
          // Browsers may already report inactive before dispatching onerror.
          // Always arm finalization; wait briefly for final data/onstop.
          this.endSession(session);
        };
        recorder.onstop = () => { if (this.current(generation) && !session.finished) void this.finishSession(session); };
        if (captureFailure) throw new Error(captureFailure);
        if (!liveTrack(this.streams.video) || !liveTrack(this.streams.audio)) throw new Error('设备已断开，请检查连接后重试。');
        this.session = session;
        this.setupCaptures.delete(capture);
        recorder.start(1000);
        this.diagnose('recording', 'recorder_started', {phase: 'recording'});
        if (capture.foregroundOnly) this.onNotice('当前浏览器使用前台画布采集，请在录制期间保持此页面可见。');
        this.emit();
        return this.snapshot();
      } catch (error) {
        capture.close();
        const failed = createdSession;
        if (failed && !failed.finished) {
          failed.finished = true;
          failed.saveAbort.abort();
          failed.recorder.onstop = failed.recorder.onerror = failed.recorder.ondataavailable = null;
          if (failed.recorder.state !== 'inactive') { try { failed.recorder.stop(); } catch {} }
          failed.reject(error);
        }
        if (this.session === failed) this.session = null;
        if (id) request('/api/recordings/' + encodeURIComponent(id), {method: 'DELETE'}).catch(() => {});
        if (this.current(generation)) this.emit();
        throw error;
      } finally {
        this.setupCaptures.delete(capture);
        this.setupAborts.delete(setupAbort);
      }
    });
  }

  async sendChunks(session) {
    while (session.sent < session.pieces.length) {
      if (session.finished || !this.current(session.generation)) throw lifecycleError();
      const index = session.sent;
      const slot = session.phase === 'recording' && this.beforeVideoChunk
        ? await this.beforeVideoChunk(session.pieces.length - index) : null;
      if (session.finished || !this.current(session.generation)) throw lifecycleError();
      const started = slot?.now();
      await request('/api/recordings/' + encodeURIComponent(session.id) + '/chunks/' + index,
        {method: 'PUT', headers: {'Content-Type': 'application/octet-stream'}, body: session.pieces[index],
         ...(slot && session.phase === 'recording' ? {priority:'low'} : {}), signal: session.saveAbort.signal});
      if (slot) {
        slot.video.chunks++;
        slot.video.bytes += session.pieces[index].size || 0;
        slot.video.longestUploadMs = Math.max(slot.video.longestUploadMs, Math.round(slot.now()-started));
      }
      session.sent++;
    }
  }

  endSession(session) {
    if (session.finished || session.finishPromise) return;
    if (session.phase === 'recording') {
      session.phase = 'saving';
      session.duration = Math.max(1, Math.round(performance.now() - session.startTick));
      this.diagnose('recording', 'recorder_stopping', {phase: 'saving'});
    }
    if (!session.stopTimer) session.stopTimer = setTimeout(() => {
      this.diagnose('recording', 'recorder_stop_watchdog');
      void this.finishSession(session);
    }, RECORDER_STOP_TIMEOUT_MS);
    if (session.recorder.state !== 'inactive') {
      try { session.recorder.stop(); }
      catch (error) { this.diagnose('recording', 'recorder_stop_error', {errorName: error.name}); }
    }
    this.emit();
  }

  stop() {
    return this.schedule(async () => {
      const session = this.session;
      if (!session) return this.lastSaved;
      this.endSession(session);
      return session.done;
    });
  }

  finishSession(session) {
    if (session.finishPromise) return session.finishPromise;
    if (session.finished || !this.current(session.generation)) return session.done;
    clearTimeout(session.stopTimer);
    session.stopTimer = null;
    if (session.phase === 'recording') {
      session.phase = 'saving';
      session.duration = Math.max(1, Math.round(performance.now() - session.startTick));
    }
    session.finishPromise = (async () => {
      try {
        session.capture.close();
        this.emit();
        await timeLimit((async () => {
          await session.upload;
          if (!this.current(session.generation)) throw lifecycleError();
          if (!session.pieces.length) throw new Error('录像没有生成媒体数据，请检查所选设备和编码器。');
          await this.sendChunks(session);
          const response = await request('/api/recordings/' + encodeURIComponent(session.id) + '/finish',
            {...jsonPost({count: session.pieces.length, duration_ms: session.duration}), signal: session.saveAbort.signal}, 90000);
          const saved = await response.json();
          if (!this.current(session.generation)) throw lifecycleError();
          if (session.saveAbort.signal.aborted) throw new Error('录像保存已超时。');
          this.lastSaved = saved;
        })(), FINALIZE_TIMEOUT_MS, '录像保存等待超时，请下载本次录像。', () => session.saveAbort.abort());
        if (!this.current(session.generation)) throw lifecycleError();
        this.diagnose('recording', 'save_finished', {phase: 'saved'});
        session.resolve(this.lastSaved);
      } catch (error) {
        if (!this.current(session.generation)) { session.reject(lifecycleError()); return; }
        this.diagnose('recording', 'save_error', {errorName: error.name});
        if (session.pieces.length) {
          try {
            this.lastSaved = this.offerRecovery(session);
            session.resolve(this.lastSaved);
            this.onNotice('服务器保存未确认，请点击“下载本次录像”保留文件。');
          } catch (recoveryError) { session.reject(recoveryError); }
        } else {
          this.onNotice(error.message);
          session.reject(error);
        }
      } finally {
        session.finished = true;
        session.saveAbort.abort();
        session.pieces.length = 0;
        if (this.session === session) this.session = null;
        if (this.current(session.generation)) this.emit();
      }
    })();
    return session.finishPromise;
  }

  offerRecovery(session) {
    const blob = new Blob(session.pieces, {type: session.mime});
    const extension = session.mime.includes('mp4') ? 'mp4' : 'webm';
    const base = (session.title || '口播录像').replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').slice(0, 72);
    const filename = base + '-' + session.startedAt + '.' + extension;
    const downloadUrl = URL.createObjectURL(blob);
    let region = document.getElementById('capture-recovery');
    if (!region) {
      region = document.createElement('aside');
      region.id = 'capture-recovery';
      region.setAttribute('role', 'alert');
      region.style.cssText = 'position:fixed;bottom:12px;left:12px;right:12px;z-index:10000;background:#29364b;color:white;padding:12px 18px;border-radius:8px;font:14px system-ui';
      document.body.append(region);
    }
    const link = document.createElement('a');
    link.href = downloadUrl;
    link.download = filename;
    this.pendingDownloads.add(downloadUrl);
    link.addEventListener('click', () => this.pendingDownloads.delete(downloadUrl), {once: true});
    link.textContent = '下载本次录像 · ' + filename;
    link.style.cssText = 'color:white;display:block;text-decoration:underline;margin:4px';
    region.append(link);
    return {localDownload: true, filename, downloadUrl};
  }
}
