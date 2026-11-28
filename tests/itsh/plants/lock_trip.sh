#!/bin/sh
# Builds Dockerfile.itsh up to the dependency build with one third-party entry
# of the locked Cargo.lock changed, and expects the lock check to stop it.
# Only the copy the check compares against is edited: an edited Cargo.lock in
# the tree would reach cargo-chef's recipe, and cargo would refuse its checksum
# before the check runs.
#
# usage: lock_trip.sh, with DOCKER naming the docker command if not `docker`
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
DOCKER=${DOCKER:-docker}
cd "$ROOT" || exit 1
# Inside the build context, so that a remote daemon receives it too.
trip=$(mktemp Dockerfile.trip.XXXXXX)
trap 'rm -f "$trip"' EXIT

# Insert the edit after the lock is copied in, and stop after the RUN that
# holds the check, so that a check that lets the edit through ends the build
# at the cook instead of building the server.
awk '
  { print }
  $0 == "COPY Cargo.lock /tmp/real.lock" {
    print "RUN awk '\''!done && /^checksum = / { $0 = \"checksum = \\\"0000000000000000000000000000000000000000000000000000000000000000\\\"\"; done = 1 } { print }'\'' /tmp/real.lock > /tmp/edited.lock && mv /tmp/edited.lock /tmp/real.lock"
    edited = 1
  }
  edited && /lock check:/ { check = 1 }
  check && !/\\$/ { exit }
' Dockerfile.itsh > "$trip"
if ! grep -q '^RUN awk' "$trip" || ! grep -q 'lock check:' "$trip"; then
  echo "FAIL  trip build (could not plant the edit in Dockerfile.itsh)"; exit 1
fi

out=$($DOCKER build --progress=plain -f "$trip" --target builder . 2>&1); rc=$?
if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -qF 'lock check: cargo chef cook resolves third-party packages other than'; then
  echo "ok    changed lock entry stops the build (exit $rc)"
else
  echo "FAIL  changed lock entry stops the build (exit $rc)"; printf '%s\n' "$out" | tail -15
  exit 1
fi
