#!/bin/sh
# Run the same gate the CI template runs, on this machine, and record it.
# Usage: ci/run-local.sh <release-dir>
set -e
DIR="$1"
DIGEST=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1] + '/release.json'))['digest'])" "$DIR")
exec uv run --project "$(dirname "$0")/.." python -m evalgo.cli check "$DIR" --candidate "$DIGEST" --record "local gate run (ci/run-local.sh)"
