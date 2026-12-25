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
SRC=$WORK/src
DEPS=$WORK/stalwart.d
fails=0

expect() { # $1: name, $2: expected exit (0 pass / 1 fail), $3: text the output must hold
  out=$($CHECK "$DEPS" 2>&1); rc=$?
  [ "$rc" -ne 0 ] && rc=1
  if [ "$rc" = "$2" ] && printf '%s\n' "$out" | grep -qF -- "$3"; then
    echo "ok    $1 (exit $rc)"
  else
    echo "FAIL  $1 (exit $rc, wanted $2 with '$3')"; printf '%s\n' "$out" | tail -3
    fails=$((fails + 1))
  fi
}

deps() { # the inputs the dep-info file lists
  echo "$WORK/target/stalwart: $*" > "$DEPS"
}

SEL_BLOCK='/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: LicenseRef-SEL
 */'
mkdir -p "$SRC"
printf '/*\n * SPDX-License-Identifier: AGPL-3.0-only\n */\n\npub fn agpl() {}\n' > "$SRC/agpl.rs"
printf 'pub fn generated() {}\n' > "$SRC/no_header.rs"
printf '%s\n\npub fn sel() {}\n' "$SEL_BLOCK" > "$SRC/included.rs"
printf '%s\n\nsel_only_tokens!();\n' "$SEL_BLOCK" > "$SRC/included.inc"
sed -e 's/LicenseRef-SEL$/LicenseRef-SEL  /' "$SRC/included.rs" > "$SRC/trailing.rs"
sed -e 's/$/\r/' "$SRC/included.rs" > "$SRC/crlf.rs"
printf '# SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>\n# SPDX-License-Identifier: LicenseRef-SEL\n\nkey:\n  en: "value"\n' > "$SRC/locales.yml"
printf '// SPDX-License-Identifier: LicenseRef-SEL\n\npub fn sel() {}\n' > "$SRC/line_comment.rs"
printf '/* SPDX-License-Identifier: LicenseRef-SEL */\n\npub fn sel() {}\n' > "$SRC/one_line.rs"
# A glob in an input's name would match the clean sel.rs instead.
cp "$SRC/included.rs" "$SRC/[s]el.rs"
cp "$SRC/no_header.rs" "$SRC/sel.rs"
cat > "$SRC/dual.rs" <<'EOF'
/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL
 */

// SPDX-SnippetBegin
// SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
// SPDX-License-Identifier: LicenseRef-SEL
#[cfg(feature = "enterprise")]
pub fn sel() {}
// SPDX-SnippetEnd
EOF
{ cat "$SRC/agpl.rs"; printf '\n// SPDX-SnippetBegin\n// SPDX-License-Identifier: LicenseRef-SEL\n#[cfg(feature = "enterprise")]\npub fn sel() {}\n// SPDX-SnippetEnd\n'; } > "$SRC/agpl_snippet.rs"
{ cat "$SRC/included.rs"; printf '\n// SPDX-SnippetBegin\n * SPDX-License-Identifier: AGPL-3.0-only\n// SPDX-SnippetEnd\n'; } > "$SRC/agpl_later.rs"
printf '\037\213\010\000\000\000\000\000\000\003\001\000\377SPDX\000' > "$SRC/data.gz"

# --- SEL-only inputs fail
deps "$SRC/agpl.rs" "$SRC/included.rs"
expect "SEL-only source pulled in by include!" 1 "$SRC/included.rs"
deps "$SRC/agpl.rs" "$SRC/included.inc"
expect "SEL-only input that is not a .rs file" 1 "$SRC/included.inc"
deps "$SRC/trailing.rs"
expect "SEL header with trailing whitespace" 1 "$SRC/trailing.rs"
deps "$SRC/crlf.rs"
expect "SEL header with CRLF line endings" 1 "$SRC/crlf.rs"
deps "$SRC/locales.yml"
expect "SEL header in a #-comment" 1 "$SRC/locales.yml"
deps "$SRC/line_comment.rs"
expect "SEL header in a //-comment" 1 "$SRC/line_comment.rs"
deps "$SRC/one_line.rs"
expect "SEL header in a one-line block comment" 1 "$SRC/one_line.rs"
deps "$SRC/agpl_later.rs"
expect "SEL-only file naming the AGPL below its header" 1 "$SRC/agpl_later.rs"
deps "$SRC/[s]el.rs"
expect "SEL-only input whose name holds glob characters" 1 "$SRC/[s]el.rs"

# --- dep-info files the check cannot rely on fail
rm -f "$DEPS"
expect "missing dep-info" 1 "missing or empty"
: > "$DEPS"
expect "empty dep-info" 1 "missing or empty"
echo "$WORK/target/stalwart:" > "$DEPS"
expect "dep-info that lists no inputs" 1 "lists no inputs"
deps "$SRC/agpl.rs" "$SRC/gone.rs"
expect "dep-info that lists a missing input" 1 "$SRC/gone.rs"

# --- the inputs of a clean build pass
deps "$SRC/dual.rs" "$SRC/agpl.rs" "$SRC/agpl_snippet.rs" "$SRC/no_header.rs" "$SRC/data.gz"
expect "dual-licensed, AGPL-only, headerless and binary inputs" 0 "5 inputs, none SEL-only"

echo "failures: $fails"
[ "$fails" -eq 0 ]
