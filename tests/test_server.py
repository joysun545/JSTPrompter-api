"""Authenticated workspaces via a trusted loopback proxy. No model download."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import gzip
import hashlib
import hmac
import http.client
import io
import json
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from deploy import jstp
from jstp_auth import issue_session
from server import HOST, IDENTITY, VERSION, Handler, StudioServer
from storage import Store


class ServerTests(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as path:
            with self.assertRaises(ValueError):
                StudioServer(path, "", port=0)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        key = secrets.token_hex(32)
        self.headers = {"Host": HOST, "X-Forwarded-Proto": "https", "X-JSTP-Key": key}
        self.origin = "https://" + HOST
        self.server = StudioServer(folder.name, key, port=0)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.account = secrets.token_hex(32)
        self.headers["Cookie"] = self.new_session(self.account)

    def new_session(self, account=None):
        token = issue_session(self.server.data, account or secrets.token_hex(32))
        self.assertRegex(token, "^[0-9a-f]{64}$")
        return "__Host-jstp-session=" + token

    def request(self, path, method="GET", data=None, *, headers=None, status=200, raw=False):
        h = self.headers.copy()
        if method not in ("GET", "HEAD"):
            h["Origin"] = self.origin
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            h["Content-Type"] = "application/json"
        elif isinstance(data, bytes):
            h["Content-Type"] = "application/octet-stream"
        if headers:
            for k, v in headers.items():
                if v is None:
                    h.pop(k, None)
                else:
                    h[k] = v
        if method not in ("GET", "HEAD") and "Cookie" in h:
            token = h["Cookie"].split("__Host-jstp-session=")[-1].split(";")[0]
            h.setdefault("X-JSTP-Session", hashlib.sha256(("tab/" + token).encode()).hexdigest()[:24])
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, data, h)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, body[:300])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertNotIn(self.headers["X-JSTP-Key"].encode(), body)
            if h.get("Cookie", "").startswith("__Host-jstp-session="):
                self.assertNotIn(h["Cookie"].split("=", 1)[1].encode(), body)
            self.assertIsNone(response.headers.get("WWW-Authenticate"))
            self.response = response.headers
            if not raw and body and self.response.get_content_type() == "application/json":
                return json.loads(body)
            return body
        finally:
            conn.close()

    def test_trusted_proxy_and_static_scope(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/api/health"), {"app": IDENTITY, "version": VERSION, "access":"wechat",
                                                       "configured": False, "instance": self.server.instance})
        self.assertRegex(self.server.instance, "^[0-9a-f]{16}$")
        self.assertEqual(self.response["X-JSTP-Instance"], self.server.instance)
        self.assertEqual(self.response["Referrer-Policy"], "no-referrer")
        for field in ("Host", "X-Forwarded-Proto", "X-JSTP-Key"):
            self.request("/api/scripts", headers={field: None}, status=403)
        for path in ("/", "/api/health", "/api/videos", "/api/speech/status", "/api/diagnostics/latest"):
            self.request(path, headers={"X-JSTP-Key": "invalid"}, status=403)
        self.request("/", headers={"X-Forwarded-Proto": "http"}, status=403)
        self.request("/", headers={"Host": "example.org"}, status=403)
        self.assertIn(b"studio.js", self.request("/studio/"))
        self.assertTrue(self.request("/studio.js"))
        for path in ("/../server.py", "/%2e%2e/storage.py", "/.env", "/web/index.html",
                     "/%2e%2e%2fprivate.js", "/data/studio.sqlite3", "/api/overlay"):
            self.request(path, status=404)

    def test_workspace_version_is_visible_and_matches_export(self):
        page = self.request("/studio/").decode()
        version = page.split('data-ui-revision="',1)[1].split('"',1)[0]
        brand = page.split('id="appSwitcher"',1)[1].split('</button>',1)[0]
        label = '<span id="uiRevision">' + version + '</span>'
        self.assertIn('<small>智能提词器 ' + label + '</small>', brand)
        self.assertEqual(page.count('id="uiRevision"'), 1)
        self.assertIn('<title>JoySun 智能提词器 ' + version + '</title>',page)
        self.assertIn("revision: '" + version + "'", self.request('/mobile.js').decode())
        self.assertNotIn(label, page.split('id="stage"',1)[1])

    def test_m16_entry_and_assets(self):
        page = self.request("/studio/").decode()
        self.assertIn('data-ui-revision="M1.6"', page)
        self.assertIn('viewport-fit=cover', page)
        self.assertIn('href="/mobile.css"', page)
        for name in ("exportDiagnostics", "record", "preview", "prompt", "play",
                     "changeScript", "openCues", "openSettings", "fullBtn"):
            self.assertEqual(page.count('id="' + name + '"'), 1)
        for path, mime in (("/mobile.js", "text/javascript"), ("/phone-rows.js", "text/javascript"),
                           ("/continuity.js", "text/javascript"),
                           ("/phone-phrases.js", "text/javascript"), ("/mobile.css", "text/css")):
            self.assertTrue(self.request(path))
            self.assertEqual(self.response.get_content_type(), mime)
            self.assertEqual(self.response["Cache-Control"], "no-store")
        self.assertIn(b"./mobile.js", self.request("/studio.js"))

    def test_public_home_does_not_grant_workspace_access(self):
        anon = {"Cookie": None}
        for url in ("/", "/index.html", "/home.html"):
            page = self.request(url, headers=anon)
            self.assertEqual(page.count(b'<button id="login"'), 1)
            self.assertIn(b'id="loginPanel"', page)
            self.assertIn(b'id="closeLogin"', page)
            self.assertNotIn(b'/auth/wechat/start', page)
            self.assertNotIn(b'<iframe', page)
            self.assertNotIn('微信扫码登录'.encode(), page)
            self.assertIn("frame-src 'self' https://open.weixin.qq.com;", self.response["Content-Security-Policy"])
            self.assertEqual(self.response["X-Frame-Options"], "DENY")
            self.assertIn(b"/home.js", page)
            self.assertNotIn(b"/studio.js", page)
            self.assertNotIn("Set-Cookie", self.response)
        for url in ("/studio", "/studio/"):
            self.request(url, headers=anon, status=302)
            self.assertEqual(self.response["Location"], "/")
        self.request("/api/health", headers=anon)
        self.assertNotIn("Set-Cookie", self.response)
        self.assertFalse(self.request("/api/session", headers=anon)["authenticated"])
        for path in ("/api/scripts", "/api/videos", "/api/speech/status", "/api/diagnostics/latest"):
            self.request(path, headers=anon, status=401)
        for path in ("/api/scripts", "/api/recordings", "/api/speech/prepare", "/api/speech/start"):
            self.request(path, "POST", {}, headers=anon, status=401)
        self.assertFalse((self.server.data / "guests").exists())

    def test_session_and_script_isolation(self):
        other = {"Cookie": self.new_session()}
        self.assertNotEqual(self.headers["Cookie"], other["Cookie"])
        seed, = self.request("/api/scripts")
        self.assertNotEqual(seed["id"], self.request("/api/scripts", headers=other)[0]["id"])
        self.assertFalse((self.server.data / "users" / self.account / "studio.sqlite3").exists())
        path = "/api/scripts/" + seed["id"]
        edited = self.request(path, "PUT", {**seed, "title":"甲的试读"})
        self.request(path, "DELETE", {"revision":edited["revision"]}, headers=other, status=409)
        self.assertNotEqual(edited["title"], self.request("/api/scripts", headers=other)[0]["title"])
        self.assertEqual(self.request("/api/scripts"), [edited])
        cookie = self.headers["Cookie"]
        broken = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
        for value in (broken, cookie + "; " + cookie, "__Host-jstp-session=../../", "__Host-jstp=../../", None):
            self.request("/api/scripts", headers={"Cookie":value, "X-JSTP-User":"joysun"}, status=401)
        same_account = {"Cookie": self.new_session(self.account)}
        self.assertNotEqual(cookie, same_account["Cookie"])
        self.assertEqual(self.request("/api/scripts", headers=same_account), [edited])
        self.assertEqual(self.request("/api/scripts"), [edited])

    def trial_workspace(self):
        # Recreate the cookie and directory issued by the pre-login M1.6 server.
        nonce = secrets.token_hex(32).encode("ascii")
        signature = hmac.digest(self.headers["X-JSTP-Key"].encode("ascii"),
                                b"jstp-guest-v1/" + nonce, "sha256").hex()
        folder = self.server.data / "guests" / hashlib.sha256(nonce).hexdigest()
        trial = Store(folder, "旧版试读")
        script = trial.save_script({"title": "试用台词", "body": "仅用于旧浏览器。"})
        return "__Host-jstp=" + nonce.decode() + "." + signature, trial, script

    def test_trial_transfer_requires_both_sessions_and_explicit_confirmation(self):
        legacy, trial, script = self.trial_workspace()
        take = trial.create_take({"title": "旧版试拍", "mime": "video/webm",
                                  "width": 1080, "height": 1920, "fps": 30})["id"]
        trial.write(take, 0, b"trial recording")
        trial.finish(take, {"count": 1, "duration_ms": 100})
        url = "/api/import-trial"
        combined = {"Cookie": self.headers["Cookie"] + "; " + legacy}
        info = self.request("/api/session", headers=combined)
        self.assertTrue(info["canImport"])
        body = {"confirm": True, "sessionTag": info["sessionTag"]}

        self.request("/api/scripts", headers={"Cookie": legacy}, status=401)
        self.request(url, "POST", body, headers={"Cookie": legacy}, status=401)
        self.request(url, "POST", body, status=409)
        invalid = legacy[:-1] + ("0" if legacy[-1] != "0" else "1")
        for cookie in (invalid, legacy + "; " + legacy):
            bad = {"Cookie": self.headers["Cookie"] + "; " + cookie}
            self.assertFalse(self.request("/api/session", headers=bad)["canImport"])
            self.request(url, "POST", body, headers=bad, status=409)
        self.request(url, "POST", {"confirm": True}, headers=combined, status=403)
        self.request(url, "POST", {**body, "sessionTag": "wrong"}, headers=combined, status=403)
        self.request(url, "POST", {**body, "confirm": False}, headers=combined, status=400)
        self.request(url, "POST", body, headers={**combined, "Origin": "https://example.org"}, status=403)
        self.assertIn(script, trial.scripts())
        self.assertNotIn(script, self.request("/api/scripts", headers=combined))
        self.assertEqual(self.request("/api/videos", headers=combined), [])

        self.assertTrue(self.request(url, "POST", body, headers=combined)["ok"])
        self.assertIn("__Host-jstp=;", self.response["Set-Cookie"])
        self.assertIn("Max-Age=0", self.response["Set-Cookie"])
        self.assertFalse(trial.root.exists())
        self.assertFalse(self.request("/api/session", headers=combined)["canImport"])
        self.request(url, "POST", body, headers=combined, status=409)
        other = {"Cookie": self.new_session() + "; " + legacy}
        tag = self.request("/api/session", headers=other)["sessionTag"]
        self.request(url, "POST", {**body, "sessionTag": tag}, headers=other, status=409)
        self.assertNotIn(script, self.request("/api/scripts", headers=other))
        self.assertIn(script, self.request("/api/scripts", headers={"Cookie": self.new_session(self.account)}))
        self.assertEqual(self.request("/api/videos/" + take + "/file"), b"trial recording")

    def test_trial_transfer_never_overwrites_an_existing_account(self):
        legacy, trial, script = self.trial_workspace()
        self.request("/api/scripts", "POST", {"title": "现有台词", "body": "原稿"}, status=201)
        original = self.request("/api/scripts")
        combined = {"Cookie": self.headers["Cookie"] + "; " + legacy}
        info = self.request("/api/session", headers=combined)
        self.assertFalse(info["canImport"])
        self.request("/api/import-trial", "POST", {"confirm": True, "sessionTag": info["sessionTag"]},
                     headers=combined, status=409)
        self.assertEqual(self.request("/api/scripts"), original)
        self.assertIn(script, trial.scripts())

    def test_only_same_origin_can_change_data(self):
        content = {"title": "试读", "body": "今天晴天。"}
        scripts = self.request("/api/scripts")
        for origin in (None, "null", "http://" + HOST, "https://example.org", "https://pldp.joysundigitech.com"):
            self.request("/api/scripts", "POST", content, headers={"Origin": origin}, status=403)
        self.request("/api/scripts", "POST", content, headers={"Sec-Fetch-Site": "cross-site"}, status=403)
        self.assertEqual(scripts, self.request("/api/scripts"))
        created = self.request("/api/scripts", "POST", content, status=201)
        path = "/api/scripts/" + created["id"]
        updated = self.request(path, "PUT", {**content, "revision": 1})
        self.assertEqual(updated["revision"], 2)
        self.request(path, "DELETE", {"revision": 1}, status=409)
        self.request(path, "DELETE", {"revision": 2})
        self.assertEqual(scripts, self.request("/api/scripts"))

    def test_save_play_download_and_delete(self):
        take = self.request("/api/recordings", "POST", {
            "title": "试拍", "mime": "video/webm;codecs=vp8,opus",
            "width": 1080, "height": 1920, "fps": 30}, status=201)
        path = "/api/recordings/" + take["id"]
        video = "/api/videos/" + take["id"] + "/file"
        self.request(path + "/chunks/0", "PUT", b"first")
        self.request(path + "/chunks/0", "PUT", b"first")
        self.request(path + "/chunks/0", "PUT", b"retry", status=409)
        self.request(path + "/chunks/1", "PUT", b"last")
        finish = {"count": 2, "duration_ms": 2500}
        result = self.request(path + "/finish", "POST", finish)
        self.assertEqual(result["bytes"], 9)
        self.assertEqual(result, self.request(path + "/finish", "POST", finish))
        self.assertEqual(self.request("/api/videos"), [result])
        self.request(video, headers={"Cookie": None, "Range": "bytes=0-1"}, status=401)
        self.request(video + "?download=1", headers={"Cookie": None}, status=401)
        self.request(path, "DELETE", headers={"Cookie": None}, status=401)
        self.assertEqual(self.request(video, headers={"Cookie": self.new_session(self.account)}), b"firstlast")
        other = {"Cookie": self.new_session()}
        self.assertEqual(self.request("/api/videos", headers=other), [])
        self.request(video, headers=other, status=404)
        self.request(video+"?download=1", headers=other, status=404)
        self.request(path, "DELETE", headers=other, status=404)
        self.assertEqual(self.request(video, headers={"Range": "bytes=3-6"}, status=206), b"stla")
        self.assertEqual(self.response["Content-Range"], "bytes 3-6/9")
        self.request(video, headers={"Range": "bytes=9-10"}, status=416)
        self.assertEqual(self.request(video, "HEAD"), b"")
        self.assertEqual(self.response["Content-Length"], "9")
        self.assertEqual(self.request(video + "?download=1"), b"firstlast")
        self.assertIn("attachment", self.response["Content-Disposition"])
        self.request("/api/videos/" + take["id"], "DELETE")
        self.request(video, status=404)

    def test_deployment_stream_across_http_threads_uses_one_model_worker(self):
        model_threads = []
        class Model:
            def __init__(self, **kwargs):
                model_threads.append(threading.current_thread())

            def generate(self, **kwargs):
                model_threads.append(threading.current_thread())
                return []

        self.server.funasr.model_factory = Model
        self.request("/api/speech/prepare", "POST", {})
        def request(host, uri, *, guest, data=None):
            code = 201 if uri == "/api/speech/start" else 200
            info = self.request(uri, "GET" if data is None else "POST", data, status=code)
            return code, json.dumps(info)

        with patch.object(jstp, "request", side_effect=request), patch.object(jstp.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            jstp.check_stream(self.server.instance)
        self.assertEqual(len(model_threads), 9)  # load, 6 windows, endpoint, stop
        self.assertEqual(len(set(model_threads)), 1)
        self.assertFalse(self.server.funasr.sessions)
        self.server.funasr.close()
        self.assertFalse(model_threads[0].is_alive())

    def completed_export(self, *args, **kwargs):
        # The client can receive the last byte (particularly for HEAD) just
        # before the handler's finally releases its per-account reservation.
        # Serialize comparison requests without retrying any error status.
        body = self.request(*args, **kwargs)
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            with self.server._export_lock:
                if not self.server._exports:
                    return body
            time.sleep(.001)
        self.fail('diagnostics handler did not release its reservation')

    def test_export_gzip_matches_existing_account_json(self):
        self.request("/api/scripts", "POST", {"title": "案例", "body": "正文"}, status=201)
        folder = self.server.data / "users" / self.account
        records = folder / "speech_diagnostics"
        records.mkdir()
        sample = {"rows": [{"seq": i, "text": "恢复跟读"} for i in range(250)],
                  "runtime": "secret", "failed": "private", "inference_events": list(range(250))}
        (records / "V04310_sample.json").write_text(json.dumps(sample), encoding="utf-8")
        path = "/api/diagnostics/latest"
        plain = self.completed_export(path, raw=True)
        speech = json.loads(plain)["latest_speech"]
        self.assertEqual(speech["rows"], sample["rows"][-200:])
        self.assertEqual(speech["inference_events"], sample["inference_events"])
        self.assertEqual(speech["failed"], "inference_failed")
        self.assertNotIn("runtime", speech)
        for header in ("gzip", "deflate, GZip;q=0.5, br", "*;q=1"):
            body = self.completed_export(path, headers={"Accept-Encoding": header}, raw=True)
            self.assertEqual(self.response["Content-Encoding"], "gzip")
            self.assertEqual(self.response["Vary"], "Accept-Encoding")
            self.assertEqual(int(self.response["Content-Length"]), len(body))
            self.assertLess(len(body), len(plain))
            self.assertEqual(gzip.decompress(body), plain)
        self.assertEqual(self.completed_export(path, "HEAD", headers={"Accept-Encoding": "gzip"}), b"")
        self.assertEqual(int(self.response["Content-Length"]), len(body))
        self.assertEqual(self.response["Content-Encoding"], "gzip")
        for header in ("identity", "br, notgzip", "gzip;q=0", "*;q=1, gzip;q=0.000", "gzip;q=bad"):
            self.assertEqual(self.completed_export(path, headers={"Accept-Encoding": header}, raw=True), plain)
            self.assertEqual(self.response["Vary"], "Accept-Encoding")
            self.assertNotIn("Content-Encoding", self.response)
        self.request("/api/scripts", "POST", {"title": "普通", "body": "原样" * 1000},
                     headers={"Accept-Encoding": "gzip"}, status=201)
        self.assertNotIn("Content-Encoding", self.response)
        self.request(path, headers={"Cookie": None, "Accept-Encoding": "gzip"}, status=401)

    def test_one_export_per_account_until_response_finishes(self):
        path = "/api/diagnostics/latest"
        other = {"Cookie": self.new_session()}
        same_account = {"Cookie": self.new_session(self.account)}
        entered, release = threading.Event(), threading.Event()
        original = Handler.export_diagnostics

        def slow_export(handler, folder):
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(4))
            return original(handler, folder)

        with patch.object(Handler, "export_diagnostics", slow_export), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.request, path)
            try:
                self.assertTrue(entered.wait(2))
                self.assertIn("正在导出", self.request(path, status=409)["error"])
                self.assertEqual(self.response["Retry-After"], "2")
                self.request(path, headers=same_account, status=409)
                self.assertIsNone(self.request(path, headers=other)["latest_speech"])
                self.assertEqual(self.request("/api/health")["instance"], self.server.instance)
            finally:
                release.set()
            self.assertIsNone(first.result()["latest_speech"])
        self.assertIsNone(self.request(path)["latest_speech"])

    def test_disconnected_export_does_not_block_retry(self):
        path = "/api/diagnostics/latest"
        with patch.object(Handler, "export_diagnostics", side_effect=BrokenPipeError):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.request(path)
        self.assertIsNone(self.request(path)["latest_speech"])

    def test_m14_phone_crossing_retry_and_diagnostics(self):
        words = iter(['精', '选京', '剧规', '划分镜'])
        class Model:
            def generate(self, *, is_final, **kwargs):
                return [{'text': '' if is_final else next(words)}]
        self.server.funasr.model_factory = lambda **kwargs: Model()
        rows = ['精选金句，', '规划分镜。', '根据内容展开。']
        capture = dict(numericPaintVersion=1, followRevision=14, compactRows=True)
        sid = self.request('/api/speech/start', 'POST', dict(lines=rows,
                           alignmentLines=rows, capture=capture), status=201)['id']
        path = '/api/speech/'+sid
        pcm = (1450).to_bytes(2, 'little') * 3200
        packets = []
        for seq in range(12):
            url = path+'/audio?seq='+str(seq)
            packet = self.request(url, 'POST', pcm)
            self.assertEqual(packet,self.request(url, 'POST', pcm))
            packets.append(packet)
        self.assertEqual(packets[8]['reading_progress']['cursor'],5)
        self.assertEqual(packets[11]['reading_progress']['cursor'],8)
        self.assertIn('m14',packet['follow_recovery'])
        self.request(path+'/stop', 'POST')
        log = self.request('/api/diagnostics/latest')['latest_speech']
        self.assertEqual(log['capture'], capture)
        self.assertEqual(log['transcript'], '精选京剧规划分镜')
        events = [e for e in log['inference_events'] if e['kind']=='window']
        self.assertEqual(len(events),4)
        for event in events:
            reply = packets[event['event_id'][3]]
            self.assertEqual(event['mobile_follow']['progress'],reply['reading_progress'])
            self.assertEqual(event['presentation'],reply['presentation'])

    def test_mobile_stream_retry_and_export_keep_actual_projection(self):
        words = iter(['开始', '测试', '语音', '规', '划分', '进'])
        class Model:
            def generate(self, *, is_final, **kwargs):
                return [{'text': '' if is_final else next(words)}]
        self.server.funasr.model_factory = lambda **kwargs: Model()
        rows = ['开始测试语音，', '规划分镜，', '制作视频。']
        capture = {'numericPaintVersion':1, 'followRevision':12, 'compactRows':True}
        sid = self.request('/api/speech/start', 'POST', dict(lines=rows,
                           alignmentLines=rows, capture=capture), status=201)['id']
        path = '/api/speech/'+sid
        pcm = (1450).to_bytes(2, 'little') * 3200
        for seq in range(18):
            packet = self.request(path+'/audio?seq='+str(seq), 'POST', pcm)
        self.assertEqual(packet, self.request(path+'/audio?seq=17', 'POST', pcm))
        self.assertIn('m12', packet['follow_recovery'])
        self.assertEqual(packet['reading_progress']['cursor'], 10)
        final = self.request(path+'/stop', 'POST')
        self.assertFalse(final['switched'])
        log = self.request('/api/diagnostics/latest')['latest_speech']
        self.assertEqual(log['capture'], capture)
        self.assertEqual(log['transcript'], '开始测试语音规划分进')
        last = [e for e in log['inference_events'] if e['kind']=='window'][-1]
        self.assertEqual(last['mobile_follow']['progress'], packet['reading_progress'])
        self.assertEqual(last['presentation'], packet['presentation'])
        self.assertEqual(log['audio_samples'], 18*3200)

    def test_streaming_and_export_no_local_paths(self):
        class Model:
            def generate(self, *, input, cache, is_final, **kwargs):
                return [{"text": "末尾" if is_final else "今天晴天"}]

        self.server.funasr.model_factory = lambda **kwargs: Model()
        self.assertNotIn("runtime", self.request("/api/speech/status"))
        self.assertTrue(self.request("/api/speech/prepare", "POST")["ready"])
        script = ["今天晴天", "适合拍摄", "结尾"]
        started = self.request("/api/speech/start", "POST",
                               {"lines": script, "alignmentLines": script}, status=201)
        path = "/api/speech/" + started["id"]
        pcm = b"\xdc\x05" * 3200
        other = {"Cookie": self.new_session()}
        self.request(path + "/audio?seq=0", "POST", pcm, headers=other, status=404)
        self.request(path + "/seek", "POST", {"lineIndex":0}, headers=other, status=404)
        self.request(path + "/stop", "POST", headers=other, status=404)
        for i in range(3):
            packet = self.request(path + "/audio?seq=" + str(i), "POST", pcm)
            self.assertEqual(packet["inference_update"], i == 2)
        self.assertEqual(packet["audio_samples"], 9600)
        self.assertEqual(packet["transcript"], "今天晴天")
        self.assertEqual(packet, self.request(path + "/audio?seq=2", "POST", pcm))
        self.assertEqual(self.request(path + "/seek", "POST", {"lineIndex": 2})["display_line_index"], 2)
        self.request(path + "/audio?seq=3", "POST", pcm)
        final = self.request(path + "/stop", "POST")
        self.assertTrue(final["final"])
        self.assertFalse(final["switched"])
        self.assertEqual(final, self.request(path + "/stop", "POST"))
        self.request(path + "/stop", "POST", headers=other, status=404)
        self.assertIsNone(self.request("/api/diagnostics/latest", headers=other)["latest_speech"])
        latest = self.request("/api/diagnostics/latest")
        self.assertEqual(latest["instance"], self.server.instance)
        self.assertEqual(self.response["X-JSTP-Instance"], self.server.instance)
        self.assertTrue(latest["latest_speech_info"]["current_process"])
        self.assertEqual(latest["latest_speech"]["audio_samples"], 12800)
        self.assertNotIn("runtime", latest["latest_speech"])
        self.assertNotIn(str(self.server.data), json.dumps([final, latest]))


if __name__ == "__main__":
    unittest.main()
