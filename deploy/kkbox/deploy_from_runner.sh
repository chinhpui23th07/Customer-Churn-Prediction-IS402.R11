#!/usr/bin/env bash
set -euo pipefail

source_dir="${GITHUB_WORKSPACE:?Run only from GitHub Actions checkout}"
target_dir="/home/azureuser/churn"
evidence_dir="/home/azureuser/kkbox-evidence"
files=(
  src/kkbox/api.py
  src/kkbox/web/app.js src/kkbox/web/index.html src/kkbox/web/style.css
  src/kkbox/web/drift.html src/kkbox/web/drift.js src/kkbox/web/drift.css
  src/kkbox/web/favicon.svg
  src/kkbox/web/fonts/BeVietnamPro-Regular.woff src/kkbox/web/fonts/BeVietnamPro-Medium.woff
  src/kkbox/web/fonts/BeVietnamPro-SemiBold.woff src/kkbox/web/fonts/BeVietnamPro-Bold.woff
  src/kkbox/web/fonts/BricolageGrotesque.woff src/kkbox/web/fonts/JetBrainsMono.woff
  src/kkbox/web/fonts/OFL-bevietnampro.txt src/kkbox/web/fonts/OFL-bricolagegrotesque.txt
  src/kkbox/web/fonts/OFL-jetbrainsmono.txt
)
report_path=data/kkbox_processed/drift_web
reports=("$report_path/summary.json" "$report_path/evidently.html")
mkdir -p "$evidence_dir"
backup="$evidence_dir/18_before_ci_deploy_$(date -u +%Y%m%dT%H%M%SZ).tar.gz"

cd "$target_dir"

# Build from the VM's completed full run before interrupting the current site.
report_venv="$target_dir/.venv-kkbox-drift"
report_build=$(mktemp -d "$target_dir/data/kkbox_processed/.drift-build.XXXXXX")
trap 'rm -f -- "$report_build/summary.json" "$report_build/evidently.html"; rmdir -- "$report_build"' EXIT
if [[ ! -x "$report_venv/bin/python" ]]; then
  "$target_dir/.venv/bin/python" -m venv "$report_venv"
fi
"$report_venv/bin/python" -m pip install -q -r "$source_dir/requirements-kkbox-drift.txt"
DO_NOT_TRACK=1 PYTHONPATH="$source_dir" "$report_venv/bin/python" \
  "$source_dir/src/kkbox/drift_web_report.py" --require-full --output "$report_build"
report_model_version=$("$report_venv/bin/python" -c \
  'import json, sys; print(json.load(open(sys.argv[1]))["evaluation"]["model_version"])' \
  "$report_build/summary.json")

existing_files=()
new_files=()
for file in "${files[@]}" "${reports[@]}"; do
  if [[ -f "$file" ]]; then
    existing_files+=("$file")
  else
    new_files+=("$file")
  fi
done
tar -czf "$backup" "${existing_files[@]}"

restore_old() {
  tar -xzf "$backup" -C "$target_dir"
  for file in "${new_files[@]}"; do
    rm -f -- "$target_dir/$file"
  done
  sudo systemctl restart kkbox-api
  sudo systemctl start caddy
  echo "DEPLOY_ROLLED_BACK"
}

sudo systemctl stop caddy
for file in "${files[@]}"; do
  if ! install -D -m 0644 "$source_dir/$file" "$target_dir/$file"; then
    restore_old
    exit 1
  fi
done
if ! mkdir -p "$report_path" ||
   ! install -m 0644 "$report_build/summary.json" "$report_build/evidently.html" "$report_path/"; then
  restore_old
  exit 1
fi

if ! sudo systemctl restart kkbox-api; then
  restore_old
  exit 1
fi

ready=0
for _ in {1..20}; do
  if health=$(curl -fsS http://127.0.0.1:8000/health 2>/dev/null) &&
     "$report_venv/bin/python" -c 'import json, sys; status = json.loads(sys.argv[1]); sys.exit(not (status["status"] == "ready" and status["mode"] == "full" and status["model_version"] == sys.argv[2]))' "$health" "$report_model_version" &&
     curl -fsS -o /dev/null http://127.0.0.1:8000/demo/drift/data &&
     curl -fsS -o /dev/null http://127.0.0.1:8000/demo/drift/evidently; then
    ready=1
    break
  fi
  sleep 2
done
if [[ "$ready" != 1 ]]; then
  restore_old
  exit 1
fi

if ! sudo systemctl start caddy; then
  restore_old
  exit 1
fi
printf 'DEPLOYED_COMMIT=%s\n' "${GITHUB_SHA:?}"
curl -fsS http://127.0.0.1:8000/health
