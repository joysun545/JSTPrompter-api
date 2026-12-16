"""No-login guest tests via a trusted loopback proxy. No model download."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import gzip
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

from server import HOST, IDENTITY, VERSION, Handler, StudioServer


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
        self.headers["Cookie"] = self.new_guest()

    def new_guest(self):
        self.request("/", headers={"Cookie": None})
        cookie = self.response["Set-Cookie"]
        self.assertTrue(cookie.startswith("__Host-jstp="))
        for flag in ("Path=/", "Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(flag, cookie)
        self.assertNotIn("Domain=", cookie)
        return cookie.split(";")[0]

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
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, data, h)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, body[:300])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertNotIn(self.headers["X-JSTP-Key"].encode(), body)
            self.assertIsNone(response.headers.get("WWW-Authenticate"))
            self.response = response.headers
            if not raw and body and self.response.get_content_type() == "application/json":
                return json.loads(body)
            return body
        finally:
            conn.close()

    def test_trusted_proxy_and_static_scope(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/api/health"), {"app": IDENTITY, "version": VERSION, "access":"guest",
                                                       "instance": self.server.instance})
        self.assertRegex(self.server.instance, "^[0-9a-f]{16}$")
        self.assertEqual(self.response["X-JSTP-Instance"], self.server.instance)
        self.assertEqual(self.response["Referrer-Policy"], "same-origin")
        for field in self.headers:
            self.request("/api/scripts", headers={field: None}, status=403)
        for path in ("/", "/api/health", "/api/videos", "/api/speech/status", "/api/diagnostics/latest"):
            self.request(path, headers={"X-JSTP-Key": "invalid"}, status=403)
        self.request("/", headers={"X-Forwarded-Proto": "http"}, status=403)
        self.request("/", headers={"Host": "example.org"}, status=403)
        self.assertIn(b"studio.js", self.request("/"))
        self.assertTrue(self.request("/studio.js"))
        for path in ("/../server.py", "/%2e%2e/storage.py", "/.env", "/web/index.html",
                     "/%2e%2e%2fprivate.js", "/data/studio.sqlite3", "/api/overlay"):
            self.request(path, status=404)

    def test_workspace_version_is_visible_and_matches_export(self):
        page = self.request("/").decode()
        version = page.split('data-ui-revision="',1)[1].split('"',1)[0]
        brand = page.split('id="appSwitcher"',1)[1].split('</button>',1)[0]
        label = '<span id="uiRevision">' + version + '</span>'
        self.assertIn('<small>智能提词器 ' + label + '</small>', brand)
        self.assertEqual(page.count('id="uiRevision"'), 1)
        self.assertIn('<title>JoySun 智能提词器 ' + version + '</title>',page)
        self.assertIn("revision: '" + version + "'", self.request('/mobile.js').decode())
        self.assertNotIn(label, page.split('id="stage"',1)[1])

    def test_m16_entry_and_assets(self):
        page = self.request("/").decode()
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

    def test_cookie_bootstrap_and_script_isolation(self):
        self.request("/api/health", headers={"Cookie": None})
        self.assertIn("__Host-jstp=", self.response["Set-Cookie"])
        self.assertEqual(self.request("/api/videos", headers={"Cookie":None}), [])
        other = {"Cookie":self.new_guest()}
        self.assertNotEqual(self.headers["Cookie"], other["Cookie"])
        seed, = self.request("/api/scripts")
        self.assertNotEqual(seed["id"], self.request("/api/scripts", headers=other)[0]["id"])
        self.assertFalse((self.server.data/"guests").exists())
        path = "/api/scripts/" + seed["id"]
        edited = self.request(path, "PUT", {**seed, "title":"甲的试读"})
        self.request(path, "DELETE", {"revision":edited["revision"]}, headers=other, status=409)
        self.assertNotEqual(edited["title"], self.request("/api/scripts", headers=other)[0]["title"])
        self.assertEqual(self.request("/api/scripts"), [edited])
        cookie = self.headers["Cookie"]
        broken = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
        for value in (broken, cookie + "; " + cookie, "__Host-jstp=../../", None):
            self.request("/api/scripts", headers={"Cookie":value, "X-JSTP-User":"joysun"}, status=403)
        self.assertEqual(self.request("/api/scripts"), [edited])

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
        other = {"Cookie":self.new_guest()}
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
        # before the handler's finally releases its per-guest reservation.
        # Serialize comparison requests without retrying any error status.
        body = self.request(*args, **kwargs)
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            with self.server._export_lock:
                if not self.server._exports:
                    return body
            time.sleep(.001)
        self.fail('diagnostics handler did not release its reservation')

    def test_export_gzip_matches_existing_guest_json(self):
        self.request("/api/scripts", "POST", {"title": "案例", "body": "正文"}, status=201)
        folder, = (self.server.data / "guests").iterdir()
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
        self.request(path, headers={"Cookie": None, "Accept-Encoding": "gzip"}, status=403)

    def test_one_export_per_guest_until_response_finishes(self):
        path = "/api/diagnostics/latest"
        other = {"Cookie": self.new_guest()}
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
        other = {"Cookie":self.new_guest()}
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
