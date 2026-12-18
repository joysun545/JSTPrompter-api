'use strict';

const byId = id => document.getElementById(id);
const notice = byId('notice');
const login = byId('login');
const panel = byId('loginPanel');
const display = panel.closest('.screen');
const slot = byId('qrSlot');
const qrStatus = byId('qrStatus');
const refresh = byId('refreshLogin');
const messages = {
  expired: '登录已过期，请重新扫码。',
  cancelled: '已取消登录。',
  failed: '微信登录未完成，请重新扫码。',
  unavailable: '微信登录暂未开放，请稍后再试。',
  signedout: '已退出登录。',
};
const result = new URLSearchParams(location.search).get('login');
if (Object.prototype.hasOwnProperty.call(messages, result)) notice.textContent = messages[result];

let sessionTag;
let sessionVersion = 0;
async function refreshSession() {
  const version = ++sessionVersion;
  try {
    const response = await fetch('/api/session', { cache: 'no-store' });
    if (!response.ok) return;
    const session = await response.json();
    if (version !== sessionVersion) return;
    const signedIn = session.authenticated === true;
    sessionTag = session.sessionTag;
    if (signedIn && !panel.hidden) return location.replace('/studio/');
    login.hidden = signedIn;
    byId('studio').hidden = !signedIn;
    byId('logout').hidden = !signedIn;
    if (signedIn) notice.textContent = '';
  } catch {
    // The login request checks the session independently.
  }
}
refreshSession();
window.addEventListener('focus', refreshSession);
window.addEventListener('storage', event => {
  if (event.key === 'jstp.logout') refreshSession();
});
window.addEventListener('pageshow', event => {
  if (event.persisted) refreshSession();
});
byId('logout').addEventListener('click', async () => {
  byId('logout').disabled = true;
  try {
    const response = await fetch('/auth/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-JSTP-Session': sessionTag }, body: '{}',
    });
    if (!response.ok) throw new Error();
    try { localStorage.setItem('jstp.logout', String(Date.now())); } catch {}
    location.replace('/?login=signedout');
  } catch {
    void refreshSession();
    notice.textContent = '退出未完成，请检查网络后重试。';
    byId('logout').disabled = false;
  }
});

// In-page playback of sample lines only. No studio, media or speech requests.
const lines = byId('lines');
const seek = byId('seek');
const secondsPerLine = 2.4;
const total = lines.children.length * secondsPerLine;
let position = 0;
let active = 0;
let start = 0;
let timer;
function render(seconds) {
  position = Math.min(seconds, total);
  const current = Math.min(lines.children.length - 1, Math.floor(position / secondsPerLine));
  if (current !== active) {
    lines.children[active].classList.remove('active');
    lines.children[current].classList.add('active');
    lines.style.transform = 'translateY(calc(' + (-current) + ' * var(--row)))';
    active = current;
  }
  byId('clock').textContent = '00:00:' + String(Math.floor(position)).padStart(2, '0');
  seek.value = Math.round(position * 100 / total);
  seek.style.setProperty('--progress', seek.value + '%');
  if (position >= total) pause();
}
function pause() {
  clearInterval(timer);
  timer = null;
  byId('play-label').textContent = position >= total ? '重新播放' : '播放示例';
  byId('play-icon').removeAttribute('hidden');
  byId('pause-icon').setAttribute('hidden', '');
}
function jumpTo(seconds) {
  start = performance.now() - 1000 * seconds;
  render(seconds);
  if (!timer) pause();
}
byId('play').addEventListener('click', () => {
  if (timer) return pause();
  jumpTo(position >= total ? 0 : position);
  byId('play-label').textContent = '暂停示例';
  byId('play-icon').setAttribute('hidden', '');
  byId('pause-icon').removeAttribute('hidden');
  timer = setInterval(() => render((performance.now() - start) / 1000), 100);
});
byId('restart').addEventListener('click', () => jumpTo(0));
seek.addEventListener('input', () => jumpTo(total * seek.value / 100));
document.addEventListener('visibilitychange', () => {
  if (document.hidden) pause();
});
document.querySelector('.controls').hidden = false;

// Mount the official QR widget only on request. Nothing outside the monitor is covered.
let resumePreview = false;
let attempt;
function sizeWidget() {
  const scale = Math.min(1, slot.clientWidth / 300, slot.clientHeight / 400);
  slot.style.setProperty('--qr-scale', scale);
}
new ResizeObserver(sizeWidget).observe(slot);

function resetWidget(message) {
  if (attempt) {
    attempt.controller.abort();
    clearTimeout(attempt.expiry);
    clearTimeout(attempt.loading);
    attempt = null;
  }
  slot.replaceChildren();
  qrStatus.textContent = message;
  refresh.disabled = false;
}

async function postLogin(path, body, request) {
  const response = await fetch('/auth/wechat/' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body), signal: request.controller.signal,
    cache: 'no-store', redirect: 'error',
  });
  if (response.status === 401) void refreshSession();
  return response.json();
}

async function frameLoaded(frame, state, request) {
  if (request !== attempt || !frame.isConnected) return;
  let url;
  try {
    // A cross-origin WeChat document is intentionally unreadable. Only the
    // return to our own inert bridge can supply a code for this challenge.
    url = new URL(frame.contentWindow.location.href);
  } catch {
    clearTimeout(request.loading);
    qrStatus.textContent = '';
    frame.style.visibility = 'visible';
    return;
  }
  if (url.href === 'about:blank') return;
  if (url.origin !== location.origin || url.pathname !== '/auth/wechat/callback' ||
      url.searchParams.get('embedded') !== '1' || url.searchParams.getAll('state').length !== 1 ||
      url.searchParams.get('state') !== state) return resetWidget(messages.expired);

  const codes = url.searchParams.getAll('code');
  if (codes.length > 1) return resetWidget(messages.failed);
  clearTimeout(request.loading);
  clearTimeout(request.expiry);
  slot.replaceChildren();
  refresh.disabled = true;
  qrStatus.textContent = '正在确认登录…';
  request.loading = setTimeout(() => resetWidget(messages.failed), 15000);
  try {
    const code = url.searchParams.has('error') ? '' : (codes[0] || '');
    const result = await postLogin('callback', {state, code}, request);
    if (request !== attempt) return;
    if (result.authenticated === true) return location.replace('/studio/');
    resetWidget(messages[result.error] || messages.failed);
  } catch {
    if (request === attempt) resetWidget(messages.failed);
  }
}

async function showCode() {
  resetWidget('正在加载微信二维码…');
  const request = {controller: new AbortController()};
  attempt = request;
  request.loading = setTimeout(() => resetWidget('二维码加载超时，请刷新重试。'), 15000);
  try {
    const result = await postLogin('qr', {}, request);
    if (request !== attempt) return;
    if (result.authenticated === true) return location.replace('/studio/');
    if (result.error) return resetWidget(messages[result.error] || messages.failed);
    const target = new URL(result.url);
    const state = target.searchParams.get('state');
    if (target.origin !== 'https://open.weixin.qq.com' || target.pathname !== '/connect/qrconnect' ||
        !/^[a-f0-9]{48}$/.test(state)) return resetWidget(messages.failed);
    const frame = document.createElement('iframe');
    frame.title = '微信登录二维码';
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms');
    frame.setAttribute('scrolling', 'no');
    frame.style.visibility = 'hidden';
    frame.addEventListener('load', () => frameLoaded(frame, state, request));
    frame.src = target.href;
    request.expiry = setTimeout(() => resetWidget('二维码已过期，请刷新后重新扫码。'), result.expiresIn * 1000);
    slot.append(frame);
  } catch {
    if (request === attempt) resetWidget('暂时无法加载二维码，请刷新重试。');
  }
}

function closeLogin() {
  resetWidget('');
  panel.hidden = true;
  display.classList.remove('signing-in');
  byId('preview').inert = false;
  login.setAttribute('aria-expanded', 'false');
  login.focus({preventScroll: true});
  if (resumePreview && !document.hidden) byId('play').click();
}

login.addEventListener('click', () => {
  if (!panel.hidden) return closeLogin();
  resumePreview = Boolean(timer);
  pause();
  notice.textContent = '';
  byId('preview').inert = true;
  display.classList.add('signing-in');
  panel.hidden = false;
  login.setAttribute('aria-expanded', 'true');
  byId('closeLogin').focus({preventScroll: true});
  panel.scrollIntoView({block: 'nearest', inline: 'nearest'});
  sizeWidget();
  void showCode();
});
byId('closeLogin').addEventListener('click', closeLogin);
refresh.addEventListener('click', showCode);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !panel.hidden) closeLogin();
});
