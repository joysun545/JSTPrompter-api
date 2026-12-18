'use strict';

const byId = id => document.getElementById(id);
const notice = byId('notice');
const loginLinks = document.querySelectorAll('[data-login]');
const messages = {
  expired: '登录已过期，请重新扫码。',
  cancelled: '已取消登录。',
  failed: '微信登录未完成，请重新扫码。',
  unavailable: '微信登录暂未开放，请稍后再试。',
  signedout: '已退出登录。',
};
const result = new URLSearchParams(location.search).get('login');
if (Object.prototype.hasOwnProperty.call(messages, result)) notice.textContent = messages[result];

let configured;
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
    configured = session.configured;
    loginLinks.forEach(link => { link.hidden = signedIn; });
    byId('studio').hidden = !signedIn;
    byId('logout').hidden = !signedIn;
    if (signedIn) notice.textContent = '';
  } catch {
    // The ordinary login link works even if session information is unavailable.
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
loginLinks.forEach(link => {
  link.addEventListener('click', event => {
    if (configured !== false) return;
    event.preventDefault();
    notice.textContent = messages.unavailable;
  });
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
