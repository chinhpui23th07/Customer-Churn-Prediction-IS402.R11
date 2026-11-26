#!/usr/bin/env bash
set -euo pipefail

cd /home/azureuser/churn

if ! command -v caddy >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y caddy
fi

sudo install -d -m 0700 /etc/kkbox
if ! sudo test -s /etc/kkbox/api.env; then
    api_key="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')"
    sudo install -m 0600 /dev/null /etc/kkbox/api.env
    printf 'KKBOX_API_KEY=%s\n' "$api_key" | sudo tee /etc/kkbox/api.env >/dev/null
    unset api_key
fi

sudo install -m 0644 deploy/kkbox/kkbox-api.service /etc/systemd/system/kkbox-api.service
sudo install -m 0644 deploy/kkbox/Caddyfile /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable --now kkbox-api
sudo systemctl enable --now caddy
sudo systemctl reload caddy

echo 'Installed kkbox-api and Caddy; check /health locally and via HTTPS.'
