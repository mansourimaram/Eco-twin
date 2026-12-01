#!/usr/bin/env bash
# One command: venv -> pinned requirements -> doctor -> tests -> live demo.   ./run_all.sh [--no-demo]
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
[ -d .venv ] || { echo "== creating .venv"; "$PY" -m venv .venv; }
# shellcheck disable=SC1091
source .venv/bin/activate
echo "== installing pinned requirements"
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements-dev.txt
echo "== preflight check"; python doctor.py
echo "== unit tests"; python -m pytest -q
if [ "${1:-}" = "--no-demo" ]; then echo "== done (demo skipped)"; exit 0; fi
echo "== launching the demo (Ctrl+C to stop)"; python start_demo.py
