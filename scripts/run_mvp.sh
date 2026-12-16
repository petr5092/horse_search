#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then
    echo 'First create .venv, install requirements and run .venv/bin/python scripts/setup_mvp.py' >&2
    exit 1
fi
exec .venv/bin/python - "$@" <<'PY'
import argparse
import os
import sys
from dotenv import dotenv_values
from scripts.setup_mvp import select_profile, load_isolated_profile
parser = argparse.ArgumentParser()
parser.add_argument('--isolated-local', action='store_true')
args = parser.parse_args()
if args.isolated_local:
    select_profile(True)
    load_isolated_profile()
else:
    os.environ['HORSE_ENV_FILE'] = os.path.abspath('.env.mvp')
# Explicit profile wins over environment leftovers from a different local stand.
    if not os.path.isfile('.env.mvp'):
        raise SystemExit('Run scripts/setup_mvp.py first')
    os.environ.update({key: value for key, value in dotenv_values('.env.mvp').items() if value is not None})
if os.environ.get('MVP_ENABLED') != 'true':
    raise SystemExit('MVP_ENABLED=true is required in .env.mvp')
os.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8011' if args.isolated_local else '8000'])
PY
