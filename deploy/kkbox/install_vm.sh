#!/usr/bin/env bash
set -euo pipefail

cd /home/azureuser/churn
mkdir -p /home/azureuser/churn/data /home/azureuser/churn/mlruns

if ! command -v caddy >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y caddy
fi

sudo install -d -m 0755 /var/log/caddy
if id -u caddy >/dev/null 2>&1; then
    sudo chown caddy:caddy /var/log/caddy
fi

# Provision both demo key (KKBOX_API_KEY) and admin reload key (KKBOX_ADMIN_API_KEY).
# Never print keys to stdout and never rotate existing keys on re-run.
sudo install -d -m 0700 /etc/kkbox
if ! sudo test -s /etc/kkbox/api.env; then
    api_key="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')"
    admin_key="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')"
    sudo install -m 0600 /dev/null /etc/kkbox/api.env
    printf 'KKBOX_API_KEY=%s\nKKBOX_ADMIN_API_KEY=%s\n' "$api_key" "$admin_key" | sudo tee /etc/kkbox/api.env >/dev/null
    unset api_key admin_key
elif ! sudo grep -q '^KKBOX_ADMIN_API_KEY=' /etc/kkbox/api.env; then
    if [[ -n "$(sudo tail -c 1 /etc/kkbox/api.env)" ]]; then
        printf '\n' | sudo tee -a /etc/kkbox/api.env >/dev/null
    fi
    admin_key="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')"
    printf 'KKBOX_ADMIN_API_KEY=%s\n' "$admin_key" | sudo tee -a /etc/kkbox/api.env >/dev/null
    unset admin_key
fi

sudo install -m 0644 deploy/kkbox/kkbox-api.service /etc/systemd/system/kkbox-api.service
sudo install -m 0644 deploy/kkbox/Caddyfile /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable kkbox-api
sudo systemctl restart kkbox-api
sudo systemctl enable --now caddy
sudo systemctl reload caddy

ready=0
for _ in {1..25}; do
    if .venv/bin/python - <<'PY' 2>/dev/null
import json
import urllib.request

with urllib.request.urlopen("http://127.0.0.1:8000/ready", timeout=5) as response:
    assert response.status == 200
    payload = json.load(response)
assert payload.get("status") == "ready"
PY
    then
        ready=1
        break
    fi
    sleep 2
done
if [[ "$ready" != "1" ]]; then
    echo "kkbox-api did not become ready at http://127.0.0.1:8000/ready" >&2
    sudo journalctl -u kkbox-api -n 30 --no-pager >&2 || true
    exit 1
fi

echo 'Installed kkbox-api and Caddy. Demo key (KKBOX_API_KEY) and reload key (KKBOX_ADMIN_API_KEY) are stored in /etc/kkbox/api.env.'
