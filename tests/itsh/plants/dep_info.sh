#!/bin/sh
# Planted cases for .github/scripts/check_dep_info.sh. Each case writes a
# dep-info file listing crafted inputs and compares the check's exit status
# and output.
#
# usage: dep_info.sh [check command], by default the script in this tree
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
CHECK=${1:-sh $ROOT/.github/scripts/check_dep_info.sh}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fails=0

# $1: name, $2: expected exit (0 pass / 1 fail), $3: text the output must hold,
# $4: dep-info file
expect() {
  out=$($CHECK "$4" 2>&1); rc=$?
  [ "$rc" -ne 0 ] && rc=1
  if [ "$rc" = "$2" ] && printf '%s\n' "$out" | grep -qF -- "$3"; then
    echo "ok    $1 (exit $rc)"
  else
    echo "FAIL  $1 (exit $rc, wanted $2 with '$3')"; printf '%s\n' "$out" | tail -3
    fails=$((fails + 1))
  fi
}

# $1: dep-info file, then the inputs it lists
deps() {
  d=$1; shift
  echo "$WORK/target/stalwart: $*" > "$d"
}

SEL_BLOCK='/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: LicenseRef-SEL
 */'
mkdir -p "$WORK/src" "$WORK/target"
printf '%s\n\npub fn agpl() {}\n' '/*
 * SPDX-License-Identifier: AGPL-3.0-only
 */' > "$WORK/src/agpl.rs"
printf 'pub fn generated() {}\n' > "$WORK/src/no_header.rs"
printf '%s\n\npub fn sel() {}\n' "$SEL_BLOCK" > "$WORK/src/included.rs"
printf '%s\n\nsel_only_tokens!();\n' "$SEL_BLOCK" > "$WORK/src/included.inc"
printf '%s\n\npub fn sel() {}\n' "$SEL_BLOCK" | sed -e 's/LicenseRef-SEL$/LicenseRef-SEL  /' > "$WORK/src/trailing.rs"
printf '%s\n\npub fn sel() {}\n' "$SEL_BLOCK" | sed -e 's/$/\r/' > "$WORK/src/crlf.rs"
printf '# SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>\n# SPDX-License-Identifier: LicenseRef-SEL\n\nkey:\n  en: "value"\n' > "$WORK/src/locales.yml"
printf '// SPDX-License-Identifier: LicenseRef-SEL\n\npub fn sel() {}\n' > "$WORK/src/line_comment.rs"
printf '%s\n\n// SPDX-SnippetBegin\n// SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>\n// SPDX-License-Identifier: LicenseRef-SEL\n#[cfg(feature = "enterprise")]\npub fn sel() {}\n// SPDX-SnippetEnd\n' '/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL
 */' > "$WORK/src/dual.rs"
printf '\037\213\010\000\000\000\000\000\000\003\001\000\377SPDX\000' > "$WORK/src/data.gz"

# --- SEL-only inputs fail
deps "$WORK/include.d" "$WORK/src/agpl.rs" "$WORK/src/included.rs"
expect "SEL-only source pulled in by include!" 1 "$WORK/src/included.rs" "$WORK/include.d"
deps "$WORK/non_rs.d" "$WORK/src/agpl.rs" "$WORK/src/included.inc"
expect "SEL-only input that is not a .rs file" 1 "$WORK/src/included.inc" "$WORK/non_rs.d"
deps "$WORK/trailing.d" "$WORK/src/trailing.rs"
expect "SEL header with trailing whitespace" 1 "$WORK/src/trailing.rs" "$WORK/trailing.d"
deps "$WORK/crlf.d" "$WORK/src/crlf.rs"
expect "SEL header with CRLF line endings" 1 "$WORK/src/crlf.rs" "$WORK/crlf.d"
deps "$WORK/hash.d" "$WORK/src/locales.yml"
expect "SEL header in a #-comment" 1 "$WORK/src/locales.yml" "$WORK/hash.d"
deps "$WORK/line.d" "$WORK/src/line_comment.rs"
expect "SEL header in a //-comment" 1 "$WORK/src/line_comment.rs" "$WORK/line.d"

# --- dep-info files the check cannot rely on fail
expect "missing dep-info" 1 "missing or empty" "$WORK/absent.d"
: > "$WORK/empty.d"
expect "empty dep-info" 1 "missing or empty" "$WORK/empty.d"
echo "$WORK/target/stalwart:" > "$WORK/none.d"
expect "dep-info that lists no inputs" 1 "lists no inputs" "$WORK/none.d"
deps "$WORK/gone.d" "$WORK/src/agpl.rs" "$WORK/src/gone.rs"
expect "dep-info that lists a missing input" 1 "$WORK/src/gone.rs" "$WORK/gone.d"

# --- the inputs of a clean build pass
deps "$WORK/clean.d" "$WORK/src/dual.rs" "$WORK/src/agpl.rs" "$WORK/src/no_header.rs" "$WORK/src/data.gz"
expect "dual-licensed, AGPL-only, headerless and binary inputs" 0 "4 inputs, none SEL-only" "$WORK/clean.d"

echo "failures: $fails"
[ "$fails" -eq 0 ]
