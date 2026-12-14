#!/usr/bin/env bash
# Run separately. Never replace an existing Nginx or Certbot installation.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo '请在服务器上以 root 运行。'; exit 1; }
command -v nginx >/dev/null
nginx -t
systemctl is-active --quiet nginx
python3 -c 'import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,12) else "请核对 Python 版本，本版适配 3.10 至 3.12。")'
missing=()
for pkg in python3-venv python3-dev build-essential libsndfile1 libgomp1 ca-certificates; do
    if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -qx 'install ok installed'; then
        missing+=("$pkg")
    fi
done
command -v htpasswd >/dev/null || missing+=(apache2-utils)
for cmd in curl openssl certbot ffmpeg; do
    command -v "$cmd" >/dev/null || missing+=("$cmd")
done
if (( ${#missing[@]} )); then
    echo "本机缺少 ${missing[*]}"
    apt-get update
    apt-get install --no-install-recommends --no-remove "${missing[@]}"
fi
echo '基础依赖就绪。'
