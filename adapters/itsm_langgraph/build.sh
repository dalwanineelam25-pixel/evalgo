#!/bin/sh
# Build the lab ITSM agent image from a git ref (run inside the VM).
# Usage: build.sh [ref] [mutant]   default ref: baseline-v2/itsm-python-langgraph
#   ref: the frozen baseline tag (image :baseline), or another ref such as the
#   team's integration branch (image :candidate, the version under test).
#   mutant: a file name in mutants/ (without .patch), applied to the archived
#   source only; the lab repo is never changed. Image: itsm-agent:<sha>-<mutant>
set -e
TAG="${1:-baseline-v2/itsm-python-langgraph}"
case "$TAG" in baseline*) NAME=baseline ;; *) NAME=candidate ;; esac
MUTANT="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CTX="$(mktemp -d)"
trap 'rm -rf "$CTX"' EXIT
SHA="$(git -C /lab rev-parse "$TAG^{commit}")"
mkdir "$CTX/agent"
git -C /lab archive "$SHA" agents/itsm-python-langgraph | tar -x -C "$CTX/agent" --strip-components=2
cp "$HERE/Dockerfile" "$CTX/"
if [ -n "$MUTANT" ]; then
  patch -s -d "$CTX/agent" -p1 < "$HERE/mutants/$MUTANT.patch"
  docker build -q -t "evalgo-spike/itsm-agent:${SHA}-${MUTANT}" --label "evalgo.agent.commit=${SHA}" \
    --label "evalgo.mutant=${MUTANT}" "$CTX"
  docker tag "evalgo-spike/itsm-agent:${SHA}-${MUTANT}" "evalgo-spike/itsm-agent:mutant-${MUTANT}"
  echo "built evalgo-spike/itsm-agent:${SHA}-${MUTANT}"
else
  docker build -q -t "evalgo-spike/itsm-agent:${SHA}" --label "evalgo.agent.commit=${SHA}" \
    --label "evalgo.agent.ref=${TAG}" "$CTX"
  docker tag "evalgo-spike/itsm-agent:${SHA}" "evalgo-spike/itsm-agent:${NAME}"
  echo "built evalgo-spike/itsm-agent:${SHA}"
fi
