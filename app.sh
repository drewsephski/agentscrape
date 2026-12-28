#!/usr/bin/env bash
# Start the operator app: ./app.sh   (PORT=4747 by default)
set -euo pipefail
cd "$(dirname "$0")"

[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q requests pillow; }

cd web
[ -d node_modules ] || npm install
# Rebuild only when something in the web source changed.
if [ ! -f dist/index.html ] || [ -n "$(find src site index.html vite.config.ts package.json -newer dist/index.html -print -quit)" ]; then
  npm run build
fi
cd ..

PORT="${PORT:-4747}"
if [ "${OPEN:-1}" = 1 ] && command -v open >/dev/null; then (sleep 1; open "http://localhost:$PORT") & fi
exec .venv/bin/python server.py --port "$PORT"
