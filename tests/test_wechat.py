"""QR login over real loopback HTTP with only the upstream WeChat exchange mocked."""
import contextlib
import http.client
import io
import json
from pathlib import Path
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jstp_auth as auth
from server import StudioServer


class WeChatTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.appid, self.secret = "wx" + "a"*16, secrets.token_hex(16)
        key = secrets.token_hex(32)
        self.proxy = {"Host": auth.HOST, "X-Forwarded-Proto": "https", "X-JSTP-Key": key}
        self.server = StudioServer(self.data, key, port=0, credentials=(self.appid, self.secret))
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        mock = patch("jstp_auth.http.client.HTTPSConnection")
        self.upstream = mock.start()
        self.addCleanup(mock.stop)
        self.exchange = self.upstream.return_value
        self.reply = self.exchange.getresponse.return_value
        self.reply.status = 200

    def request(self, path, cookie="", status=200, *, body=None, tag=None, origin="https://" + auth.HOST):
        headers = dict(self.proxy, Cookie=cookie)
        method = "GET"
        if body is not None:
            method = "POST"
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
            if origin:
                headers["Origin"] = origin
        if tag:
            headers["X-JSTP-Session"] = tag
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port,
                                                          timeout=5)) as conn:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            self.assertEqual(response.status, status, payload[:200])
            self.assertNotIn(self.secret, str(response.headers))
            self.assertNotIn(self.secret.encode(), payload)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            if status == 302:
                self.assertEqual(payload, b"")
                return response.headers["Location"], response.headers.get_all("Set-Cookie", [])
            return json.loads(payload)

    def begin(self):
        location, cookies = self.request("/auth/wechat/start?next=https://invalid.example/", status=302)
        url = urlsplit(location)
        self.assertEqual((url.scheme, url.netloc, url.path, url.fragment),
                         ("https", "open.weixin.qq.com", "/connect/qrconnect", "wechat_redirect"))
        params = parse_qs(url.query)
        state, = params.pop("state")
        self.assertRegex(state, "^[0-9a-f]{48}$")
        self.assertEqual(params, {"appid": [self.appid], "scope": ["snsapi_login"],
                                  "response_type": ["code"], "redirect_uri": [auth.CALLBACK]})
        cookie, = cookies
        self.assertRegex(cookie, "^__Host-jstp-login=[0-9a-f]{64}; Path=/; Max-Age=300; Secure; HttpOnly; SameSite=Lax$")
        self.assertNotIn(state, cookie)
        return "/auth/wechat/callback?state=" + state, cookie.split(";")[0]

    def login(self, openid):
        path, cookie = self.begin()
        self.reply.read.return_value = json.dumps({"openid": openid, "access_token": "private"}).encode()
        target, cookies = self.request(path + "&code=mock-code&next=https://invalid.example/", cookie, 302)
        self.assertEqual(target, "/studio/")
        deleted, new = cookies
        self.assertIn("__Host-jstp-login=; Path=/; Max-Age=0", deleted)
        self.assertRegex(new, "^__Host-jstp-session=[0-9a-f]{64}; Path=/; Max-Age=604800; Secure; HttpOnly; SameSite=Lax$")
        self.upstream.assert_called_with("api.weixin.qq.com", timeout=8)
        method, endpoint = self.exchange.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(endpoint).path, "/sns/oauth2/access_token")
        self.assertEqual(parse_qs(urlsplit(endpoint).query),
                         {"appid": [self.appid], "secret": [self.secret],
                          "code": ["mock-code"], "grant_type": ["authorization_code"]})
        self.assertEqual(self.request(path + "&code=again", cookie, 302), ("/?login=expired", []))
        token_cookie = new.split(";")[0]
        session = self.request("/api/session", token_cookie)
        self.assertTrue(session["authenticated"])
        self.assertNotIn(openid, str(session))
        self.assertNotIn(token_cookie.split("=")[1], str(session))
        return token_cookie, session["sessionTag"]

    def test_cross_device_isolation_logout_and_old_tab(self):
        first, tag = self.login("one_person")
        script = {"title": "扫码测试", "body": "我的台词"}
        created = self.request("/api/scripts", first, 201, body=script, tag=tag)
        second, other_tag = self.login("one_person")
        self.assertNotEqual(tag, other_tag)
        self.assertIn(created, self.request("/api/scripts", second))
        other, _ = self.login("another_person")
        self.assertNotIn(created, self.request("/api/scripts", other))
        for stale in (None, tag):
            self.request("/api/scripts", other, 401, body=script, tag=stale)
        self.assertNotIn(created, self.request("/api/scripts", other))
        self.request("/auth/logout", first, 404)
        for origin in (None, "https://www.joysundigitech.com"):
            self.request("/auth/logout", first, 403, body={}, tag=tag, origin=origin)
        self.assertEqual(self.request("/auth/wechat/start", first, 302), ("/studio/", []))
        self.assertTrue(self.request("/auth/logout", first, body={}, tag=tag)["ok"])
        self.request("/api/scripts", first, 401)
        self.assertIn(created, self.request("/api/scripts", second))
        db = (self.data / "sessions.sqlite3").read_bytes()
        for secret in (self.secret, "one_person", "another_person", second.split("=")[1]):
            self.assertNotIn(secret.encode(), db)

    def test_callback_requires_one_matching_unexpired_browser_challenge(self):
        path, cookie = self.begin()
        _, another = self.begin()
        for invalid in ("", another, cookie + "; " + cookie, cookie + "x"):
            self.assertEqual(self.request(path + "&code=ok", invalid, 302), ("/?login=expired", []))
        self.assertEqual(self.request(path + "&state=duplicate&code=ok", cookie, 302),
                         ("/?login=expired", []))
        with patch.object(auth.time, "monotonic", return_value=time.monotonic() + auth.LOGIN_TTL + 1):
            self.assertFalse(self.server.login.consume(path.split("=")[1], cookie.split("=")[1]))
        self.assertEqual(self.request(path + "&code=ok", cookie, 302), ("/?login=expired", []))
        self.upstream.assert_not_called()

    def test_cancellation_and_malformed_codes_consume_state_without_exchange(self):
        for suffix, reason in (("", "cancelled"), ("&error=access_denied", "cancelled"),
                               ("&code=abc&code=def", "failed"), ("&code=bad%20code", "failed")):
            path, cookie = self.begin()
            target, cookies = self.request(path + suffix, cookie, 302)
            self.assertEqual(target, "/?login=" + reason)
            self.assertEqual(len(cookies), 1)
            self.assertIn("Max-Age=0", cookies[0])
            self.assertEqual(self.request(path + "&code=other", cookie, 302), ("/?login=expired", []))
        self.upstream.assert_not_called()

    def test_exchange_errors_are_private_and_never_grant_access(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            for status, payload in [(302, b'{}'), (200, b'not JSON'), (200, b'[]'),
                                    (200, b'{"errcode":40029,"errmsg":"private"}'),
                                    (200, b'{"openid":"no-token"}'),
                                    (200, b'{"openid":"../unsafe","access_token":"private"}')]:
                self.reply.status = status
                self.reply.read.return_value = payload
                path, cookie = self.begin()
                target, cookies = self.request(path + "&code=abc", cookie, 302)
                self.assertEqual(target, "/?login=failed")
                self.assertEqual(len(cookies), 1)
                self.assertNotIn(auth.SESSION_COOKIE, cookies[0])
            self.exchange.request.side_effect = TimeoutError("private")
            path, cookie = self.begin()
            self.assertEqual(self.request(path + "&code=def", cookie, 302)[0], "/?login=failed")
        self.assertNotIn("private", output.getvalue())
        self.assertIn("40029", output.getvalue())
        self.assertFalse((self.data / "users").exists())

    def test_persistence_expiry_and_appid_replacement(self):
        cookie, _ = self.login("user_id")
        auth.initialize(self.data, self.appid)
        self.assertTrue(self.request("/api/session", cookie)["authenticated"])
        with patch.object(auth.time, "time", return_value=time.time() + auth.SESSION_TTL + 1):
            self.request("/api/scripts", cookie, 401)
        auth.initialize(self.data, "wx" + "b"*16)
        self.request("/api/scripts", cookie, 401)

    def test_missing_credentials(self):
        self.server.login = auth.WebsiteLogin("", "")
        self.assertFalse(self.request("/api/session")["configured"])
        for path in ("/auth/wechat/start", "/auth/wechat/callback?state=no&code=bad"):
            self.assertEqual(self.request(path, status=302), ("/?login=unavailable", []))
        self.upstream.assert_not_called()
