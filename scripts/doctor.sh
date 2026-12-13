#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/factory ]]; then
    echo "FAIL factory is missing. Run scripts/bootstrap.sh first." >&2
    exit 1
fi
exec .venv/bin/factory doctor "$@"
