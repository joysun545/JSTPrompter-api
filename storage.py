"""Script library and incremental recording storage for one workspace."""
import hashlib
import os
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def clean_text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Problem(400, f"文本不能为空，长度上限为 {limit}。")
    return value.strip()


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Problem(400, "参数超出允许范围。")
    return value


def uid():
    return uuid.uuid4().hex


def now():
    return int(time.time() * 1000)


class Store:
    def __init__(self, directory, example, *, seed=None):
        self.root = Path(directory)
        self.videos = self.root / "videos"
        self.videos.mkdir(parents=True, exist_ok=True)
        self.dbfile = self.root / "studio.sqlite3"
        self.lock = threading.RLock()
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, val TEXT);
                CREATE TABLE IF NOT EXISTS scripts(id TEXT PRIMARY KEY, title TEXT, body TEXT, updated INTEGER, revision INTEGER);
                CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY, title TEXT, mime TEXT, ext TEXT,
                   width INTEGER, height INTEGER, fps INTEGER, created INTEGER, duration_ms INTEGER DEFAULT 0,
                   bytes INTEGER DEFAULT 0, count INTEGER DEFAULT 0, ready INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS chunks(video TEXT, idx INTEGER, hash TEXT, PRIMARY KEY(video,idx));
            """)
            if not db.execute("SELECT 1 FROM meta WHERE key='seeded'").fetchone():
                initial = seed or {"id": uid(), "title": "提词器试读", "body": example, "updated": now()}
                db.execute("INSERT INTO scripts VALUES (:id,:title,:body,:updated,1)", initial)
                db.execute("INSERT INTO meta VALUES ('seeded','1')")

    @contextmanager
    def db(self):
        with self.lock:
            conn = sqlite3.connect(self.dbfile, timeout=10)
            conn.row_factory = sqlite3.Row
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def scripts(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM scripts ORDER BY updated DESC, id")]

    def save_script(self, value, key=None):
        title, body = clean_text(value.get("title"), 150), clean_text(value.get("body"), 100000)
        with self.db() as db:
            if key:
                revision = integer(value.get("revision"), 1, 2**31)
                if not db.execute("UPDATE scripts SET title=?,body=?,updated=?,revision=revision+1 WHERE id=? AND revision=?",
                                  (title, body, now(), key, revision)).rowcount:
                    raise Problem(409, "稿件已由其他窗口修改或删除。请先复制当前编辑内容，再重新打开稿件。")
            else:
                key = uid()
                db.execute("INSERT INTO scripts VALUES (?,?,?,?,1)", (key, title, body, now()))
            return dict(db.execute("SELECT * FROM scripts WHERE id=?", (key,)).fetchone())

    def delete_script(self, key, revision):
        integer(revision, 1, 2**31)
        with self.db() as db:
            if not db.execute("DELETE FROM scripts WHERE id=? AND revision=?", (key,revision)).rowcount:
                raise Problem(409, "稿件已变更，请刷新台词库。")
        return {"ok": True}

    def create_take(self, value):
        title = clean_text(value.get("title"), 180)
        mime = clean_text(value.get("mime"), 150).split(";")[0].strip().lower()
        if mime not in ("video/mp4", "video/webm"):
            raise Problem(400, "浏览器录制格式不支持。")
        size = [integer(value.get(k), 1, maximum) for k, maximum in (("width",8192),("height",8192),("fps",240))]
        key = uid()
        with self.db() as db:
            db.execute("INSERT INTO videos(id,title,mime,ext,width,height,fps,created) VALUES (?,?,?,?,?,?,?,?)",
                       (key, title, mime, mime.split("/")[1], *size, now()))
        return {"id": key}

    @staticmethod
    def take(db, key):
        row = db.execute("SELECT * FROM videos WHERE id=?", (key,)).fetchone()
        if not row:
            raise Problem(404, "找不到这段录像。")
        return dict(row)

    def write(self, key, index, data):
        if not data:
            raise Problem(400, "空录像片段。")
        digest = hashlib.sha256(data).hexdigest()
        with self.db() as db:
            row = self.take(db, key)
            if index < row["count"]:
                prev = db.execute("SELECT hash FROM chunks WHERE video=? AND idx=?", (key,index)).fetchone()
                if prev and prev["hash"] == digest:
                    return {"ok": True}
                raise Problem(409, "该片段已存在，内容不同。")
            if row["ready"] or index != row["count"]:
                raise Problem(409, "录像片段顺序不符。")
            if shutil.disk_usage(self.videos).free < len(data) + 1024**3:
                raise Problem(507, "服务器剩余空间不足，已停止写入，请在浏览器中下载本次录像。")
            part = self.videos / (key + ".part")
            with part.open("r+b" if part.exists() else "w+b") as f:
                f.seek(0, 2)
                if f.tell() < row["bytes"]:
                    raise Problem(409, "已有录像片段不完整。")
                f.seek(row["bytes"])
                f.write(data)
                f.truncate()
                f.flush()
                os.fsync(f.fileno())
            db.execute("INSERT INTO chunks VALUES(?,?,?)", (key, index, digest))
            db.execute("UPDATE videos SET count=count+1, bytes=bytes+? WHERE id=?", (len(data), key))
        return {"ok": True}

    def finish(self, key, value):
        count = integer(value.get("count"), 1, 2**31)
        duration = integer(value.get("duration_ms"), 0, 2**48)
        with self.db() as db:
            row = self.take(db, key)
            if count != row["count"]:
                raise Problem(409, "录像片段尚未全部写入。")
            if not row["ready"]:
                part = self.videos / (key + ".part")
                final = self.videos / (key + "." + row["ext"])
                if part.is_file():
                    with part.open("r+b") as f:
                        f.seek(0, 2)
                        if f.tell() < row["bytes"]:
                            raise Problem(409, "录像文件小于已记录的分片大小。")
                        f.truncate(row["bytes"])
                    os.replace(part, final)
                if not final.exists() or final.stat().st_size != row["bytes"]:
                    raise Problem(409, "录像文件缺失或损坏。")
                db.execute("UPDATE videos SET ready=1,duration_ms=? WHERE id=?", (duration, key))
            return self.take(db, key)

    def list_takes(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM videos WHERE ready=1 OR count>0 ORDER BY created DESC")]

    def delete_take(self, key):
        with self.db() as db:
            row = self.take(db, key)
            for suffix in (".part", "." + row["ext"]):
                (self.videos / (key + suffix)).unlink(missing_ok=True)
            db.execute("DELETE FROM chunks WHERE video=?", (key,))
            db.execute("DELETE FROM videos WHERE id=?", (key,))
        return {"ok": True}
