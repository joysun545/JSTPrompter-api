#!/usr/bin/env python3
"""Guest workspace deployment for an existing Debian/Ubuntu Nginx host."""
from __future__ import annotations

import argparse
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
HOST = "jstp.joysundigitech.com"
ORIGIN = "https://" + HOST
APP = Path("/opt/jstp")
CURRENT = APP / "current"
CONF = Path("/etc/jstp")
STATE = Path("/var/lib/jstp")
WEBROOT = Path("/var/www/jstp-acme")
UNIT = Path("/etc/systemd/system/jstp.service")
LE = Path("/etc/letsencrypt")
CERT = LE / "live" / HOST
HOOK = LE / "renewal-hooks/deploy/95-jstp"
BACKUP = CONF / "previous.json"
MARK = "# Managed by JSTPrompter-api"
OLD = [("joysundigitech.com", "/"), ("pldp.joysundigitech.com", "/"),
       ("oicp.joysundigitech.com", "/oicp/"), ("ebook.joysundigitech.com", "/ebook/")]
LEGACY = [("joytest.site", uri) for _, uri in OLD[1:]]
SITES = [Path("/etc/nginx/sites-enabled/zzzz-jstp.conf"),
         Path("/etc/nginx/conf.d/zzzz-jstp.conf")]


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def run(*args, capture=False, **kwargs):
    if capture:
        kwargs["stdout"] = sp.PIPE
    r = sp.run(list(map(str, args)), text=True, check=True, **kwargs)
    return r.stdout.strip() if capture else None


def atomic(path, data, mode=0o600):
    require(not path.is_symlink(), f"拒绝覆盖链接 {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.replace(f.name, path)


def managed(path):
    if path.is_symlink() or path.exists():
        require(not path.is_symlink() and path.is_file() and
                MARK in path.read_text()[:100], f"保留非本项目文件，停止 {path}")


def nginx_plan(dump):
    """Select the last standard HTTP include, never edit an existing site's file."""
    sections = re.split(r"(?m)^# configuration file (.+):\s*$", dump)
    files = dict(zip(sections[1::2], sections[2::2]))
    clean = lambda s: re.sub(r"(?m)#.*$", "", s)
    top = clean(next(iter(files.values()), ""))
    choices = []
    for m in re.finditer(r"(?m)^\s*include\s+([^\s;]+)\s*;", top):
        for site in SITES:
            if m[1] in (str(site.parent / "*.conf"), str(site.parent / "*")):
                choices.append(site)
    require(choices, "没有找到标准 Nginx HTTP 站点包含路径，需核对 nginx.conf。")
    site = choices[-1]
    for name, content in files.items():
        content = clean(content)
        hosts = re.findall(r"\bserver_name\s+([^;{}]+);", content)
        for names in hosts:
            if HOST in names.lower().replace('"', '').replace("'", "").split() and name != str(site):
                raise RuntimeError(f"{HOST} 已在 {name} 配置，未覆盖。")
            if any(host in names for host, _ in OLD):
                print(f"  {name}  server_name {names.strip()}")
    whole = clean(dump)
    ipv6 = set(re.findall(r"listen\s+\[::\]:(80|443)\b", whole))
    return site, ipv6


def render(ipv6, tls):
    body = (DEPLOY / "nginx.conf.in").read_text()
    if not tls:
        body = body.split("# HTTPS")[0]
    for port in ipv6:
        body = body.replace(f"#IPv6 listen [::]:{port}", f"listen [::]:{port}")
    return body


def request(host, uri, *, prepare=False):
    # Every deployment probe starts without browser credentials or cookies.
    cmd = ["curl", "-q", "--noproxy", "*", "-sS", "--connect-timeout", "5",
           "--max-time", "890" if prepare else "12", "--resolve", f"{host}:443:127.0.0.1",
           "-w", "%{http_code}", f"https://{host}{uri}"]
    if prepare:
        cmd += ["-H", "Origin: " + ORIGIN, "-H", "Content-Type: application/json", "-d", "{}"]
    output = run(*cmd, capture=True)
    return int(output[-3:]), output[:-3]


def old_routes():
    result = {}
    for host, uri in OLD + LEGACY:
        try:
            # No credentials, query parameters, or response bodies in the report.
            raw = run("curl", "-q", "--noproxy", "*", "--max-time", "12",
                      "-sS", "--resolve", f"{host}:443:127.0.0.1",
                      "-w", "\n%{http_code}|%{content_type}|%{redirect_url}",
                      f"https://{host}{uri}", capture=True, errors="replace")
            html, _, meta = raw.rpartition("\n")
            status, mime, redirect = meta.split("|", 2)
            code = int(status)
            markers = tuple(s in html for s in ("webLogin", "roleEntry", "loginModal", "joysun-v06-init"))
            signature = (code, mime.split(";")[0], redirect.split("?")[0], markers)
        except sp.CalledProcessError:
            if (host, uri) not in LEGACY:
                raise
            code = 0
            signature = (0,)
        print(f"  {host}{uri}  HTTP {code or '未响应'}")
        if (host, uri) in OLD:
            require(200 <= code < 400, f"原站点 {host} 状态异常，请先检查。")
        result[(host, uri)] = signature
    return result


def preflight():
    for cmd in ("nginx", "systemctl", "git", "curl", "tar", "runuser", "openssl",
                "certbot", "ffmpeg", "useradd"):
        require(shutil.which(cmd), f"缺少 {cmd}，见 README 依赖安装。")
    require((3, 10) <= sys.version_info[:2] <= (3, 12), "请使用 Python 3.10–3.12 运行。")
    import ensurepip, venv  # noqa: F401
    run("systemctl", "is-active", "--quiet", "nginx")
    site, ipv6 = nginx_plan(run("nginx", "-T", capture=True))
    require(site.parent.is_dir(), "站点目录不存在。")
    for path in (site, UNIT, HOOK):
        managed(path)
    require(not any(f != site and (f.exists() or f.is_symlink()) for f in SITES),
            "检测到另一个 JSTP 配置文件，请核对 include 路径。")
    if not (CONF / "owner").exists():
        for path in (APP, STATE, CONF, WEBROOT, UNIT, site, HOOK):
            require(not path.exists() and not path.is_symlink(), f"已有未托管路径 {path}")
        units = run("systemctl", "list-unit-files", "--no-legend", "--type=service", capture=True)
        require(not re.search(r"(?m)^jstp\.service\s", units),
                "已有 jstp.service，停止。")
        for lookup in (pwd.getpwnam, grp.getgrnam):
            try:
                lookup("jstp")
            except KeyError:
                continue
            raise RuntimeError("已有 jstp 用户或组，停止。")
    else:
        require((CONF / "owner").read_text().strip() == MARK, "部署标识不符。")
    require(not CURRENT.exists() or CURRENT.is_symlink(), "current 必须是版本链接。")
    if not CURRENT.exists() or sp.run(["systemctl", "is-active", "--quiet", "jstp"]).returncode:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 18765))
    entries = {item[4][0] for item in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)}
    others = {item[4][0] for h, _ in OLD for item in socket.getaddrinfo(h, 443, type=socket.SOCK_STREAM)}
    print(HOST, "DNS", sorted(entries), "配置目标", site)
    require(entries and entries <= others, "请把 jstp 解析到同一台服务器，检查 A 及 AAAA。")
    require(not any(":" in ip for ip in entries) or ipv6 == {"80", "443"},
            "已有 AAAA，但当前 Nginx 未同时监听 IPv6 80/443。")
    print("CPU", os.cpu_count(), "磁盘可用 GiB", round(shutil.disk_usage("/opt").free/2**30, 1))
    print(next((s for s in Path("/proc/meminfo").read_text().splitlines() if s.startswith("MemAvailable:")), ""))
    return site, ipv6, old_routes()


def workspace():
    for path in (APP, APP / "releases", CONF, WEBROOT):
        path.mkdir(exist_ok=True, mode=0o755)
    atomic(CONF / "owner", MARK + "\n")
    try:
        user = pwd.getpwnam("jstp")
    except KeyError:
        run("useradd", "--system", "--user-group", "--home-dir", STATE,
            "--shell", "/usr/sbin/nologin", "jstp")
        user = pwd.getpwnam("jstp")
    require(user.pw_dir == str(STATE) and user.pw_uid != 0, "系统账号与预期不符。")
    STATE.mkdir(mode=0o700, exist_ok=True)
    os.chown(STATE, user.pw_uid, user.pw_gid)
    keyfile = CONF / "secret.env"
    if not keyfile.exists():
        atomic(keyfile, "JSTP_PROXY_KEY=" + secrets.token_hex(32) + "\n")
    key = keyfile.read_text().strip().removeprefix("JSTP_PROXY_KEY=")
    require(re.fullmatch(r"[0-9a-f]{64}", key), "代理密钥文件格式异常。")
    atomic(CONF / "proxy-key.inc", f"proxy_set_header X-JSTP-Key {key};\n")


def stage():
    def git(*args):
        return run("git", "-C", ROOT, *args, capture=True)
    require(not git("status", "--porcelain"), "请从未修改的 Git 检出目录部署。")
    sha = git("rev-parse", "HEAD")
    release = APP / "releases" / sha
    if (release / ".ready").is_file():
        return release
    if release.exists():
        release.rename(release.with_name(sha + ".failed-" + secrets.token_hex(4)))
    release.mkdir(mode=0o755)
    with tempfile.TemporaryFile() as archive:
        run("git", "-C", ROOT, "archive", "--format=tar", sha, stdout=archive)
        archive.seek(0)
        run("tar", "-xf", "-", "--no-same-owner", "-C", release, stdin=archive)
    env = release / "venv"
    env.mkdir()
    shutil.chown(env, "jstp", "jstp")

    def as_app(*args):
        run("runuser", "-u", "jstp", "--", "env", "-i", "PATH=/usr/bin:/bin",
            "HOME=" + str(STATE), "LANG=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1",
            "OMP_NUM_THREADS=2", "OPENBLAS_NUM_THREADS=1", *args, cwd=release)
    as_app(sys.executable, "-m", "venv", env)
    py = env / "bin/python"
    pip = [py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--timeout", "120"]
    as_app(*pip, "--upgrade", "pip", "wheel", "setuptools<81")
    as_app(*pip, "torch==2.8.0", "torchaudio==2.8.0", "--index-url", "https://download.pytorch.org/whl/cpu")
    as_app(*pip, "-r", "requirements.txt")
    as_app(py, "-m", "pip", "check")
    as_app(py, "-c", "import torch, torchaudio; assert torch.version.cuda is None")
    as_app(py, "-m", "unittest", "discover", "-s", "tests")
    atomic(release / ".ready", sha + "\n")
    return release


def reload_nginx():
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")


def sitesafe(site, conf):
    managed(site)
    atomic(site, conf, 0o644)
    reload_nginx()


def setup_https(site, ipv6):
    check = ["openssl", "x509", "-in", CERT / "fullchain.pem", "-noout", "-checkend", "86400"]
    if not CERT.exists():
        require(not (LE / "renewal" / (HOST + ".conf")).exists(),
                "已有同名续签配置，请先核对专用证书。")
        require(not site.exists(), "现有 JSTP 站点缺少证书，保留原配置。")
        sitesafe(site, render(ipv6, False))
        run("certbot", "certonly", "--webroot", "-w", WEBROOT, "--cert-name", HOST, "-d", HOST)
    run(*check)
    require("does match" in run("openssl", "x509", "-in", CERT / "fullchain.pem",
                                 "-noout", "-checkhost", HOST, capture=True), "专用证书域名不符。")
    HOOK.parent.mkdir(exist_ok=True, parents=True)
    managed(HOOK)
    atomic(HOOK, f'#!/bin/sh\n{MARK}\n[ "$RENEWED_LINEAGE" = "{CERT}" ] || exit 0\n'
           'nginx -t && systemctl reload nginx\n', 0o755)
    sitesafe(site, render(ipv6, True))


def point(release):
    path = Path(release)
    require(path.parent == APP / "releases" and re.fullmatch("[0-9a-f]{40}", path.name)
            and (path / ".ready").is_file(), "不能切换到未通过检查的版本。")
    tmp = APP / (".next-" + secrets.token_hex(6))
    tmp.symlink_to(path)
    tmp.replace(CURRENT)


def snapshot(site):
    return {"release": str(CURRENT.resolve()) if CURRENT.is_symlink() else None,
            "site": str(site), "files": {str(p): p.read_text() if p.exists() else None
                                         for p in (UNIT, site, HOOK)}}


def restore(previous):
    site = Path(previous["site"])
    require(site in SITES, "回退目标无效。")
    for path in (UNIT, site, HOOK):
        managed(path)
    if not previous["release"]:
        if UNIT.exists():
            run("systemctl", "disable", "--now", "jstp")
        CURRENT.unlink(missing_ok=True)
    else:
        point(previous["release"])
    for path in (UNIT, site, HOOK):
        body = previous["files"][str(path)]
        if body is None:
            path.unlink(missing_ok=True)
        else:
            atomic(path, body, 0o755 if path == HOOK else 0o644)
    run("systemctl", "daemon-reload")
    if previous["release"]:
        run("systemctl", "restart", "jstp")
    reload_nginx()
    print("已恢复上次部署前的版本和站点状态，台词、录像与证书保留。")


def verify(before):
    for _ in range(25):
        try:
            status, body = request(HOST, "/api/health")
            if status == 200:
                health = json.loads(body)
                if (isinstance(health, dict) and health.get("app") == "joysun.teleprompter.server"
                        and health.get("access") == "guest"):
                    break
        except (sp.CalledProcessError, ValueError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError("未通过 HTTPS 免登录访问及工作台健康检查。")
    print("HTTPS 免登录访问通过，版本", health.get("version"))
    status, body = request(HOST, "/")
    require(status == 200 and "/studio.js" in body, "工作台首页检查失败。")
    status, body = request(HOST, "/api/videos")
    require(status == 200 and json.loads(body) == [], "未通过新访客录像隔离检查。")
    print("准备 FunASR CPU 模型，首次会下载权重，请保持连接。", flush=True)
    status, body = request(HOST, "/api/speech/prepare", prepare=True)
    require(status == 200 and json.loads(body).get("ready"), "模型加载失败，查看 journalctl -u jstp。")
    require(before == old_routes(), "其他站点返回状态发生变化。")
    print("PASS  HTTPS 免登录、主页、访客录像隔离、FunASR 加载及原站入口检查通过。")


def install(site, ipv6, before):
    require(not (CONF / "pending.json").exists(), "有未完成的部署，请先 rollback。")
    workspace()
    release = stage()
    if CURRENT.resolve() == release and site.exists() and UNIT.exists():
        print("当前已是此版本，仅进行验收。")
        verify(before)
        return
    previous = snapshot(site)
    atomic(CONF / "pending.json", json.dumps(previous))
    try:
        setup_https(site, ipv6)
        point(release)
        atomic(UNIT, (DEPLOY / "jstp.service").read_text(), 0o644)
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "jstp")
        run("systemctl", "restart", "jstp")
        verify(before)
    except BaseException:
        print("安装或验收失败，正在回退本项目。", file=sys.stderr)
        restore(previous)
        (CONF / "pending.json").unlink()
        raise
    (CONF / "pending.json").replace(BACKUP)
    print("已部署", release.name, ORIGIN)


def probe(before):
    """Optional pre-launch check. No site, certificate, active link or unit changes."""
    require(not (CONF / "pending.json").exists(), "有未完成的部署，请先 rollback。")
    require(shutil.which("systemd-run"), "本机没有 systemd-run，无法隔离试跑。")
    require(not CURRENT.exists(), "本机已有工作台，请使用 verify，避免同时加载两个模型。")
    workspace()
    release = stage()
    info = Path("/proc/meminfo").read_text()
    available = int(re.search(r"(?m)^MemAvailable:\s+(\d+)", info)[1]) // 1024
    total = int(re.search(r"(?m)^MemTotal:\s+(\d+)", info)[1]) // 1024
    cap = min(total * 60 // 100, available - 512)
    require(cap > 0, "当前内存不足以保留 512 MiB 余量，取消试跑。")
    print(f"仅试跑模型，限 1 核、{cap} MiB。首次需下载模型。", flush=True)
    run("systemd-run", "--wait", "--pipe", "--collect", "--uid=jstp", "--gid=jstp",
        "--working-directory=" + str(release), "--property=CPUQuota=100%",
        f"--property=MemoryMax={cap}M", "--property=MemorySwapMax=0", "--nice=10",
        "--property=NoNewPrivileges=yes", "--property=RuntimeMaxSec=1200",
        "--setenv=HOME=/var/lib/jstp", "--setenv=MODELSCOPE_CACHE=/var/lib/jstp/models",
        "--setenv=XDG_CACHE_HOME=/var/lib/jstp/cache", "--setenv=OMP_NUM_THREADS=2",
        "--setenv=MKL_NUM_THREADS=2", "--setenv=OPENBLAS_NUM_THREADS=1",
        release / "venv/bin/python", "-B", "-m", "deploy.probe")
    require(before == old_routes(), "原站入口响应发生变化，请先核查服务器。")
    print("PASS  模型试跑完成，原站入口检查通过，提词器网站尚未开放。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "probe", "install", "verify", "rollback"))
    args = parser.parse_args()
    require(os.geteuid() == 0, "请在服务器上使用 root 运行。")
    os.umask(0o022)
    with open("/run/lock/jstp-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "rollback":
            pending = CONF / "pending.json"
            source = pending if pending.exists() else BACKUP
            require(source.is_file(), "没有可回退的部署。")
            restore(json.loads(source.read_text()))
            source.unlink()
            return
        plan = preflight()
        if args.action == "install":
            install(*plan)
        elif args.action == "probe":
            probe(plan[-1])
        elif args.action == "verify":
            verify(plan[-1])
        else:
            print("PASS  部署预检完成，未切换站点。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, sp.CalledProcessError, ImportError, ValueError) as exc:
        sys.exit(f"ERROR  {exc}")
