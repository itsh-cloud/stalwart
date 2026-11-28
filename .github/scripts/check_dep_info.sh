#!/bin/sh
# Fail if the binary was built from a file that carries the SEL-only license
# header. check_sel_gating.py infers module chains from the directory layout,
# so it cannot see a file pulled in by include!() or #[path]. The dep-info file
# cargo writes next to the binary lists every file rustc read and every input a
# build script declared with rerun-if-changed.
#
# usage: check_dep_info.sh <dep-info file>
set -eu

deps=${1:?usage: check_dep_info.sh <dep-info file>}

# Any comment style, trailing whitespace and CRLF endings.
SEL_ONLY='^[[:space:]]*(\*|#|//)?[[:space:]]*SPDX-License-Identifier:[[:space:]]*LicenseRef-SEL[[:space:]]*$'
# Snippets inside dual-licensed files carry the SEL line too, so a file counts
# as SEL-only only without the dual header, as in check_sel_gating.py.
DUAL='AGPL-3.0-only OR LicenseRef-SEL'

if [ ! -s "$deps" ]; then echo "dep-info $deps is missing or empty" >&2; exit 1; fi
inputs=$(sed -e 's/^[^:]*:[[:space:]]*//' "$deps" | tr ' ' '\n' | sed -e '/^$/d')
if [ -z "$inputs" ]; then echo "dep-info $deps lists no inputs" >&2; exit 1; fi

found=""
count=0
for input in $inputs; do
    if [ ! -f "$input" ]; then echo "dep-info lists a path that is not a file: $input" >&2; exit 1; fi
    count=$((count + 1))
    if grep -qE "$SEL_ONLY" "$input" && ! grep -qF "$DUAL" "$input"; then
        echo "SEL-only input compiled into the image: $input" >&2
        found=1
    fi
done
if [ -n "$found" ]; then exit 1; fi
echo "dep-info: $count inputs, none SEL-only"
