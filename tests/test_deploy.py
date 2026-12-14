"""Run transaction checks in temporary directories, never touch a real service."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import jstp as d


DUMP = """# configuration file /etc/nginx/nginx.conf:
user www-data;
http {
  include /etc/nginx/conf.d/*.conf;
  include /etc/nginx/sites-enabled/*;
}
# configuration file /etc/nginx/sites-enabled/old:
server {
   listen 443 ssl;
   listen [::]:443 ssl;
   listen [::]:80;
   server_name old.example;
}
"""


class Plan(unittest.TestCase):
    def test_archive_and_extract_real_git_revision(self):
        # Exercise binary stdout redirection. Stub only OS account and pip commands.
        with tempfile.TemporaryDirectory() as tmp:
            repo, app = Path(tmp) / "repo", Path(tmp) / "app"
            repo.mkdir()
            (app / "releases").mkdir(parents=True)
            payload = "验收归档\n".encode() + bytes(range(256))
            (repo / "test.bin").write_bytes(payload)
            git = ("git", "-C", repo, "-c", "core.hooksPath=/dev/null",
                   "-c", "user.name=Test", "-c", "user.email=test@example.invalid")
            d.run(*git, "init", "-q")
            d.run(*git, "add", "test.bin")
            d.run(*git, "commit", "--no-gpg-sign", "-qm", "test")
            real_run = d.run

            def local(*args, **kwargs):
                if args[0] != "runuser":
                    return real_run(*args, **kwargs)

            with patch.multiple(d, APP=app, ROOT=repo, run=local), patch.object(d.shutil, "chown"):
                release = d.stage()
                self.assertEqual((release / "test.bin").read_bytes(), payload)
                self.assertEqual(d.stage(), release)
                (repo / "test.bin").write_bytes(b"dirty")
                with self.assertRaises(RuntimeError):
                    d.stage()

    def test_standard_sites_and_conflicts(self):
        site, user, group, listeners = d.nginx_plan(DUMP)
        self.assertEqual(site, d.SITES[0])
        self.assertEqual((user, group, listeners), ("www-data", None, {"80", "443"}))
        plain = d.render(listeners, False)
        self.assertIn("listen [::]:80;", plain)
        self.assertNotIn("proxy_pass", plain)
        secure = d.render(listeners, True)
        for directive in ("auth_basic_user_file /etc/jstp/users", "include /etc/jstp/proxy-key.inc",
                          "proxy_pass http://127.0.0.1:18765", "X-JSTP-User $remote_user",
                          'proxy_set_header Authorization ""', "listen [::]:443 ssl"):
            self.assertIn(directive, secure)
        self.assertNotIn("default_server", secure)
        for bad in (DUMP.replace("old.example", d.HOST), DUMP.replace("include ", "# include ")):
            with self.assertRaises(RuntimeError):
                d.nginx_plan(bad)

    def test_never_replace_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "other"
            existing.write_text("untouched")
            with self.assertRaises(RuntimeError):
                d.sitesafe(existing, "new")
            self.assertEqual(existing.read_text(), "untouched")

    def test_cookie_and_password_not_in_command(self):
        with patch.object(d, "run", return_value='{"ready":true}200') as call:
            self.assertEqual(d.request(d.HOST, "/api/speech/prepare", "testpassword", True)[0], 200)
            self.assertIn("Authorization: Basic ", call.call_args.kwargs["input"])
            self.assertNotIn("Authorization:", str(call.call_args.args))
            self.assertNotIn("testpassword", str(call.call_args.args))

    def test_check_other_hosts_even_if_status_is_identical(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(d, "OLD", [("old.example", "/")]), patch.object(d, "LEGACY", []), \
                patch.object(d, "run", side_effect=["webLogin\n200|text/html|", "other\n200|text/html|"]):
            self.assertNotEqual(d.old_routes(), d.old_routes())


class Transaction(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.site = root / "site"
        self.conf = root / "etc"
        self.conf.mkdir()
        self.backup = self.conf / "previous.json"
        self.app = root / "app"
        self.old = self.app / "releases" / ("a"*40)
        self.new = self.app / "releases" / ("b"*40)
        for f in self.old, self.new:
            f.mkdir(parents=True)
            (f / ".ready").touch()
        stack.enter_context(patch.multiple(d, CONF=self.conf, APP=self.app, BACKUP=self.backup,
            CURRENT=self.app / "current", HOOK=root / "hook", UNIT=root / "unit", SITES=[self.site]))
        stack.enter_context(patch.object(d, "run"))
        stack.enter_context(patch.object(d, "workspace", return_value="demo"))
        stack.enter_context(patch.object(d, "stage", return_value=self.new))
        stack.enter_context(patch.object(d, "setup_https",
            side_effect=lambda site, v6: d.sitesafe(site, d.render(v6, True))))
        self.verify = stack.enter_context(patch.object(d, "verify"))

    def test_failed_first_deployment_disables_only_new_site(self):
        self.verify.side_effect = RuntimeError("model not ready")
        with self.assertRaisesRegex(RuntimeError, "model not ready"):
            d.install(self.site, 0, set(), {})
        self.assertFalse(d.CURRENT.is_symlink())
        self.assertFalse(self.site.exists())
        self.assertFalse(d.UNIT.exists())
        self.assertFalse(self.backup.exists())
        self.assertFalse((self.conf / "pending.json").exists())

    def test_upgrade_then_rollback_restores_unit_config_and_code(self):
        d.point(self.old)
        before = d.MARK + "\nold"
        for f in self.site, d.UNIT, d.HOOK:
            f.write_text(before)
        d.install(self.site, 0, set(), {})
        self.assertEqual(d.CURRENT.resolve(), self.new)
        d.restore(d.json.loads(self.backup.read_text()))
        self.assertEqual(d.CURRENT.resolve(), self.old)
        for f in self.site, d.UNIT, d.HOOK:
            self.assertEqual(f.read_text(), before)

    def test_interruption_blocks_new_install(self):
        d.point(self.new)
        (self.conf / "pending.json").touch()
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            d.install(self.site, 0, set(), {})
        self.verify.assert_not_called()
