#!/bin/sh
# Build the lab Knowledge agent image from a git ref (run inside the VM).
# Usage: build.sh [ref] [mutant]   default ref: baseline-v2/knowledge-javascript
#   ref: the frozen baseline tag (image :baseline), or another ref such as the team's
#   integration branch (image :candidate, the version under test). The lab repo is never changed.
set -e
TAG="${1:-baseline-v2/knowledge-javascript}"
case "$TAG" in baseline*) KIND=baseline ;; *) KIND=candidate ;; esac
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
  docker build -q -t "$NAME:${SHA}" --label "evalgo.agent.commit=${SHA}" --label "evalgo.agent.ref=${TAG}" "$CTX"
  docker tag "$NAME:${SHA}" "$NAME:${KIND}"
fi
echo "built $NAME (${SHA})"
