"""Guest workspaces served behind the local HTTPS reverse proxy."""
import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import threading
import time
import weakref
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
COOKIE = "__Host-jstp"


def accepts_gzip(headers):
    # An explicit gzip;q=0 overrides a wildcard, even across header lines.
    wildcard = False
    for header in headers.get_all("Accept-Encoding", []):
        for item in header.split(","):
            name, sep, params = item.lower().partition(";")
            name = name.strip()
            if name not in ("gzip", "*"):
                continue
            q = re.fullmatch(r"q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", params.strip())
            allowed = not sep or (q is not None and float(q[1]) > 0)
            if name == "gzip":
                return allowed
            wildcard = allowed
    return wildcard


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
        complete_row_active=enabled("JOYSUN_COMPLETE_ROW"),
        lexical_paint_active=enabled("JOYSUN_LEXICAL_PAINT"),
        term_cue_active=enabled("JOYSUN_TERM_CUE"),
        whole_resume_active=enabled("JOYSUN_WHOLE_RESUME"),
        continuation_active=enabled("JOYSUN_CONTINUATION"),
        partial_tail_active=enabled("JOYSUN_PARTIAL_TAIL"),
        tail_paint_active=enabled("JOYSUN_TAIL_PAINT"),
        term_boundary_active=enabled("JOYSUN_TERM_BOUNDARY"),
        term_paint_active=enabled("JOYSUN_TERM_PAINT"),
        paired_resume_active=enabled("JOYSUN_PAIRED_RESUME"),
        cue_rhythm_active=enabled("JOYSUN_CUE_RHYTHM"),
        word_guard_active=enabled("JOYSUN_WORD_GUARD"),
        numeric_recovery_active=enabled("JOYSUN_NUMERIC_RECOVERY"),
        numeric_paint_active=enabled("JOYSUN_NUMERIC_PAINT"),
    )


def phone_response(packet):
    """Keep all validation inputs. Verbose snapshots stay in the export."""
    fields = ("seq", "display_line_index", "asr_delta", "reading_progress", "reading_cursor",
              "presentation", "inference_update", "capture_time_sec", "endpoint", "final",
              "inference_ms", "inference_wait_seconds", "timing", "text_mode")
    result = {key: packet[key] for key in fields if key in packet}
    if packet.get("asr_delta"):
        trace = (packet.get("follow_recovery") or {}).get("m16") or {}
        if trace.get("reason") in {"recent_phrase_repeat","unique_reread","verified_live_anchor","unique_forward","verified_after_repeat"}:
            result["followAction"] = trace["reason"]
        result["voiceActive"] = bool((packet.get("controller") or {}).get("speech_active")
                                     and (packet.get("window_rms") or 0) >= .006)
    if (packet.get("presentation") or {}).get("action") == "grant":
        # Existing grant verifiers require the original cue, event and proof.
        for key in ("asr_events", "controller", "controller_tick", "controller_evidence_suppressed",
                    "audio_rms", "window_rms", "follow_recovery"):
            result[key] = packet[key]
    return result


class StudioServer(ThreadingHTTPServer):
    # One process owns the streaming model and in-memory recognition sequences.
    # Finish already accepted video writes during a controlled shutdown.
    daemon_threads = False
    allow_reuse_address = True

    def __init__(self, data, proxy_key, port=PORT):
        if len(proxy_key) < 32 or not proxy_key.isascii() or not proxy_key.isalnum():
            raise ValueError("JSTP_PROXY_KEY requires at least 32 ASCII letters or digits")
        self.proxy_key = proxy_key
        # Changes on each service start. Never use this public diagnostic tag
        # for authentication, session routing or guest workspace selection.
        self.instance = secrets.token_hex(8)
        self.started_at = time.time()
        self.data = Path(data)
        self._stores = weakref.WeakValueDictionary()
        self._store_lock = threading.Lock()
        self._exports = set()
        self._export_lock = threading.Lock()
        self.funasr = make_service()
        super().__init__(("127.0.0.1", port), Handler)

    def store_for(self, folder):
        # Concurrent operations in one directory must share the same write lock.
        with self._store_lock:
            store = self._stores.get(folder)
            if store is None:
                store = Store(folder, DEMO, seed=self.demo(folder))
                self._stores[folder] = store
            return store

    def demo(self, folder):
        key = hashlib.sha256(("demo/" + folder.name).encode()).hexdigest()[:32]
        return {"id": key, "title": "提词器试读", "body": DEMO,
                "updated": int(self.started_at * 1000), "revision": 1}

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
        self.send_header("X-JSTP-Instance", self.server.instance)
        if getattr(self, "issue_cookie", None):
            self.send_header("Set-Cookie", f"{COOKIE}={self.issue_cookie}; Path=/; "
                             "Max-Age=31536000; Secure; HttpOnly; SameSite=Lax")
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

    def reply(self, data, status=200, *, allow_gzip=False, retry_after=None):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        compress = allow_gzip and len(body) >= 1024 and accepts_gzip(self.headers)
        if compress:
            body = gzip.compress(body, compresslevel=6, mtime=0)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if allow_gzip:
            self.send_header("Vary", "Accept-Encoding")
        if compress:
            self.send_header("Content-Encoding", "gzip")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def check_origin(self):
        # Only the reverse proxy sees the internal key. No user login is needed.
        keys = self.headers.get_all("X-JSTP-Key", [])
        if (self.headers.get_all("Host") != [HOST]
                or self.headers.get_all("X-Forwarded-Proto") != ["https"]
                or len(keys) != 1 or not keys[0].isascii()
                or not hmac.compare_digest(keys[0], self.server.proxy_key)):
            raise Problem(403, "请通过工作台的 HTTPS 地址访问。")
        origins = self.headers.get_all("Origin", [])
        writing = self.command not in ("GET", "HEAD")
        if (origins or writing) and origins != ["https://" + HOST]:
            raise Problem(403, "请求来源无效。")
        if writing and self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            raise Problem(403, "请从当前工作台操作。")

    def guest_folder(self, bootstrap=False):
        def sign(value):
            return hmac.digest(self.server.proxy_key.encode("ascii"),
                               b"jstp-guest-v1/" + value.encode("ascii"), "sha256").hex()

        values = [item.strip().partition("=")[2]
                  for header in self.headers.get_all("Cookie", [])
                  for item in header.split(";") if item.strip().startswith(COOKIE + "=")]
        raw = values[0] if len(values) == 1 else ""
        nonce, _, signature = raw.partition(".")
        if not (re.fullmatch("[0-9a-f]{64}", nonce) and signature.isascii()
                and hmac.compare_digest(signature, sign(nonce))):
            if not bootstrap:
                return None
            nonce = secrets.token_hex(32)
            self.issue_cookie = nonce + "." + sign(nonce)
        # Never use a client-provided path or store the cookie itself on disk.
        return self.server.data / "guests" / hashlib.sha256(nonce.encode()).hexdigest()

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
        self.issue_cookie = None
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

    def export_diagnostics(self, folder):
        s = self.server
        directory = folder / "speech_diagnostics"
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
        return self.reply({"version": VERSION, "server": s.funasr.status(), "instance": s.instance,
                           "latest_speech": latest,
                           "latest_speech_info": latest_info}, allow_gzip=True)

    def route(self):
        url = urlsplit(self.path)
        p, q = unquote(url.path), parse_qs(url.query)
        s = self.server
        m = self.command
        get = m in ("GET", "HEAD")
        if p == "/api/health" and get:
            self.guest_folder(bootstrap=True)
            return self.reply({"app": IDENTITY, "version": VERSION, "access": "guest",
                               "instance": s.instance})
        if p == "/api/speech/status" and get:
            return self.reply(s.funasr.status())
        if p == "/api/speech/prepare" and m == "POST":
            return self.reply(s.funasr.prepare())
        if get and (p == "/" or re.fullmatch(r"/[a-zA-Z0-9_][-a-zA-Z0-9_.]*", p)):
            path = WEB / (p[1:] or "index.html")
            if path.suffix in MIME:
                if path.name == "index.html":
                    self.guest_folder(bootstrap=True)
                return self.file(path, MIME[path.suffix])
        if not p.startswith("/api/"):
            raise Problem(404, "找不到这个接口。")
        folder = self.guest_folder()
        if folder is None:
            if get and p == "/api/videos":
                return self.reply([])
            raise Problem(403, "请允许本站使用 Cookie 后刷新工作台。")
        # Read-only visits don't need to allocate a SQLite database.
        if p == "/api/scripts" and get and not (folder / "studio.sqlite3").exists():
            return self.reply([s.demo(folder)])
        if p == "/api/videos" and get and not (folder / "studio.sqlite3").exists():
            return self.reply([])
        if p == "/api/scripts":
            if get:
                return self.reply(s.store_for(folder).scripts())
            if m == "POST":
                return self.reply(s.store_for(folder).save_script(self.payload()), 201)
        match = re.fullmatch("/api/scripts/" + KEY, p)
        if match:
            if m == "PUT":
                return self.reply(s.store_for(folder).save_script(self.payload(), match[1]))
            if m == "DELETE":
                return self.reply(s.store_for(folder).delete_script(match[1], self.payload().get("revision")))
        if p == "/api/videos" and get:
            return self.reply(s.store_for(folder).list_takes())
        if p == "/api/recordings" and m == "POST":
            return self.reply(s.store_for(folder).create_take(self.payload()), 201)
        match = re.fullmatch("/api/recordings/" + KEY + r"/chunks/(\d{1,10})", p)
        if match and m == "PUT":
            return self.reply(s.store_for(folder).write(match[1], int(match[2]), self.body(128 * 1024 * 1024)))
        match = re.fullmatch("/api/recordings/" + KEY + "/finish", p)
        if match and m == "POST":
            return self.reply(s.store_for(folder).finish(match[1], self.payload()))
        match = re.fullmatch("/api/(?:recordings|videos)/" + KEY, p)
        if match and m == "DELETE":
            return self.reply(s.store_for(folder).delete_take(match[1]))
        match = re.fullmatch("/api/videos/" + KEY + "/file", p)
        if match and get:
            store = s.store_for(folder)
            with store.db() as db:
                row = store.take(db, match[1])
            suffix = row["ext"] if row["ready"] else "part"
            path = store.videos / (row["id"] + "." + suffix)
            return self.file(path, row["mime"], row["bytes"], row["title"] + "." + row["ext"] if "download" in q else None)
        if p == "/api/diagnostics/latest" and get:
            # Reserve just this guest through the response write. No shared lock
            # is held while reading the file, encoding it or serving a slow client.
            with s._export_lock:
                busy = folder in s._exports
                if not busy:
                    s._exports.add(folder)
            if busy:
                return self.reply({"error": "已有运行记录正在导出，请稍后重试。"}, 409, retry_after=2)
            try:
                return self.export_diagnostics(folder)
            finally:
                with s._export_lock:
                    s._exports.discard(folder)
        if p == "/api/speech/start" and m == "POST":
            obj = self.payload()
            return self.reply(s.funasr.start(
                obj.get("lines"), start_index=obj.get("startIndex", 0),
                capture=obj.get("capture"), alignment_lines=obj.get("alignmentLines"), workspace=folder), 201)
        match = re.fullmatch(r"/api/speech/([a-zA-Z0-9_-]{1,128})/(audio|stop)", p)
        if match and m == "POST":
            if match[2] == "stop":
                return self.reply(s.funasr.stop(match[1], workspace=folder))
            packet = s.funasr.audio(match[1], int(q.get("seq", ["-1"])[0]),
                                    self.body(65536), workspace=folder)
            if q.get("view") == ["m15"]:
                return self.reply(phone_response(packet), allow_gzip=True)
            return self.reply(packet)
        match = re.fullmatch(r"/api/speech/([a-zA-Z0-9_-]{1,128})/seek", p)
        if match and m == "POST":
            return self.reply(s.funasr.seek(match[1], self.payload().get("lineIndex"), workspace=folder))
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
        print(f"JoySun Teleprompter {VERSION} serving {HOST} on loopback port {PORT} instance={server.instance}", flush=True)
        try:
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
