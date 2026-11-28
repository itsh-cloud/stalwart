#!/bin/sh
# Dockerfile.itsh must run the lock check and the dependency build (the cook
# without --no-build) in one RUN, check first. As separate RUNs, the layer
# cache can keep the cook's layer while the check's is rebuilt or skipped.
#
# usage: lock_layout.sh [Dockerfile], by default Dockerfile.itsh in this tree
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
FILE=${1:-$ROOT/Dockerfile.itsh}
COOK='cargo chef cook --recipe-path'

# One line per instruction, continuation lines joined.
instructions=$(awk '
  !cont && /^[[:space:]]*#/ { next }
  { line = cont ? line " " $0 : $0 }
  /\\$/ { sub(/\\$/, "", line); cont = 1; next }
  { cont = 0; print line; line = "" }
' "$FILE")
cooks=$(printf '%s\n' "$instructions" | grep -cF -- "$COOK")
# The cook must follow the check's last message.
layout=$(printf '%s\n' "$instructions" | awk -v cook="$COOK" '
  index($0, "lock check:") {
    s = $0; last = 0
    while ((i = index(s, "lock check:")) > 0) { last += i; s = substr(s, i + 1) }
    print ($1 == "RUN" && index($0, cook) > last) ? "ok" : "apart"
  }')

if [ "$cooks" = 1 ] && [ "$layout" = ok ]; then
  echo "ok    lock check and dependency build share one RUN"
else
  echo "FAIL  lock check and dependency build share one RUN (full cooks: $cooks, lock check RUN: ${layout:-none})"
  exit 1
fi
