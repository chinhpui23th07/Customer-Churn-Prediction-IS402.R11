#!/usr/bin/env bash
set -euo pipefail

source_dir="${GITHUB_WORKSPACE:?Run only from GitHub Actions checkout}"
target_dir="/home/azureuser/churn"
evidence_dir="/home/azureuser/kkbox-evidence"
python_bin="$target_dir/.venv/bin/python"
domain="${KKBOX_DOMAIN:-kkboxchurnuit26.eastasia.cloudapp.azure.com}"

mkdir -p "$evidence_dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup="$evidence_dir/18_before_ci_deploy_${stamp}.tar.gz"
service_backup="$evidence_dir/18_before_ci_service_${stamp}.bak"
caddy_backup="$evidence_dir/18_before_ci_caddyfile_${stamp}.bak"
report_path="data/kkbox_processed/drift_web"
report_venv="$target_dir/.venv-kkbox-drift"
report_build=""
report_model_version=""
had_drift_reports=0

cleanup_tmp() {
  if [[ -n "$report_build" && -d "$report_build" ]]; then
    rm -rf "$report_build"
  fi
}
trap 'cleanup_tmp' EXIT

cd "$target_dir"

# Build the drift dashboard and Evidently report before swapping live code when full artifacts exist
if [[ -f "$source_dir/src/kkbox/drift_web_report.py" && -f "$source_dir/requirements-kkbox-drift.txt" && -d "$target_dir/data/kkbox_processed" ]]; then
  report_build="$(mktemp -d "$target_dir/data/kkbox_processed/.drift-build.XXXXXX")"
  if [[ ! -x "$report_venv/bin/python" ]]; then
    "$python_bin" -m venv "$report_venv"
  fi
  "$report_venv/bin/python" -m pip install -q -r "$source_dir/requirements-kkbox-drift.txt"
  DO_NOT_TRACK=1 PYTHONPATH="$source_dir" "$report_venv/bin/python" \
    "$source_dir/src/kkbox/drift_web_report.py" --require-full --output "$report_build"
  report_model_version="$("$report_venv/bin/python" -c \
    'import json, sys; print(json.load(open(sys.argv[1]))["evaluation"]["model_version"])' \
    "$report_build/summary.json")"
fi

backup_targets=(src/kkbox)
if [[ -d "$report_path" ]]; then
  had_drift_reports=1
  backup_targets+=("$report_path")
fi
tar --exclude='__pycache__' --exclude='*.pyc' -czf "$backup" "${backup_targets[@]}"

ROLLING_BACK=0
SYNCED_SERVICE=0
SYNCED_CADDY=0
stage_dir="$target_dir/src/.kkbox.new"
old_dir="$target_dir/src/.kkbox.old"

restore_old() {
  if [[ "$ROLLING_BACK" == "1" ]]; then
    return
  fi
  ROLLING_BACK=1
  trap - ERR
  echo "DEPLOY_FAILED_ROLLING_BACK" >&2
  rm -rf "$stage_dir" "$old_dir" "$target_dir/src/kkbox"
  if [[ "$had_drift_reports" == "0" ]]; then
    rm -rf "$target_dir/$report_path"
  fi
  tar -xzf "$backup" -C "$target_dir"
  if [[ "$SYNCED_SERVICE" == "1" && -f "$service_backup" ]]; then
    sudo -n install -m 0644 "$service_backup" /etc/systemd/system/kkbox-api.service || true
    sudo -n systemctl daemon-reload || true
  fi
  if [[ "$SYNCED_CADDY" == "1" && -f "$caddy_backup" ]]; then
    sudo -n install -m 0644 "$caddy_backup" /etc/caddy/Caddyfile || true
    sudo -n systemctl reload caddy || true
  fi
  sudo -n systemctl restart kkbox-api || true
  echo "DEPLOY_ROLLED_BACK"
}
trap 'restore_old' ERR

check_ready_json() {
  local url="$1"
  local expected_mode="${2:-}"
  local expected_model_version="${3:-}"
  "$python_bin" - "$url" "$expected_mode" "$expected_model_version" <<'PY'
import json
import sys
import urllib.request

url, expected_mode, expected_model_version = sys.argv[1], sys.argv[2], sys.argv[3]
with urllib.request.urlopen(url, timeout=10) as response:
    if response.status != 200:
        raise SystemExit(1)
    payload = json.load(response)
if payload.get("status") != "ready":
    raise SystemExit(1)
if expected_mode and payload.get("mode") != expected_mode:
    raise SystemExit(1)
if expected_model_version and str(payload.get("model_version")) != expected_model_version:
    raise SystemExit(1)
PY
}

sync_systemd_if_permitted() {
  local src_unit="$source_dir/deploy/kkbox/kkbox-api.service"
  local dst_unit="/etc/systemd/system/kkbox-api.service"
  if [[ ! -f "$src_unit" ]] || cmp -s "$src_unit" "$dst_unit" 2>/dev/null; then
    return 0
  fi
  if [[ -f "$dst_unit" ]]; then
    cp "$dst_unit" "$service_backup" 2>/dev/null || sudo -n cp "$dst_unit" "$service_backup" 2>/dev/null || true
  fi
  if sudo -n install -m 0644 "$src_unit" "$dst_unit" 2>/dev/null; then
    SYNCED_SERVICE=1
    if ! sudo -n systemctl daemon-reload 2>/dev/null; then
      echo "ERROR: Updated $dst_unit but daemon-reload failed; triggering rollback." >&2
      return 1
    fi
    echo "SYNCED_SYSTEMD_UNIT=$dst_unit"
  else
    echo "NOTICE: $src_unit differs from $dst_unit, but runner sudoers does not permit writing $dst_unit; run deploy/kkbox/install_vm.sh manually." >&2
  fi
}

sync_caddy_if_permitted() {
  local src_caddy="$source_dir/deploy/kkbox/Caddyfile"
  local dst_caddy="/etc/caddy/Caddyfile"
  if [[ ! -f "$src_caddy" ]] || cmp -s "$src_caddy" "$dst_caddy" 2>/dev/null; then
    return 0
  fi
  if [[ -f "$dst_caddy" ]]; then
    cp "$dst_caddy" "$caddy_backup" 2>/dev/null || sudo -n cp "$dst_caddy" "$caddy_backup" 2>/dev/null || true
  fi
  if sudo -n install -m 0644 "$src_caddy" "$dst_caddy" 2>/dev/null; then
    SYNCED_CADDY=1
    if ! sudo -n caddy validate --config "$dst_caddy"; then
      echo "ERROR: Updated Caddyfile failed validation; triggering rollback." >&2
      return 1
    fi
    if ! sudo -n systemctl reload caddy; then
      echo "ERROR: Caddy reload failed; triggering rollback." >&2
      return 1
    fi
    echo "SYNCED_CADDYFILE=$dst_caddy"
  else
    echo "NOTICE: $src_caddy differs from $dst_caddy, but runner sudoers does not permit writing $dst_caddy; run deploy/kkbox/install_vm.sh manually." >&2
  fi
}

# Stage all KKBox Python modules and static Web assets cleanly without stopping Caddy first
rm -rf "$stage_dir" "$old_dir"
mkdir -p "$stage_dir"
while IFS= read -r -d '' rel_file; do
  sub_path="${rel_file#src/kkbox/}"
  dest="$stage_dir/$sub_path"
  install -d -m 0755 "$(dirname "$dest")"
  install -m 0644 "$source_dir/$rel_file" "$dest"
done < <(
  cd "$source_dir"
  find src/kkbox -type f ! -path '*/__pycache__/*' ! -name '*.pyc' -print0
)
if [[ ! -f "$stage_dir/api.py" ]]; then
  echo "Staged src/kkbox/api.py missing; aborting swap." >&2
  false
fi
if [[ -d "$target_dir/src/kkbox" ]]; then
  mv "$target_dir/src/kkbox" "$old_dir"
fi
mv "$stage_dir" "$target_dir/src/kkbox"
rm -rf "$old_dir"
if [[ -n "$report_build" && -f "$report_build/summary.json" && -f "$report_build/evidently.html" ]]; then
  mkdir -p "$target_dir/$report_path"
  install -m 0644 "$report_build/summary.json" "$report_build/evidently.html" "$target_dir/$report_path/"
fi

sync_systemd_if_permitted
sync_caddy_if_permitted
sudo -n systemctl restart kkbox-api

expected_mode=""
if [[ -n "$report_model_version" ]]; then
  expected_mode="full"
fi

ready=0
for _ in {1..25}; do
  if check_ready_json "http://127.0.0.1:8000/ready" "$expected_mode" "$report_model_version" 2>/dev/null; then
    if [[ -z "$report_build" ]] || (
      curl -fsS -o /dev/null http://127.0.0.1:8000/demo/drift/data 2>/dev/null &&
      curl -fsS -o /dev/null http://127.0.0.1:8000/demo/drift/evidently 2>/dev/null
    ); then
      ready=1
      break
    fi
  fi
  sleep 2
done
if [[ "$ready" != "1" ]]; then
  echo "Local /ready check timed out" >&2
  false
fi

if ! check_ready_json "https://${domain}/ready" "$expected_mode" "$report_model_version"; then
  echo "Public HTTPS /ready check failed for ${domain}" >&2
  false
fi

trap - ERR
printf 'DEPLOYED_COMMIT=%s\n' "${GITHUB_SHA:?}"
curl -fsS http://127.0.0.1:8000/ready
echo
