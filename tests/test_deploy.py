"""Run transaction checks in temporary directories, never touch a real service."""
import contextlib
import gzip
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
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
        site, listeners = d.nginx_plan(DUMP)
        self.assertEqual(site, d.SITES[0])
        self.assertEqual(listeners, {"80", "443"})
        plain = d.render(listeners, False)
        self.assertIn("listen [::]:80;", plain)
        self.assertNotIn("proxy_pass", plain)
        secure = d.render(listeners, True)
        for directive in ("auth_basic off", "include /etc/jstp/proxy-key.inc",
                          "proxy_pass http://127.0.0.1:18765", 'proxy_set_header X-JSTP-User ""',
                          "limit_conn jstp_guest_uploads 2", "limit_req zone=jstp_guest_rate",
                          'proxy_set_header Authorization ""', "listen [::]:443 ssl"):
            self.assertIn(directive, secure)
        self.assertNotIn("default_server", secure)
        self.assertNotIn("auth_basic_user_file", secure)
        self.assertNotIn("$remote_user", secure)
        self.assertNotIn("jstp_guest_rate", plain)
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

    def test_guest_probes_send_origin_but_no_credentials(self):
        with patch.object(d, "run", return_value='{"ready":true}200') as call:
            self.assertEqual(d.request(d.HOST, "/api/speech/prepare", prepare=True)[0], 200)
            self.assertIn("Origin: " + d.ORIGIN, call.call_args.args)
            self.assertNotIn("input", call.call_args.kwargs)
            for field in ("Authorization", "Cookie", "--user"):
                self.assertNotIn(field, str(call.call_args.args))

    def test_export_check_requires_valid_gzip_over_https(self):
        plain = '{"text":"' + '跟读' * 500 + '"}'
        wire = gzip.compress(plain.encode("utf-8"))
        encoding = "Content-Encoding: gzip"

        def curl(*args, **kwargs):
            self.assertIn("Accept-Encoding: gzip", args)
            Path(args[args.index("-D") + 1]).write_bytes((encoding + "\r\n").encode())
            Path(args[args.index("-o") + 1]).write_bytes(wire)
            return "200"

        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "run", side_effect=curl), \
                contextlib.redirect_stdout(io.StringIO()):
            def check():
                return d.request(d.HOST, "/api/diagnostics/latest", guest=Path(tmp))

            self.assertEqual(check(), (200, plain))
            wire = wire[:-4]
            with self.assertRaisesRegex(RuntimeError, "传输不完整"):
                check()
            encoding = "Content-Type: application/json"
            with self.assertRaisesRegex(RuntimeError, "gzip"):
                check()

    def test_verify_requires_guest_backend_and_empty_initial_video_list(self):
        health = (200, '{"app":"joysun.teleprompter.server","access":"guest","instance":"worker1"}')
        homepage = (200, '<script src="/studio.js"></script>')
        with contextlib.redirect_stdout(io.StringIO()), patch.object(d.time, "sleep"), \
                patch.object(d, "old_routes", return_value={}), patch.object(d, "request") as req, \
                patch.object(d, "check_stream") as stream, patch.object(d, "run"):
            req.side_effect = [health, homepage, (200, "[]"), (200, '{"ready":true}')]
            d.verify({})
            stream.assert_called_once_with("worker1")
            self.assertEqual([c.args[1] for c in req.call_args_list],
                             ["/api/health", "/", "/api/videos", "/api/speech/prepare"])
            req.side_effect = [health, homepage, (200, '[{"id":"unexpected"}]')]
            with self.assertRaisesRegex(RuntimeError, "隔离"):
                d.verify({})
            req.side_effect = None
            for bad in [(401, ""), (200, '{"app":"joysun.teleprompter.server"}')]:
                req.return_value = bad
                with self.assertRaisesRegex(RuntimeError, "免登录"):
                    d.verify({})

    def test_stream_check_rejects_restart_and_gateway_error(self):
        with patch.object(d, "request") as req:
            req.return_value = (200, '{"instance":"worker2"}')
            with self.assertRaisesRegex(RuntimeError, "实例"):
                d.check_stream("worker1")
            req.side_effect = [(200, '{"instance":"worker1"}'), (502, '<html>guest</html>')]
            with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
                d.check_stream("worker1")

    def test_stream_check_passes_binary_pcm_and_uses_private_cookie_jar(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "run", return_value="{}200") as cmd:
            guest = Path(tmp)
            (guest / "cookies").touch()
            d.request(d.HOST, "/api/speech/mock/audio?seq=0", guest=guest, data=bytes(range(256)))
            args = cmd.call_args.args
            self.assertIn("-b", args)
            self.assertIn("-c", args)
            self.assertIn("--data-binary", args)
            self.assertEqual((guest/"packet").read_bytes(), bytes(range(256)))

    def test_workspace_reuses_proxy_secret_and_never_changes_old_password_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, conf = root / "state", root / "etc"
            user = SimpleNamespace(pw_dir=str(state), pw_uid=1000, pw_gid=1000)
            with patch.multiple(d, APP=root / "app", CONF=conf, STATE=state, WEBROOT=root / "web"), \
                    patch.object(d.pwd, "getpwnam", return_value=user), patch.object(d.os, "chown"), \
                    patch.object(d, "run") as cmd:
                d.workspace()
                self.assertFalse((conf / "users").exists())
                key = (conf / "secret.env").read_text().strip().split("=")[1]
                self.assertRegex(key, "^[0-9a-f]{64}$")
                (conf / "users").write_text("old")
                d.workspace()
                self.assertEqual((conf / "users").read_text(), "old")
                self.assertIn(key, (conf / "proxy-key.inc").read_text())
                cmd.assert_not_called()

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
        stack.enter_context(patch.object(d, "workspace"))
        stack.enter_context(patch.object(d, "stage", return_value=self.new))
        stack.enter_context(patch.object(d, "setup_https",
            side_effect=lambda site, v6: d.sitesafe(site, d.render(v6, True))))
        self.verify = stack.enter_context(patch.object(d, "verify"))

    def test_venv_reuse_only_from_a_matching_ready_release(self):
        d.point(self.old)
        (self.old / ".ready").write_text(self.old.name)
        env = self.old / "venv"
        (env / "bin").mkdir(parents=True)
        (env / "bin/python").touch()
        (env / "pyvenv.cfg").touch()
        for release in (self.old, self.new):
            (release / "requirements.txt").write_text("asr")
        self.assertEqual(d.previous_env(self.new), env)
        (self.new / "requirements.txt").write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "依赖清单"):
            d.previous_env(self.new)

    def test_probe_does_not_switch_sites_or_install_a_service(self):
        with patch.object(d, "old_routes", return_value={}), \
                patch.object(d.shutil, "which", return_value="/usr/bin/systemd-run"), \
                patch.object(Path, "read_text", return_value="MemTotal: 4194304 kB\nMemAvailable: 2461876 kB\n"):
            d.probe({})
        d.run.assert_called_once()
        args = d.run.call_args.args
        self.assertEqual(args[0], "systemd-run")
        self.assertIn("--property=CPUQuota=100%", args)
        self.assertIn("--property=MemoryMax=1892M", args)
        self.assertIn("deploy.probe", args)
        d.setup_https.assert_not_called()
        self.assertFalse(self.site.exists() or d.CURRENT.is_symlink() or d.UNIT.exists())

    def test_failed_first_deployment_disables_only_new_site(self):
        self.verify.side_effect = RuntimeError("model not ready")
        with self.assertRaisesRegex(RuntimeError, "model not ready"):
            d.install(self.site, set(), {})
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
        d.install(self.site, set(), {})
        self.assertEqual(d.CURRENT.resolve(), self.new)
        d.restore(d.json.loads(self.backup.read_text()))
        self.assertEqual(d.CURRENT.resolve(), self.old)
        for f in self.site, d.UNIT, d.HOOK:
            self.assertEqual(f.read_text(), before)

    def test_interruption_blocks_new_install(self):
        d.point(self.new)
        (self.conf / "pending.json").touch()
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            d.install(self.site, set(), {})
        self.verify.assert_not_called()
