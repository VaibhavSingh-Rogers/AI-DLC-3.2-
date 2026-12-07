#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/frontend"
node scripts/install-if-needed.cjs
exec npm start
