import { workspaceFetch, openSession } from './session.js';
import { PhoneRows } from './phone-rows.js';
import { mountWorkspace, compactQuery } from './mobile.js';
import { StudioMedia } from './media.js';
import { SpeechFollower } from './speech-presentation-v04310.js';
import { Prompter } from './prompter-presentation.js';
import { paintIcons, icon } from './icons.js';
import { CaptureWorkflow } from './workflow.js';

const $ = (id) => document.getElementById(id);
const all = (q) => [...document.querySelectorAll(q)];
const clamp = (v, min, max) => Math.min(Math.max(v, min), max);
const storeKey = 'joysun.studio.0.1';
function readPrefs() {
  try {
    return JSON.parse(localStorage.getItem(storeKey)) || {};
  } catch {
    return {};
  }
}
const prefs = readPrefs();
function persist(key, value) {
  prefs[key] = value;
  try {
    localStorage.setItem(storeKey, JSON.stringify(prefs));
  } catch {}
}
async function api(path, method = 'GET', data) {
  const init = { method, cache: 'no-store' };
  if (data !== undefined)
    Object.assign(init, {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
  const stage = { '/api/health':'health', '/api/speech/status':'status' }[path];
  if (stage) return follower.transport.request(stage,path,init);
  const res = await workspaceFetch(path, init);
  const json = await res.json();
  if (!res.ok) throw new Error(json.error || '服务请求失败。');
  return json;
}
const runtimeErrors=[];
function rememberRuntimeError(kind,message) {
  runtimeErrors.push({time:Date.now(),kind,message:String(message || '').slice(0,2000)});
  if(runtimeErrors.length>80)runtimeErrors.shift();
}
window.addEventListener('error',e=>rememberRuntimeError('error',e.message));
window.addEventListener('unhandledrejection',e=>rememberRuntimeError('promise',e.reason?.message || e.reason));
let toastTimer;
function notify(message, error = false, download = null) {
  if(error)rememberRuntimeError('notice',message);
  clearTimeout(toastTimer);
  workspace.placeNotice();
  $('toast').textContent = message;
  if (download) $('toast').append(download);
  $('toast').classList.toggle('error', error);
  $('toast').hidden = false;
  toastTimer = setTimeout(() => {
    $('toast').hidden = true;
    $('toast').replaceChildren();
  }, download ? 15000 : error ? 8500 : 4200);
}
function run(fn) {
  return (...args) =>
    Promise.resolve()
      .then(() => fn(...args))
      .catch((e) => notify(e.message || String(e), true));
}
function bind(id, event, fn) {
  $(id).addEventListener(event, run(fn));
}
function node(tag, cls, value) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (value !== undefined) el.textContent = value;
  return el;
}
function action(text, fn, cls = '') {
  const b = node('button', cls, text);
  b.type = 'button';
  b.addEventListener('click', run(fn));
  return b;
}
const pluralTime = (t) =>
  new Date(t).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
function timecode(ms) {
  const n = Math.floor(Math.max(0, ms) / 1000);
  return [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60]
    .map((v) => String(v).padStart(2, '0'))
    .join(':');
}
const letters = (s) => (s.match(/[\p{L}\p{N}]/gu) || []).length;
let page = 'studio',
  scripts = [],
  takes = [],
  current = null,
  editing = null;
let phase = 'idle',
  playPending = false,
  modePending = false,
  pendingMedia = false,
  lastLines = null,
  lastIndex = -1,
  lastSeekRevision = -1;
let lastMedia = null,
  media,
  prompt,
  follower,
  workflow,
  switchingMic = false,
  countdownLeft = 0;
paintIcons();
const compactScreen = window.matchMedia(compactQuery);
const workspace = mountWorkspace(compactScreen, syncControls);

function syncFullscreenControls() {
  prompt?.setFullscreenControls({
    record: phase === 'counting' ? countdownLeft + '秒取消' :
      phase === 'preparing' ? '取消准备' : $('recordLabel').textContent,
    recordDisabled: $('record').disabled,
    play: workflow?.startingPrompt ? '取消' : null,
    playDisabled: $('play').disabled,
  });
}
function syncPrompt(state) {
  const { index, lines, options: o } = state;
  const explicitSeek = lastSeekRevision >= 0 && Number.isInteger(state.seekRevision) &&
    state.seekRevision !== lastSeekRevision;
  if (lastLines !== lines) {
    $('cueList').replaceChildren(
      ...lines.map((line, i) => {
        const b = action('', () => prompt.seek(i));
        b.append(node('span', '', String(i + 1).padStart(2, '0')), document.createTextNode(line));
        return b;
      }),
    );
    lastLines = lines;
    lastIndex = -1;
  }
  if (index !== lastIndex) {
    $('cueList').children[lastIndex]?.classList.remove('active');
    const item = $('cueList').children[index];
    if (item) {
      item.classList.add('active');
      const box = $('cueList');
      const delta = item.getBoundingClientRect().top - box.getBoundingClientRect().top;
      if (compactScreen.matches) {
        // Scroll only by the clipped edge, never by a whole page of cues.
        if (box.clientHeight && delta < 0) box.scrollTop += delta;
        else if (box.clientHeight && delta + item.offsetHeight > box.clientHeight)
          box.scrollTop += delta + item.offsetHeight - box.clientHeight;
      } else if (delta < 0 || delta > box.clientHeight - item.offsetHeight) box.scrollTop += delta - 8;
    }
    follower?.seek(index,{force:explicitSeek});
    lastIndex = index;
  } else if (explicitSeek) follower?.seek(index,{force:true});
  if (Number.isInteger(state.seekRevision)) lastSeekRevision = state.seekRevision;
  $('cueProgress').style.width = (lines.length ? ((index + 1) * 100) / lines.length : 0) + '%';
  $('scriptStats').textContent = current
    ? letters(current.body) + ' 字 · 第 ' + (index + 1) + ' / ' + lines.length + ' 行'
    : '可在「我的台词」中新建或导入 TXT。';
  if (compactScreen.matches) {
    $('takeName').textContent = current?.title || '选择一份口播稿';
    $('takeStats').textContent = current ? $('scriptStats').textContent : '请先切换台词';
  }
  $('play').querySelector('span').textContent = workflow?.startingPrompt ? (compactScreen.matches ? '取消准备' : '取消跟读准备') : state.playing ? '暂停提词' : '开始提词';
  icon($('play').querySelector('i'), state.playing ? 'pause' : 'play');
  for (const id of ['prev', 'next', 'play', 'fullBtn', 'reset', 'editCurrent'])
    $(id).disabled = !current;
  $('play').disabled = !current || (playPending && !workflow?.startingPrompt) || ['preparing','counting','starting','stopping','cancelling'].includes(phase);
  all('[data-mode]').forEach((b) => {
    b.classList.toggle('selected', b.dataset.mode === o.mode);
    b.disabled = modePending || playPending || phase !== 'idle';
  });
  const suffix = { fontSize: ' px', opacity: '%', speed: ' 字/分', lineHeight: ' 倍' };
  for (const id of Object.keys(suffix)) {
    const el = $(id);
    el.value = o[id];
    el.style.setProperty('--fill', ((el.value - el.min) * 100) / (el.max - el.min) + '%');
    $(id + 'Out').textContent = o[id] + suffix[id];
  }
  const fittedSize = state.layout?.effectiveFontSize;
  $('fontSizeOut').title = Number.isFinite(fittedSize) && Math.abs(fittedSize-o.fontSize) > .1
    ? '当前显示约 ' + fittedSize.toFixed(1) + ' px，已适配窗口宽度。' : '';
  $('speed').disabled = o.mode !== 'auto';
  for (const id of ['guide', 'loop', 'mirror']) $(id).checked = o[id];
  all('[data-color]').forEach((b) => b.classList.toggle('selected', b.dataset.color === o.color));
  $('modeHint').textContent = {
    manual: '用 ↑ ↓ 或上一行、下一行控制阅读位置。',
    auto: '按设定字速连续播放，空格暂停。',
    speech: '跟读时，麦克风音频将发往服务器进行实时识别。',
  }[o.mode];
  $('speechInfo').hidden = o.mode !== 'speech';
  $('speechLine').hidden = !compactScreen.matches || o.mode !== 'speech' || !state.playing;
  $('loop').disabled = o.mode === 'speech';
  $('loop').title = o.mode === 'speech' ? '语音跟读读到末行后停留，可手动回到第一行。' : '';
  syncFullscreenControls();
  // Reset/fullscreen controls can pause the same session.
  if (!state.playing && follower?.running && !playPending && !workflow?.startingPrompt && !workflow?.stoppingPrompt) void stopPrompt();
}
function options(kind, list, chosen) {
  const label = kind === 'video' ? '摄像头' : '麦克风',
    el = $(kind === 'video' ? 'cameraSelect' : 'micSelect');
  const data = [
    ['', kind === 'video' && compactScreen.matches ? '默认（优先前置）' : '系统默认' + label],
    ...list.filter((d) => d.deviceId).map((d, i) => [d.deviceId, d.label || label + ' ' + (i + 1)]),
  ];
  if (chosen && !data.some((d) => d[0] === chosen)) data.push([chosen, '上次选择（待授权或连接）']);
  el.replaceChildren(...data.map(([value, title]) => new Option(title, value)));
  el.value = chosen || '';
}
function fitFrame() {
  if (!lastMedia) return;
  const [w, h] = lastMedia.ratio.split(':').map(Number),
    stage = $('stage');
  const width = Math.min(stage.clientWidth, (stage.clientHeight * w) / h);
  if (compactScreen.matches) {
    $('frame').style.setProperty('--shot-width', width + 'px');
    $('frame').style.setProperty('--shot-height', (width * h) / w + 'px');
  }
  Object.assign($('frame').style, {
    width: width + 'px',
    height: (width * h) / w + 'px',
    aspectRatio: w + '/' + h,
  });
}
function updateMedia(s) {
  const old = lastMedia;
  lastMedia = s;
  prompt?.setRecordingState?.(s);
  const locked = s.recording || s.saving || phase !== 'idle';
  for (const id of [
    'cameraSelect',
    'micSelect',
    'camToggle',
    'micToggle',
    'camQuick',
    'micQuick',
    'height',
    'ratio',
    'fps',
    'countdown',
  ])
    $(id).disabled = locked || pendingMedia;
  $('editCurrent').disabled = !current || locked || playPending;
  $('record').disabled =
    (modePending && !s.recording) ||
    s.saving ||
    phase === 'starting' ||
    phase === 'stopping' ||
    phase === 'cancelling' ||
    (!s.recording && (pendingMedia || playPending || !current));
  $('record').classList.toggle('rec', s.recording);
  if (phase !== 'counting')
    $('recordLabel').textContent =
      s.saving || phase === 'stopping'
        ? '正在保存…'
        : s.recording
          ? '停止录制'
          : phase === 'preparing'
            ? (compactScreen.matches ? '取消准备' : '准备设备与语音…点击取消')
            : phase === 'cancelling'
              ? '正在取消…'
              : phase === 'starting'
                ? '准备录制…'
                : '开始录制';
  $('monitorState').textContent = s.recording ? '录制中' : s.videoOn ? '实时取景' : '摄像头待机';
  $('liveDot').style.background = s.recording
    ? 'var(--red)'
    : s.videoOn
      ? 'var(--lime)'
      : '#89928e';
  $('preview').classList.toggle('active', s.videoOn);
  $('camQuick').hidden = s.videoOn && !compactScreen.matches;
  $('camToggle').textContent = s.videoOn ? '关闭摄像头' : '开启摄像头';
  $('camQuick').querySelector('span').textContent = $('camToggle').textContent;
  $('micToggle').textContent = s.audioOn ? '关闭麦克风' : '开启麦克风';
  $('cameraState').querySelector('span').textContent = s.actualVideo?.label || '摄像头未开启';
  $('micState').textContent = s.actualAudio?.label || '麦克风未开启';
  $('micState').title = s.actualAudio?.label || '点击开启麦克风';
  if (compactScreen.matches) {
    $('micState').textContent = $('micToggle').textContent;
    $('camQuick').classList.toggle('enabled', s.videoOn);
    $('micQuick').classList.toggle('enabled', s.audioOn);
  }
  syncFullscreenControls();
  $('actualVideo').textContent = s.actualVideo
    ? '实际输入 ' +
      s.actualVideo.width +
      ' × ' +
      s.actualVideo.height +
      ' · ' +
      Math.round(s.actualVideo.frameRate || 0) +
      (s.captureProfile === 'native' ? ' FPS。兼容采集已启用；录像按所选尺寸输出，必要时会放大输入画面。' : ' FPS。录像按目标画幅居中裁切。')
    : '实际输入参数在摄像头开启后显示。';
  options('video', s.cameras, s.cameraId);
  options('audio', s.microphones, s.microphoneId);
  for (const k of ['ratio', 'height', 'fps']) $(k).value = s[k];
  $('formatSummary').textContent = s.ratio + ' · ' + s.height + 'p' + (compactScreen.matches ? '' : ' · ' + s.fps + ' FPS');
  fitFrame();
  if (old?.audioOn && !s.audioOn && follower?.running && !switchingMic) void stopPrompt();
  if (old?.recording && !s.recording && !s.saving && phase === 'idle') void stopPrompt();
  if (old?.saving && !s.saving && phase === 'idle') void stopPrompt();
}
function syncControls() {
  syncPrompt(prompt.snapshot());
  updateMedia(media.snapshot());
}
media = new StudioMedia($('preview'), {
  onPageHide: () => {
    workflow?.cancelStart();
    workflow?.promptAbort?.abort();
    // Leaving is confirmed here. Cancel the old audio channel synchronously
    // through its existing discard path; normal Stop still preserves tails.
    if (follower?.session) void follower.fail(follower.session, '语音跟读已停止。').catch(() => {});
    prompt?.setPlaying(false);
  },
  onChange: updateMedia,
  onLevel: (v) => {
    $('micMeter').style.width = Math.round(v * 100) + '%';
  },
  onNotice: (msg) => notify(msg, true),
});
follower = new SpeechFollower({
  onMatch: (i, presentation) => presentation ? prompt.followPresentation(i, presentation) : prompt.follow(i),
  onProgress: (progress) => prompt.followProgress(progress),
  onTranscript: (text) => {
    $('transcript').textContent = text;
    $('speechLine').textContent = Array.from(text).slice(-18).join('');
  },
  onStatus: (text, {interrupted=false}={}) => {
    $('speechStatus').textContent = text;
    if (interrupted && media.snapshot().recording && !media.getLifecycleDiagnostics?.().disposed)
      notify('跟读已暂停，录像仍在继续。'+text, true);
    workflow?.releaseInactiveLayout?.();
    if (
      prompt?.snapshot().mode === 'speech' &&
      prompt.snapshot().playing &&
      !follower.running &&
      !playPending &&
      !switchingMic &&
      !workflow?.startingPrompt &&
      !workflow?.stoppingPrompt
    )
      prompt.setPlaying(false);
  },
});
media.beforeVideoChunk = backlog => follower.videoSlot?.(backlog);
prompt = new Prompter($('prompt'), {
  onChange: syncPrompt,
  onMessage: (msg) => notify(msg, true),
  onToggle: run(togglePlay),
  onRecord: run(recordToggle),
  fullscreenTarget: $('stage'),
  rowView: new PhoneRows(compactScreen),
});
follower.onRepair = (active,repeat) => prompt.setRepair(active,repeat);
prompt.followSeq = () => follower?.session?.deliveringSeq;
prompt.onVisual = (kind,seq,position,detail,newLetters) => {
  const clock = follower?.session?.timeline;
  if (!clock || !Number.isSafeInteger(seq)) return;
  clock.add('visual', {kind,seq,atMs:clock.now(),...(kind === 'paint'
    ? {rawEnd:position,cursor:detail,newLetters} : {guide:position,transitionMs:detail})});
};
new ResizeObserver(fitFrame).observe($('stage'));
let speechPreparation=null;
async function prepareSpeech(signal) {
  if (!speechPreparation) {
    $('speechStatus').textContent = '正在准备 FunASR 语音跟读…';
    syncControls();
    const abort=new AbortController();
    const timer=setTimeout(()=>abort.abort(),90000);
    speechPreparation=(async()=>{
      try {
        const result=await follower.transport.request('prepare','/api/speech/prepare',{signal:abort.signal});
        $('speechStatus').textContent=result.message || '语音模型已加载。';
        return result;
      } catch(error) {
        const failure=error.name==='AbortError'?new Error('语音准备超时，可稍后重试。录像设备仍可使用。'):error;
        $('speechStatus').textContent=failure.message;
        throw failure;
      } finally {clearTimeout(timer);speechPreparation=null;}
    })();
  }
  const pending=speechPreparation;
  if(!signal)return pending;
  if(signal.aborted)throw new DOMException('已取消','AbortError');
  return new Promise((resolve,reject)=>{
    const cancel=()=>reject(new DOMException('已取消','AbortError'));
    signal.addEventListener('abort',cancel,{once:true});
    pending.then(resolve,reject).finally(()=>signal.removeEventListener('abort',cancel));
  });
}
workflow = new CaptureWorkflow({media,follower,prompt,prepareSpeech,
  onPhase:value=>{phase=value;syncControls();},
  onCountdown:n=>{
    countdownLeft=n;
    $('recordLabel').textContent=n+(compactScreen.matches ? ' 秒取消' : ' 秒 · 点击取消');
    syncFullscreenControls();
  },
  onNotice:(message,error)=>notify(message,error),
  onPromptState:()=>syncControls()
});
async function stopPrompt() { return workflow.stopPrompt(); }
async function startPrompt() {
  if (!current) throw new Error('请先选择台词。');
  $('transcript').textContent = $('speechLine').textContent = '';
  const pending=workflow.startPrompt();syncControls();
  try {return await pending;} finally {syncControls();}
}
async function togglePlay() {
  if (workflow.startingPrompt) {await stopPrompt();syncControls();return;}
  if (playPending || modePending || phase !== 'idle') return;
  playPending = true;syncControls();
  try {
    if (prompt.snapshot().playing) await stopPrompt();
    else await startPrompt();
  } finally {playPending=false;syncControls();}
}
async function recordToggle() {
  if (['preparing','counting'].includes(phase)) {workflow.cancelStart();return;}
  // A manual retry of speech can still be waiting for model startup. Stopping
  // a running take must cancel that wait rather than disabling the Save path.
  if (phase === 'idle' && media.snapshot().recording) return workflow.stopRecording();
  if (phase !== 'idle' || playPending || pendingMedia || (modePending && !media.snapshot().recording)) return;
  if (!current) throw new Error('请先选择台词。');
  return workflow.toggleRecord({title:current.title,countdown:Number($('countdown').value)});
}
function canChangeScript() {
  if (phase !== 'idle' || media.snapshot().recording || media.snapshot().saving || playPending || modePending)
    throw new Error('请先停止正在进行的录制或提词启动操作。');
}
async function setScript(s) {
  await stopPrompt();
  current = s || null;
  const ep = current?.title.match(/^EP\d+/i);
  $('epLabel').textContent = ep ? ep[0] : '文稿';
  $('scriptTitle').textContent =
    (ep ? current.title.slice(ep[0].length).trim() : current?.title) || '选择一份口播稿';
  prompt.setScript(current?.body || '', current?.title || '');
  persist('script', current?.id || '');
  syncControls();
}
async function go(p) {
  if (p !== 'studio') canChangeScript();
  if (p !== 'studio' && page === 'studio') await stopPrompt();
  if (p === 'scripts') scripts = await api('/api/scripts');
  if (p === 'videos') takes = await api('/api/videos');
  page = p;
  const name = { studio: '拍摄工作台', scripts: '我的台词', videos: '我的录像' }[p];
  document.querySelector('main').setAttribute('aria-label', name);
  $('studioView').hidden = p !== 'studio';
  $('libraryView').hidden = p === 'studio';
  all('[data-page]').forEach((b) => b.classList.toggle('active', b.dataset.page === p));
  $('filter').value = '';
  $('filter').placeholder = p === 'videos' ? '搜索录像' : '搜索台词';
  $('importScript').hidden = $('addScript').hidden = p !== 'scripts';
  if (p !== 'studio') renderLibrary();
  else {
    fitFrame();
    syncControls();
  }
}
function openEditor(s = null) {
  canChangeScript();
  editing = s;
  $('editor').querySelector('h2').textContent = s ? '编辑台词' : '新建台词';
  $('editTitle').value = s?.title || '';
  $('editBody').value = s?.body || '';
  countWords();
  $('cueSheet').close();
  $('editor').showModal();
  $('editTitle').focus();
}
function countWords() {
  $('wordCount').textContent = letters($('editBody').value) + ' 字';
}
function renderLibrary() {
  const list = $('libraryList');
  list.replaceChildren();
  const query = $('filter').value.trim().toLowerCase();
  const rows = (page === 'scripts' ? scripts : takes).filter((r) =>
    (r.title + ' ' + (r.body || '')).toLowerCase().includes(query),
  );
  if (!rows.length) {
    list.append(
      node(
        'p',
        'empty',
        query
          ? '没有匹配的素材。'
          : page === 'videos'
            ? '录制完成后，可在这里预览和导出视频。'
            : '新建一份台词，或导入已有的 TXT 文稿。',
      ),
    );
    return;
  }
  for (const r of rows) {
    const isScript = page === 'scripts',
      row = node('article', 'librow'),
      details = node('div', 'details'),
      actions = node('div', 'rowactions');
    const badge = node(
      'div',
      'episode',
      isScript ? r.title.match(/^EP\d+/i)?.[0] || '文稿' : r.ext.toUpperCase(),
    );
    details.append(node('h3', '', r.title));
    const meta = isScript
      ? letters(r.body) + ' 字 · ' + pluralTime(r.updated)
      : r.width +
        ' × ' +
        r.height +
        ' · ' +
        (r.ready ? timecode(r.duration_ms) : '未完成的片段') +
        ' · ' +
        (r.bytes / 1048576).toFixed(1) +
        ' MB · ' +
        pluralTime(r.created);
    details.append(node('p', '', meta));
    if (isScript) {
      actions.append(
        action(
          '使用',
          async () => {
            canChangeScript();
            await setScript(r);
            await go('studio');
          },
          'mainact',
        ),
        action('编辑', () => openEditor(r)),
        action('复制', async () => {
          await api('/api/scripts', 'POST', {
            title: r.title.slice(0, 145) + ' 副本',
            body: r.body,
          });
          await go('scripts');
        }),
      );
      actions.append(
        action('删除', async () => {
          if (!confirm('从服务器删除台词《' + r.title + '》？')) return;
          await api('/api/scripts/' + r.id, 'DELETE', { revision: r.revision });
          scripts = await api('/api/scripts');
          if (current?.id === r.id) await setScript(scripts[0]);
          renderLibrary();
        }),
      );
    } else {
      if (r.ready)
        actions.append(
          action(
            '预览',
            () => {
              $('playTitle').textContent = r.title;
              $('takePlayer').src = '/api/videos/' + r.id + '/file';
              $('player').showModal();
            },
            'mainact',
          ),
        );
      const link = node('a', '', r.ready ? '导出视频' : '导出已有片段');
      link.href = '/api/videos/' + r.id + '/file?download=1';
      link.download = r.title + '.' + r.ext;
      actions.append(link);
      if (r.ready)
        actions.append(
          action('删除', async () => {
            if (!confirm('从服务器删除录像《' + r.title + '》？')) return;
            await api('/api/videos/' + r.id, 'DELETE');
            await go('videos');
          }),
        );
    }
    row.append(badge, details, actions);
    list.append(row);
  }
}
async function saveEditor(e) {
  e.preventDefault();
  const data = { title: $('editTitle').value.trim(), body: $('editBody').value.trim() };
  if (!data.title || !data.body) throw new Error('请填写标题和口播正文。');
  const submit = $('editForm').querySelector('button:not([type])');
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    if (editing) data.revision = editing.revision;
    const r = await api(
      '/api/scripts' + (editing ? '/' + editing.id : ''),
      editing ? 'PUT' : 'POST',
      data,
    );
    scripts = await api('/api/scripts');
    if (!current || current.id === r.id || page === 'studio') await setScript(r);
    $('editor').close();
    if (page === 'scripts') renderLibrary();
    notify('台词已保存到服务器。');
  } finally {
    submit.disabled = false;
  }
}
async function changeInput(kind, fn) {
  if (pendingMedia || phase !== 'idle') return;
  pendingMedia = true;
  updateMedia(media.snapshot());
  const resume = kind === 'audio' && follower.running;
  switchingMic = resume;
  try {
    if (resume) await stopPrompt();
    await fn();
  } finally {
    try {
      if (resume && media.snapshot().audioOn) await startPrompt();
    } finally {
      pendingMedia = false;
      switchingMic = false;
      syncControls();
    }
  }
}
function toggleDevice(kind) {
  return changeInput(kind, () =>
    media.snapshot()[kind === 'video' ? 'videoOn' : 'audioOn']
      ? media.disable(kind)
      : media.enable(kind),
  );
}
async function selectMode(mode) {
  if (modePending) return;
  if (playPending || phase !== 'idle') throw new Error('请等待当前操作完成。');
  if (mode === prompt.snapshot().mode) return;
  modePending=true;syncControls();
  try {
    await stopPrompt();
    prompt.setOptions({ mode });
    persist('prompt', prompt.snapshot().options);
    if (mode === 'speech') {
      const state=await api('/api/speech/status');
      $('speechStatus').textContent=state.message;
      if(!state.loaded)void prepareSpeech().catch(()=>{});
    }
  } finally {modePending=false;syncControls();}
}
function switchTab(tab) {
  $('promptSettings').hidden = tab !== 'prompt';
  $('deviceSettings').hidden = tab !== 'device';
  all('[data-tab]').forEach((b) => b.classList.toggle('selected', b.dataset.tab === tab));
}
for (const b of all('[data-mode]'))
  b.addEventListener(
    'click',
    run(() => selectMode(b.dataset.mode)),
  );
for (const b of all('[data-tab]')) b.addEventListener('click', () => switchTab(b.dataset.tab));
for (const b of all('[data-page]'))
  b.addEventListener(
    'click',
    run(() => go(b.dataset.page)),
  );
for (const b of all('[data-color]'))
  b.addEventListener('click', () => {
    prompt.setOptions({ color: b.dataset.color });
    persist('prompt', prompt.snapshot().options);
  });
for (const id of ['fontSize', 'opacity', 'speed', 'lineHeight', 'guide', 'mirror', 'loop']) {
  bind(id, 'input', () => {
    const el = $(id);
    prompt.setOptions({ [id]: el.type === 'checkbox' ? el.checked : Number(el.value) });
    persist('prompt', prompt.snapshot().options);
  });
}
for (const b of all('[data-close]')) b.addEventListener('click', () => $(b.dataset.close).close());
$('player').addEventListener('close', () => {
  $('takePlayer').pause();
  $('takePlayer').removeAttribute('src');
  $('takePlayer').load();
});
$('editForm').addEventListener('submit', (e) => {
  e.preventDefault();
  run(saveEditor)(e);
});
$('filter').addEventListener('input', renderLibrary);
$('editBody').addEventListener('input', countWords);
bind('navFull', 'click', async () => {
  if (page !== 'studio') await go('studio');
  if (!current) throw new Error('请先选择一份台词。');
  await prompt.toggleFullscreen();
});
bind('fullBtn', 'click', () => prompt.toggleFullscreen());
bind('play', 'click', togglePlay);
bind('prev', 'click', () => prompt.step(-1));
bind('next', 'click', () => prompt.step(1));
bind('reset', 'click', async () => {
  await stopPrompt();
  prompt.reset();
});
bind('record', 'click', recordToggle);
bind('appSwitcher', 'click', () => $('apps').showModal());
function sessionChanged() {
  if (media.snapshot().recording || media.snapshot().saving) {
    notify('登录状态已改变。请先停止录制，并在本机保存录像。', true);
    return;
  }
  location.replace('/?login=expired');
}
window.addEventListener('jstp:expired', sessionChanged);
window.addEventListener('storage', e => { if (e.key === 'jstp.logout') sessionChanged(); });
window.addEventListener('pageshow', e => {
  if (e.persisted) void openSession().catch(sessionChanged);
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) void openSession().catch(() => {});
});
$('studioHome').addEventListener('click', event => {
  try { canChangeScript(); }
  catch (error) {
    event.preventDefault();
    $('apps').close();
    notify(error.message, true);
  }
});
bind('signOut', 'click', async () => {
  $('apps').close();
  canChangeScript();
  await stopPrompt();
  await api('/auth/logout', 'POST', {});
  try { localStorage.setItem('jstp.logout', String(Date.now())); } catch {}
  location.replace('/?login=signedout');
});
bind('changeScript', 'click', () => go('scripts'));
bind('addScript', 'click', () => openEditor());
bind('editCurrent', 'click', async () => {
  canChangeScript();
  await stopPrompt();
  openEditor(current);
});
bind('importScript', 'click', () => $('importFile').click());
bind('importFile', 'change', async () => {
  const file = $('importFile').files[0];
  if (!file) return;
  $('importFile').value = '';
  if (file.size > 500000) throw new Error('单个 TXT 请控制在 500 KB 以内。');
  const text = await file.text();
  openEditor();
  $('editTitle').value = file.name.replace(/\.txt$/i, '').slice(0, 150);
  $('editBody').value = text;
  countWords();
});
bind('refreshDevices', 'click', () => media.refresh());
for (const id of ['camQuick', 'camToggle']) bind(id, 'click', () => toggleDevice('video'));
for (const id of ['micQuick', 'micToggle']) bind(id, 'click', () => toggleDevice('audio'));
bind('cameraSelect', 'change', () => {
  const id = $('cameraSelect').value;
  return changeInput('video', () => media.select('video', id));
});
bind('micSelect', 'change', () => {
  const id = $('micSelect').value;
  return changeInput('audio', () => media.select('audio', id));
});
for (const k of ['height', 'fps', 'ratio'])
  bind(k, 'change', () => {
    const val = $(k).value;
    return changeInput('video', async () => {
      await media.configure({ [k]: val });
      persist('quality', { ratio: lastMedia.ratio, height: lastMedia.height, fps: lastMedia.fps });
    });
  });
bind('videoMirror', 'change', () => {
  const val = $('videoMirror').checked;
  $('preview').style.transform = val ? 'scaleX(-1)' : '';
  persist('videoMirror', val);
});
bind('countdown', 'change', () => persist('countdown', $('countdown').value));
document.addEventListener('keydown', (e) => {
  if (
    page !== 'studio' ||
    prompt.isFullscreen() ||
    document.querySelector('dialog[open]') ||
    e.altKey ||
    e.ctrlKey ||
    e.metaKey ||
    e.target.isContentEditable ||
    e.target.closest('input,textarea,select,[role=slider]')
  )
    return;
  if (e.key === ' ' && e.target.closest('button')) return;
  if ([' ', 'ArrowUp', 'ArrowDown', 'Home'].includes(e.key)) {
    e.preventDefault();
    if (e.key === ' ') return run(togglePlay)();
    if (e.key === 'Home') {
      prompt.reset();
      return;
    }
    prompt.step(e.key === 'ArrowUp' ? -1 : 1);
  }
});
function setBox(box) {
  const maxW = 98,
    maxH = 88;
  const w = clamp(+box.w || 76, 40, maxW),
    h = clamp(+box.h || 46, 22, maxH),
    x = clamp(+box.x || 0, 0, 100 - w),
    y = clamp(+box.y || 0, 0, 100 - h);
  Object.assign($('promptBox').style, {
    width: w + '%',
    height: h + '%',
    left: x + '%',
    top: y + '%',
  });
  $('resize').setAttribute('aria-valuenow', Math.round(w));
  return { x, y, w, h };
}
function boxPreference() {
  return compactScreen.matches ? 'phoneBox' : 'box';
}
function loadBox() {
  return setBox(prefs[boxPreference()] || (compactScreen.matches
    ? { x: 3, y: 16, w: 94, h: 59 } : { x: 12, y: 19, w: 76, h: 46 }));
}
let rect = loadBox();
compactScreen.addEventListener('change', () => {
  rect = loadBox();
  prompt.refreshLayout();
});
function drag(handle, resize) {
  let initial = null;
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    initial = { ...rect, px: e.clientX, py: e.clientY };
    handle.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  handle.addEventListener('pointermove', (e) => {
    if (!initial) return;
    const dx = ((e.clientX - initial.px) * 100) / $('stage').clientWidth,
      dy = ((e.clientY - initial.py) * 100) / $('stage').clientHeight;
    rect = setBox(
      resize
        ? {
            ...initial,
            w: Math.min(100 - initial.x, initial.w + dx),
            h: Math.min(100 - initial.y, initial.h + dy),
          }
        : { ...initial, x: initial.x + dx, y: initial.y + dy },
    );
  });
  handle.addEventListener('lostpointercapture', () => {
    if (initial) {
      initial = null;
      persist(boxPreference(), rect);
    }
  });
}
drag($('drag'), false);
drag($('resize'), true);
$('resize').addEventListener('keydown', (e) => {
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault();
    rect = setBox({ ...rect, w: rect.w + (e.key === 'ArrowLeft' ? -2 : 2) });
    persist(boxPreference(), rect);
  }
});
setInterval(() => {
  $('stageTC').textContent = lastMedia?.startedAt
    ? timecode(Date.now() - lastMedia.startedAt)
    : '00:00:00';
}, 250);
const exportButton = $('exportDiagnostics');
function localDiagnostics() {
  const capture=media.snapshot();
  const state=prompt.snapshot();
  return {createdAt:new Date().toISOString(),
    display:workspace.diagnostics(),
    browser:navigator.userAgent,media:media.getDiagnostics?.() || capture.captureDiagnostics || [],
    capture:{cameraOn:capture.videoOn,audioOn:capture.audioOn,cameraAcquiring:!!capture.cameraAcquiring,
      cameraCount:capture.cameras.length,microphoneCount:capture.microphones.length,
      cameraSelection:capture.cameraId?'selected':'default',captureProfile:capture.captureProfile || null,
      lifecycle:media.getLifecycleDiagnostics?.() || null,
      requestedOutput:{ratio:capture.ratio,height:capture.height,fps:capture.fps},
      actualVideo:capture.actualVideo?{label:capture.actualVideo.label,width:capture.actualVideo.width,
        height:capture.actualVideo.height,frameRate:capture.actualVideo.frameRate}:null},
    workflow:workflow.getDiagnostics(),prompt:{index:state.index,mode:state.mode,playing:state.playing,
      readingProgress:state.readingProgress,seekRevision:state.seekRevision,
      alignmentLines:state.alignmentLines,displayLines:state.lines,
      displayMaxChars:state.displayMaxChars,displayMaxCharsPolicy:'whole_word_target',
      layout:state.layout}};
}
function downloadDiagnostics(result) {
  const link=document.createElement('a');
  const url=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));
  try {
    link.href=url;link.download='JoySun_V04310_Workbench_'+Date.now()+'.json';
    document.body.append(link);
    link.click();
    // Some mobile browsers need another direct tap after an asynchronous fetch.
    if (compactScreen.matches) {
      link.textContent = '未自动下载？点此保存记录';
      link.target = '_blank';
      link.rel = 'noopener';
      return link;
    }
  } finally {
    link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),compactScreen.matches ? 60000 : 1000);
  }
}
exportButton.addEventListener('click',async(event)=>{
  // Ignore the second click of a double-click even if a small file is ready.
  if(exportButton.disabled || event?.detail>1)return;
  const label=exportButton.textContent;
  exportButton.disabled=true;
  exportButton.setAttribute('aria-busy','true');
  // This deadline belongs only to the export. Never cancel a save or speech stop.
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),60000);
  try {
    const pending=[workflow.phase==='stopping' && workflow.recordTask,
      follower.session?.stopPromise].filter(Boolean);
    if(pending.length) {
      exportButton.textContent='等待保存…';
      await Promise.race([Promise.allSettled(pending),
        new Promise(resolve=>controller.signal.addEventListener('abort',resolve,{once:true}))]);
    }
    exportButton.textContent='正在导出…';
    const local=localDiagnostics();
    let server;
    try {
      if(controller.signal.aborted)throw new Error('等待运行记录超时。');
      server=await follower.transport.request('diagnostics','/api/diagnostics/latest',
        {method:'GET',cache:'no-store',signal:controller.signal});
    } catch(error) {
      if(error.status===409) {
        notify('已有运行记录正在导出，请稍后重试。');
        return;
      }
      server={error:controller.signal.aborted?'等待运行记录超时。':error.message};
    }
    const download=downloadDiagnostics({version:server.version || '0.4.3.10',...local,
      speechTransport:follower.transport.diagnostics(),errors:runtimeErrors.slice(),server});
    if(server.error || server.latest_speech?.error)
      notify('服务端记录未完整获取，已导出本地诊断，请稍后重试。',true,download);
    else notify(download ? '运行记录已生成，含台词及识别内容，请妥善保管。' :
      '已导出运行记录，含台词及识别内容，请妥善保管。',false,download);
  } catch(error) {
    notify('运行记录导出失败，请重试。',true);
  } finally {
    clearTimeout(timer);
    exportButton.textContent=label;
    exportButton.removeAttribute('aria-busy');
    exportButton.disabled=false;
  }
});
async function init() {
  const session = await openSession();
  if (!session) return;
  if (session.canImport) {
    const dialog = $('trial');
    const choice = new Promise(resolve => dialog.addEventListener('close', resolve, {once:true}));
    dialog.showModal();
    await choice;
    if (dialog.returnValue === 'import') {
      await api('/api/import-trial', 'POST', {confirm:true, sessionTag:session.sessionTag});
      notify('试用素材已关联到当前微信账号。');
    }
  }
  const health = await api('/api/health');
  if (health.app !== 'joysun.teleprompter.server') throw new Error('服务身份不符。');
  $('connection').classList.add('connected');
  $('connection').lastChild.textContent = ' 服务器已连接';
  scripts = await api('/api/scripts');
  prompt.setOptions({ fontSize: 30, opacity: 62, speed: 236, lineHeight: 1.5, ...prefs.prompt });
  $('countdown').value = ['0', '3', '5', '10'].includes(String(prefs.countdown))
    ? String(prefs.countdown)
    : '3';
  $('videoMirror').checked = prefs.videoMirror !== false;
  $('preview').style.transform = $('videoMirror').checked ? 'scaleX(-1)' : '';
  await setScript(scripts.find((s) => s.id === prefs.script) || scripts[0]);
  try {
    await media.configure(prefs.quality || {});
  } catch {
    await media.configure({});
  }
  try {
    await media.refresh();
  } catch (e) {
    notify(e.message, true);
  }
  try {
    const s = await api('/api/speech/status');
    $('speechStatus').textContent = s.message;
    if (prompt.snapshot().mode === 'speech' && !s.loaded) void prepareSpeech().catch(()=>{});
  } catch (e) {
    $('speechStatus').textContent = e.message;
  }
}
run(init)();
