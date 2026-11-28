#!/bin/sh
# Dockerfile.itsh must run the lock check and the dependency build (the cook
# without --no-build) in one RUN, check first, and the cook offline. As
# separate RUNs, the layer cache can keep the cook's layer while the check's is
# rebuilt or skipped; online, the cook could fetch what the check never saw.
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
# The cook must follow the check's last message, and run offline.
layout=$(printf '%s\n' "$instructions" | awk -v cook="$COOK" '
  match($0, /.*lock check:/) {
    c = index($0, cook)
    print ($1 == "RUN" && c > RLENGTH) ? (substr($0, c) ~ /--offline/ ? "ok" : "online") : "apart"
  }')

if [ "$cooks" = 1 ] && [ "$layout" = ok ]; then
  echo "ok    lock check and offline dependency build share one RUN"
else
  echo "FAIL  lock check and offline dependency build share one RUN (full cooks: $cooks, lock check RUN: ${layout:-none})"
  exit 1
fi
