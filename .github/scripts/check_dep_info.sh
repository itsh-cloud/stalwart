#!/bin/sh
# Fail if the binary was built from a file licensed under LicenseRef-SEL only.
# check_sel_gating.py infers module chains from the directory layout, so it
# cannot see a file pulled in by include!() or #[path]. The dep-info file cargo
# writes next to the binary lists every file rustc read and every input a build
# script declared with rerun-if-changed.
#
# usage: check_dep_info.sh <dep-info file>
set -eu

deps=${1:?usage: check_dep_info.sh <dep-info file>}

# A file naming LicenseRef-SEL anywhere, in any comment style or line ending,
# is SEL-only unless it names the dual license or its first license identifier is
# the AGPL alone: snippets inside such files carry the SEL identifier too, and
# check_sel_gating.py holds those to a gate.
SEL='LicenseRef-SEL'
DUAL='AGPL-3.0-only OR LicenseRef-SEL'
AGPL=' * SPDX-License-Identifier: AGPL-3.0-only'

die() { echo "$*" >&2; exit 1; }

[ -s "$deps" ] || die "dep-info $deps is missing or empty"
inputs=$(sed -e 's/^[^:]*:[[:space:]]*//' "$deps" | tr ' ' '\n' | sed -e '/^$/d')
[ -n "$inputs" ] || die "dep-info $deps lists no inputs"

found=""
count=0
set -f
for input in $inputs; do
    [ -f "$input" ] || die "dep-info lists a path that is not a file: $input"
    count=$((count + 1))
    if grep -qF "$SEL" "$input" && ! grep -qF "$DUAL" "$input" &&
        [ "$(grep -m1 -F 'SPDX-License-Identifier:' "$input")" != "$AGPL" ]; then
        echo "SEL-only input compiled into the image: $input" >&2
        found=1
    fi
done
[ -z "$found" ] || exit 1
echo "dep-info: $count inputs, none SEL-only"
