#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")/.."
if ! command -v uv >/dev/null 2>&1; then
    echo "Install uv first. See https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

uv sync --locked
.venv/bin/factory init "$@"
echo 'From the checkout, run source .venv/bin/activate and then factory doctor.'
