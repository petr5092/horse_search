#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python || ! -f .env.mvp ]]; then
    echo 'First create .venv, install requirements and run .venv/bin/python scripts/setup_mvp.py' >&2
    exit 1
fi
export HORSE_ENV_FILE="$ROOT/.env.mvp"
exec .venv/bin/python - <<'PY'
import os
import sys
from dotenv import dotenv_values
# Explicit profile wins over environment leftovers from a different local stand.
os.environ.update({key: value for key, value in dotenv_values('.env.mvp').items() if value is not None})
if os.environ.get('MVP_ENABLED') != 'true':
    raise SystemExit('MVP_ENABLED=true is required in .env.mvp')
os.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'])
PY
