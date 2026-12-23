#!/usr/bin/env bash
#
# Checks the demo inside this server (app/demo): a throwaway mongod stands in for the live database, the real server
# runs against it with two workers, and a demo person comes in with a pass as Root's demo signs it. All torn down after.
# Needs mongod on PATH and this app's Python packages (PYTHON=… to say which python).
#
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB_PORT="${DEMO_CHECK_MONGO_PORT:-27451}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/demo-check.XXXXXX")"
if lsof -ti:"$DB_PORT" >/dev/null 2>&1; then echo "Port $DB_PORT is already in use. Set DEMO_CHECK_MONGO_PORT." >&2; exit 1; fi
mkdir -p "$WORK/db" "$WORK/tmp"
mongod --dbpath "$WORK/db" --port "$DB_PORT" --bind_ip 127.0.0.1 --nounixsocket --quiet >"$WORK/mongod.log" 2>&1 &
DB=$!
trap 'code=$?; kill $DB 2>/dev/null || true; wait $DB 2>/dev/null || true; rm -rf "$WORK"; exit $code' EXIT INT TERM
for _ in $(seq 1 60); do lsof -ti:"$DB_PORT" -sTCP:LISTEN >/dev/null 2>&1 && break; sleep 0.2; done
cd "$REPO"
env -i PATH="$PATH" HOME="$WORK" TMPDIR="$WORK/tmp" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$REPO" \
  MONGODB_URL="mongodb://127.0.0.1:$DB_PORT" MONGODB_DB_NAME=media_scratch "${PYTHON:-python3}" scripts/demo_check.py
