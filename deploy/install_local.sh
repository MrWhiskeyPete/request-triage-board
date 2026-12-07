#!/usr/bin/env bash
# Install Request Triage Board on a local Linux host.
# Listens on 127.0.0.1:8770. Tailscale Serve publishes it at /triage.
set -euo pipefail

ROOT="${TRIAGE_ROOT:-$HOME/triage-v2}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

mkdir -p "$ROOT/data"
if [ "$SRC" != "$ROOT" ]; then
  # Copy the release tree without git, virtualenv, or a previous database.
  tar -C "$SRC" \
    --exclude .git \
    --exclude node_modules \
    --exclude .venv \
    --exclude __pycache__ \
    --exclude '*.db' \
    -cf - . | tar -C "$ROOT" -xf -
fi

cd "$ROOT"
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

if [ ! -f data/triage.db ] && [ -f samples/demo-requests.json ]; then
  echo "Seeding a new database from samples/demo-requests.json"
  DB_PATH="$ROOT/data/triage.db" REQUESTS_JSON="$ROOT/samples/demo-requests.json" \
    .venv/bin/python -m backend.seed
fi

mkdir -p "$HOME/.config/systemd/user"
cp "$ROOT/deploy/triage-v2.service" "$HOME/.config/systemd/user/triage-v2.service"
if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now triage-v2.service
  systemctl --user restart triage-v2.service
  echo "systemd user service triage-v2 is running"
else
  echo "systemd --user is not available; starting with nohup"
  if [ -f "$ROOT/triage.pid" ] && kill -0 "$(cat "$ROOT/triage.pid")" 2>/dev/null; then
    kill "$(cat "$ROOT/triage.pid")" || true
  fi
  nohup "$ROOT/.venv/bin/python" -m backend > "$ROOT/triage.log" 2>&1 &
  echo $! > "$ROOT/triage.pid"
fi

cat <<'EOF'

Board:    http://127.0.0.1:8770/
Health:   http://127.0.0.1:8770/api/health

Publish on Tailscale (prefix preserved; the app also serves /triage itself):

  tailscale serve --bg --set-path /triage http://127.0.0.1:8770

Then open:
  https://<tailscale-magicdns>/triage

Outlook drafts are queued only. Nothing in this service transmits mail.
EOF
