"""Core data regressions. Uses a new temporary directory on every run."""
import tempfile
import unittest
from unittest.mock import patch

from storage import Store, Problem


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Store(self.folder.name, "第一句。第二句。")

    def test_changes_survive_restart_and_keep_deleted_seed_deleted(self):
        initial, = self.store.scripts()
        updated = self.store.save_script({"title":"改名","body":"新稿","revision":1}, initial["id"])
        with self.assertRaises(Problem):
            self.store.save_script(initial, initial["id"])
        reopened = Store(self.folder.name, "初始示范")
        self.assertEqual(reopened.scripts(), [updated])
        reopened.delete_script(updated["id"], updated["revision"])
        self.assertEqual(Store(self.folder.name,"初始示范").scripts(), [])

    def test_chunk_retry_commit_and_recovery(self):
        take = self.store.create_take({"title":"试拍","mime":"video/webm;codecs=vp8,opus",
                                      "width":1080,"height":1920,"fps":30})["id"]
        self.store.write(take, 0, b"first")
        with patch("storage.shutil.disk_usage") as usage:
            usage.return_value.free = 1024**3
            self.store.write(take, 0, b"first")
            with self.assertRaises(Problem) as full:
                self.store.write(take, 1, b"second")
            self.assertEqual(full.exception.status, 507)
            self.assertEqual(self.store.list_takes()[0]["bytes"], 5)
        self.store.write(take, 0, b"first")
        with self.assertRaises(Problem):
            self.store.write(take, 0, b"different")
        with self.assertRaises(Problem):
            self.store.write(take, 2, b"ahead")
        # Simulate a crash after the media write but before the SQLite commit.
        with (self.store.videos / (take+".part")).open("ab") as part:
            part.write(b"uncommitted")
        self.store = Store(self.folder.name, "初始示范")
        self.store.write(take, 1, b"last")
        meta = {"count":2, "duration_ms":1670}
        committed = self.store.finish(take, meta)
        self.assertEqual(self.store.finish(take, meta), committed)
        self.assertEqual(committed["ready"], 1)
        self.assertEqual(committed["bytes"],9)
        self.assertEqual((self.store.videos / (take+".webm")).read_bytes(), b"firstlast")
        self.store.delete_take(take)
        self.assertEqual(self.store.list_takes(), [])
