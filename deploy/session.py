"""Local-only synthetic account for the operator's HTTPS deployment checks."""
from pathlib import Path
import os
import secrets
import shutil
import sys


def probe_session(data, auth, reader, writer):
    # No caller-provided account, token or workspace. The parent controls lifetime
    # with a pipe, so an abrupt disconnect also invalidates the probe session.
    account = secrets.token_hex(32)
    folder = data / "users" / account
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        token = auth.issue_session(data, account, lifetime=1200)
        try:
            print(token, file=writer, flush=True)
            reader.read(1)
        finally:
            auth.revoke_session(data, token)
    finally:
        shutil.rmtree(folder)


if __name__ == "__main__":
    import jstp_auth

    if sys.stdin.isatty() or sys.stdout.isatty():
        raise SystemExit("仅供部署检查通过进程管道使用。")
    os.umask(0o077)
    probe_session(Path("/var/lib/jstp/data"), jstp_auth, sys.stdin, sys.stdout)
