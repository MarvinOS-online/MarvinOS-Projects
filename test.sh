#!/usr/bin/env bash
# Run the default test suite. Needs no GPU, network, or File API.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/tests"
export PYTHONDONTWRITEBYTECODE=1
if [ $# -gt 0 ]; then exec python3 -m unittest "$@"; fi
exec python3 -m unittest discover -s . -p 'test_*.py'
