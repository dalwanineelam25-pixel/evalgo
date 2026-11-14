#!/bin/sh
# Build the lab Knowledge agent image from a baseline tag (run inside the VM).
# Usage: build.sh [tag] [mutant]
set -e
TAG="${1:-baseline-v2/knowledge-javascript}"
MUTANT="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CTX="$(mktemp -d)"
trap 'rm -rf "$CTX"' EXIT
SHA="$(git -C /lab rev-parse "$TAG^{commit}")"
mkdir "$CTX/agent"
git -C /lab archive "$SHA" agents/knowledge-javascript | tar -x -C "$CTX/agent" --strip-components=2
cp "$HERE/Dockerfile" "$CTX/"
NAME=evalgo-spike/knowledge-agent
if [ -n "$MUTANT" ]; then
  patch -s -d "$CTX/agent" -p1 < "$HERE/mutants/$MUTANT.patch"
  docker build -q -t "$NAME:${SHA}-${MUTANT}" --label "evalgo.agent.commit=${SHA}" --label "evalgo.mutant=${MUTANT}" "$CTX"
  docker tag "$NAME:${SHA}-${MUTANT}" "$NAME:mutant-${MUTANT}"
else
  docker build -q -t "$NAME:${SHA}" --label "evalgo.agent.commit=${SHA}" "$CTX"
  docker tag "$NAME:${SHA}" "$NAME:baseline"
fi
echo "built $NAME (${SHA})"
