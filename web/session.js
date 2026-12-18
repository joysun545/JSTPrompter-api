// A tab remembers the session it loaded. A login in a different tab must
// never redirect an in-progress upload or an edit to that other workspace.
let tag;
export async function workspaceFetch(url, options = {}) {
  if (!tag) return fetch(url, options);
  const headers = new Headers(options.headers);
  headers.set('X-JSTP-Session', tag);
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401) window.dispatchEvent(new Event('jstp:expired'));
  return response;
}

export async function openSession() {
  const response = await fetch('/api/session', { cache: 'no-store' });
  if (!response.ok) throw new Error('登录状态检查失败，请刷新后重试。');
  const session = await response.json();
  if (!session.authenticated || !session.sessionTag || (tag && tag !== session.sessionTag)) {
    window.dispatchEvent(new Event('jstp:expired'));
    return null;
  }
  tag = session.sessionTag;
  return session;
}
