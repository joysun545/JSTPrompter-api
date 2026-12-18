"""WeChat website QR login. One process handles callbacks, SQLite stores revocable sessions."""
import hashlib
import hmac
import http.client
import json
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from urllib.parse import urlencode

HOST = "jstp.joysundigitech.com"
CALLBACK = f"https://{HOST}/auth/wechat/callback"
SESSION_COOKIE = "__Host-jstp-session"
LOGIN_COOKIE = "__Host-jstp-login"
LOGIN_TTL = 300
SESSION_TTL = 7 * 86400
KEY = re.compile(r"[a-f0-9]{64}")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def cookie(headers, name):
    values = [item.strip().partition("=")[2]
              for header in headers.get_all("Cookie", [])
              for item in header.split(";") if item.strip().startswith(name + "=")]
    return values[0] if len(values) == 1 else ""


def initialize(data, appid):
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(data / "sessions.sqlite3")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, account TEXT NOT NULL, expires INTEGER NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires)")
        # A website AppID defines the OpenID namespace. A change must log out
        # old browsers, but rotating only the secret should preserve sessions.
        db.execute("CREATE TABLE IF NOT EXISTS website (appid TEXT PRIMARY KEY)")
        if not db.execute("SELECT 1 FROM website WHERE appid=?", (appid,)).fetchone():
            db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM website")
            db.execute("INSERT INTO website VALUES(?)", (appid,))
        db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))


def issue_session(data, account, lifetime=SESSION_TTL):
    if not KEY.fullmatch(account) or not 0 < lifetime <= SESSION_TTL:
        raise ValueError("Invalid session parameters")
    token = secrets.token_hex(32)
    now = int(time.time())
    with closing(sqlite3.connect(data / "sessions.sqlite3")) as db, db:
        db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), account, now + lifetime))
    return token


def revoke_session(data, token):
    if KEY.fullmatch(token):
        with closing(sqlite3.connect(data / "sessions.sqlite3")) as db, db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token),))


def account_for(data, token):
    if not KEY.fullmatch(token):
        return None
    with closing(sqlite3.connect(data / "sessions.sqlite3")) as db:
        row = db.execute("SELECT account FROM sessions WHERE token_hash=? AND expires>?",
                         (digest(token), int(time.time()))).fetchone()
    return row[0] if row and KEY.fullmatch(row[0]) else None


def exchange_code(appid, secret, code):
    """Exchange only on the fixed official HTTPS host. Never follow a redirect or log query strings."""
    query = urlencode({"appid": appid, "secret": secret, "code": code,
                       "grant_type": "authorization_code"})
    conn = http.client.HTTPSConnection("api.weixin.qq.com", timeout=8)
    try:
        conn.request("GET", "/sns/oauth2/access_token?" + query)
        response = conn.getresponse()
        if response.status != 200:
            return None
        reply = json.loads(response.read(65536))
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        return None
    finally:
        conn.close()
    if not isinstance(reply, dict) or reply.get("errcode") or not reply.get("access_token"):
        if isinstance(reply, dict) and type(reply.get("errcode")) is int:
            print("WeChat QR login errcode", reply["errcode"], flush=True)
        return None
    openid = reply.get("openid")
    if not isinstance(openid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", openid):
        return None
    # OpenID is specific to a website application. No nickname, avatar or UnionID is needed.
    return digest("jstp-wechat-v1/" + appid + "/" + openid)


class WebsiteLogin:
    def __init__(self, appid, secret):
        self.appid = appid
        self._secret = secret
        self.configured = bool(re.fullmatch(r"wx[0-9a-f]{16}", appid)
                               and re.fullmatch(r"[a-zA-Z0-9]{32}", secret))
        self._pending = OrderedDict()
        self._lock = threading.Lock()

    def begin(self, *, embedded=False):
        if not self.configured:
            raise ValueError("Website login not configured")
        state, verifier = secrets.token_hex(24), secrets.token_hex(32)
        with self._lock:
            now = time.monotonic()
            while self._pending and (len(self._pending) >= 4096 or
                                     next(iter(self._pending.values()))[0] <= now):
                self._pending.popitem(last=False)
            self._pending[state] = (now + LOGIN_TTL, digest(verifier))
        params = {"appid": self.appid, "redirect_uri": CALLBACK, "response_type": "code",
                  "scope": "snsapi_login", "state": state}
        if embedded:
            # WeChat's website widget redirects only its frame. The top-level
            # page completes the exchange using its own first-party cookies.
            params.update(redirect_uri=CALLBACK + "?embedded=1", login_type="jssdk",
                          self_redirect="true", style="black")
        return "https://open.weixin.qq.com/connect/qrconnect?" + urlencode(params) + "#wechat_redirect", verifier

    def consume(self, state, verifier):
        if not self.configured or not KEY.fullmatch(verifier):
            return False
        with self._lock:
            attempt = self._pending.get(state)
            if not attempt or not hmac.compare_digest(attempt[1], digest(verifier)):
                return False
            del self._pending[state]
            return attempt[0] > time.monotonic()

    def exchange(self, code):
        if not self.configured or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", code):
            return None
        return exchange_code(self.appid, self._secret, code)
