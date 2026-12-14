"""Single-operator JoySun Studio. Only the local HTTPS reverse proxy is trusted."""
import argparse
import hmac
import json
import os
import re
import signal
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from speech.funasr_web_v04310 import VERSION, FunASRError, FunASRWebService
from storage import Problem, Store

WEB = Path(__file__).resolve().parent / "web"
HOST = "jstp.joysundigitech.com"
PORT = 18765
IDENTITY = "joysun.teleprompter.server"
KEY = r"([0-9a-f]{32})"
MIME = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}
DEMO = "欢迎使用智能提词器。请先编辑台词，选择设备，再开始试读。"


def enabled(name):
    value = os.environ.get(name, "1")
    if value not in ("0", "1"):
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1"


def make_service(diagnostics_dir=None):
    return FunASRWebService(
        diagnostics_dir=diagnostics_dir,
        presentation_active=enabled("JOYSUN_PRESENTATION"),
        terminal_paint_active=enabled("JOYSUN_TERMINAL_PAINT"),
        resume_handoff_active=enabled("JOYSUN_RESUME_HANDOFF"),
    )


class StudioServer(ThreadingHTTPServer):
    # One process owns the streaming model and in-memory recognition sequences.
    # Finish already accepted video writes during a controlled shutdown.
    daemon_threads = False
    allow_reuse_address = True

    def __init__(self, data, proxy_key, port=PORT):
        if len(proxy_key) < 32 or not proxy_key.isascii() or not proxy_key.isalnum():
            raise ValueError("JSTP_PROXY_KEY requires at least 32 ASCII letters or digits")
        self.proxy_key = proxy_key
        self.started_at = time.time()
        self.store = Store(data, DEMO)
        self.funasr = make_service(self.store.root / "speech_diagnostics")
        super().__init__(("127.0.0.1", port), Handler)

    def server_close(self):
        super().server_close()
        self.funasr.close()


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def version_string(self):
        return "JoySun"

    def log_message(self, format, *args):
        # Never log paths (including session IDs), request bodies or credentials.
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                         "media-src 'self' blob:; connect-src 'self'; worker-src 'self' blob:; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        super().end_headers()

    def reply(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def check_origin(self):
        # The proxy replaces these headers after HTTPS Basic authentication.
        keys = self.headers.get_all("X-JSTP-Key", [])
        users = self.headers.get_all("X-JSTP-User", [])
        if (self.headers.get_all("Host") != [HOST]
                or self.headers.get_all("X-Forwarded-Proto") != ["https"]
                or len(users) != 1 or not users[0].strip()
                or len(keys) != 1 or not keys[0].isascii()
                or not hmac.compare_digest(keys[0], self.server.proxy_key)):
            raise Problem(403, "请从工作台入口登录。")
        origins = self.headers.get_all("Origin", [])
        writing = self.command not in ("GET", "HEAD")
        if (origins or writing) and origins != ["https://" + HOST]:
            raise Problem(403, "请求来源无效。")
        if writing and self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            raise Problem(403, "请从当前工作台操作。")

    def body(self, maxbytes):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            raise Problem(400, "请求体长度无效。")
        length = lengths[0]
        if not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > maxbytes:
            raise Problem(413, "请求体大小不符合要求。")
        length = int(length)
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise Problem(400, "数据传输不完整。")
        return raw

    def payload(self):
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "需要 JSON 数据。")
        try:
            obj = json.loads(self.body(600000))
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "无效的 JSON。")
        if not isinstance(obj, dict):
            raise Problem(400, "需要 JSON 对象。")
        return obj

    def file(self, path, mime, size=None, name=None):
        if path.is_symlink() or not path.is_file():
            raise Problem(404, "找不到文件。")
        length = path.stat().st_size if size is None else min(size, path.stat().st_size)
        first, last = 0, length - 1
        byte_range = self.headers.get("Range")
        if byte_range:
            match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", byte_range)
            if not match or not any(match.groups()) or not length:
                return self.range_error(length)
            start, end = match.groups()
            if start:
                first, last = int(start), min(int(end), last) if end else last
            elif int(end):
                first = max(0, length - int(end))
            else:
                return self.range_error(length)
            if first > last:
                return self.range_error(length)
        with path.open("rb") as src:
            self.send_response(206 if byte_range else 200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Accept-Ranges", "bytes")
            if byte_range:
                self.send_header("Content-Range", f"bytes {first}-{last}/{length}")
            if name:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe=""))
            self.end_headers()
            if self.command == "HEAD":
                return
            src.seek(first)
            left = last - first + 1
            while left > 0:
                block = src.read(min(262144, left))
                if not block:
                    break
                self.wfile.write(block)
                left -= len(block)

    def range_error(self, length):
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{length}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def handle_request(self):
        try:
            self.check_origin()
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except (Problem, FunASRError) as exc:
            self.reply({"error": str(exc)}, exc.status)
        except (TypeError, ValueError, KeyError):
            self.reply({"error": "参数格式无效。"}, 400)
        except Exception as exc:
            print("Studio request failed:", type(exc).__name__, flush=True)
            self.reply({"error": "操作失败。请检查服务状态和服务器磁盘空间。"}, 500)

    def route(self):
        url = urlsplit(self.path)
        p, q = unquote(url.path), parse_qs(url.query)
        s = self.server
        m = self.command
        get = m in ("GET", "HEAD")
        if p == "/api/health" and get:
            return self.reply({"app": IDENTITY, "version": VERSION})
        if p == "/api/scripts":
            if get:
                return self.reply(s.store.scripts())
            if m == "POST":
                return self.reply(s.store.save_script(self.payload()), 201)
        match = re.fullmatch("/api/scripts/" + KEY, p)
        if match:
            if m == "PUT":
                return self.reply(s.store.save_script(self.payload(), match[1]))
            if m == "DELETE":
                return self.reply(s.store.delete_script(match[1], self.payload().get("revision")))
        if p == "/api/videos" and get:
            return self.reply(s.store.list_takes())
        if p == "/api/recordings" and m == "POST":
            return self.reply(s.store.create_take(self.payload()), 201)
        match = re.fullmatch("/api/recordings/" + KEY + r"/chunks/(\d{1,10})", p)
        if match and m == "PUT":
            return self.reply(s.store.write(match[1], int(match[2]), self.body(128 * 1024 * 1024)))
        match = re.fullmatch("/api/recordings/" + KEY + "/finish", p)
        if match and m == "POST":
            return self.reply(s.store.finish(match[1], self.payload()))
        match = re.fullmatch("/api/(?:recordings|videos)/" + KEY, p)
        if match and m == "DELETE":
            return self.reply(s.store.delete_take(match[1]))
        match = re.fullmatch("/api/videos/" + KEY + "/file", p)
        if match and get:
            with s.store.db() as db:
                row = s.store.take(db, match[1])
            suffix = row["ext"] if row["ready"] else "part"
            path = s.store.videos / (row["id"] + "." + suffix)
            return self.file(path, row["mime"], row["bytes"], row["title"] + "." + row["ext"] if "download" in q else None)
        if p == "/api/speech/status" and get:
            return self.reply(s.funasr.status())
        if p == "/api/speech/prepare" and m == "POST":
            return self.reply(s.funasr.prepare())
        if p == "/api/diagnostics/latest" and get:
            directory = s.store.root / "speech_diagnostics"
            candidate = max((x for x in directory.glob("V0*.json") if x.is_file() and not x.is_symlink()),
                            key=lambda x: x.stat().st_mtime, default=None)
            latest = None
            latest_info = {"current_process": False, "file_version": None,
                           "file_name": None, "note": "本次启动尚无语音会话记录。"}
            if candidate:
                try:
                    latest = json.loads(candidate.read_text(encoding="utf-8"))
                    latest.pop("runtime", None)
                    if latest.get("failed"):
                        latest["failed"] = "inference_failed"
                    latest["rows"] = latest.get("rows", [])[-200:]
                    current = candidate.stat().st_mtime >= s.started_at
                    latest_info = {"current_process": current,
                                   "file_version": latest.get("version"),
                                   "file_name": candidate.name,
                                   "note": "本次服务启动后的语音记录。" if current else "历史语音记录，不代表本次摄像头或录制已启动。"}
                except (OSError, ValueError):
                    latest = {"error": "最近一次语音记录读取失败。"}
            return self.reply({"version": VERSION, "server": s.funasr.status(),
                               "latest_speech": latest,
                               "latest_speech_info": latest_info})
        if p == "/api/speech/start" and m == "POST":
            obj = self.payload()
            return self.reply(s.funasr.start(
                obj.get("lines"), start_index=obj.get("startIndex", 0),
                capture=obj.get("capture"), alignment_lines=obj.get("alignmentLines")), 201)
        match = re.fullmatch(r"/api/speech/([a-zA-Z0-9_-]{1,128})/(audio|stop)", p)
        if match and m == "POST":
            if match[2] == "stop":
                return self.reply(s.funasr.stop(match[1]))
            return self.reply(s.funasr.audio(match[1], int(q.get("seq", ["-1"])[0]), self.body(65536)))
        match = re.fullmatch(r"/api/speech/([a-zA-Z0-9_-]{1,128})/seek", p)
        if match and m == "POST":
            return self.reply(s.funasr.seek(match[1], self.payload().get("lineIndex")))
        if get and (p == "/" or re.fullmatch(r"/[a-zA-Z0-9_][-a-zA-Z0-9_.]*", p)):
            path = WEB / (p[1:] or "index.html")
            if path.suffix in MIME:
                return self.file(path, MIME[path.suffix])
        raise Problem(404, "找不到这个接口。")

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-model", action="store_true",
                        help="Load the CPU streaming model into the service user's cache, then exit")
    args = parser.parse_args()
    os.umask(0o077)
    if args.prepare_model:
        speech = make_service()
        try:
            if not speech.prepare()["ready"]:
                raise SystemExit("FunASR is not ready")
            print("FunASR model prepared.")
        finally:
            speech.close()
        return
    data = Path(os.environ.get("JSTP_DATA_DIR", "/var/lib/jstp/data"))
    if not data.is_absolute() or data.resolve().is_relative_to(WEB):
        raise SystemExit("JSTP_DATA_DIR must be an absolute directory outside web/")
    with StudioServer(data, os.environ.pop("JSTP_PROXY_KEY", "")) as server:
        print(f"JoySun Teleprompter {VERSION} serving {HOST} on loopback port {PORT}", flush=True)
        try:
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
