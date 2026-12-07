#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then python3 -m venv .venv; fi
.venv/bin/python scripts/setup_local.py
.venv/bin/python scripts/install_if_needed.py
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
