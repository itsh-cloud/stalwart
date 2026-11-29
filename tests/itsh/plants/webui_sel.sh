#!/bin/sh
# Planted cases for .github/scripts/check_webui_sel.py. Each case builds a
# small WebUI tree and compares the check's exit status and output.
#
# usage: webui_sel.sh [check command], by default the script in this tree
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
CHECK=${1:-python3 $ROOT/.github/scripts/check_webui_sel.py}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
TREE=$WORK/webui
fails=0

expect() { # $1: name, $2: expected exit (0 pass / 1 fail), $3: text the output must hold
  out=$($CHECK "$TREE" 2>&1); rc=$?
  [ "$rc" -ne 0 ] && rc=1
  if [ "$rc" = "$2" ] && printf '%s\n' "$out" | grep -qF -- "$3"; then
    echo "ok    $1 (exit $rc)"
  else
    echo "FAIL  $1 (exit $rc, wanted $2 with '$3')"; printf '%s\n' "$out" | tail -3
    fails=$((fails + 1))
  fi
}

clean() { # a tree that passes, with every kind of file the check lets through
  rm -rf "$TREE"
  mkdir -p "$TREE/src/lib" "$TREE/LICENSES" "$TREE/node_modules/dep"
  printf '/*\n * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL\n */\n\nexport const a = 1;\n' > "$TREE/src/lib/dual.ts"
  printf 'export const icons = [];\n' > "$TREE/src/lib/generated.ts"
  printf 'See LICENSES/LicenseRef-SEL.txt.\n' > "$TREE/README.md"
  printf 'SEL licence text, LicenseRef-SEL\n' > "$TREE/LICENSES/LicenseRef-SEL.txt"
  printf '// SPDX-License-Identifier: LicenseRef-SEL\n' > "$TREE/node_modules/dep/index.js"
}

SEL_BLOCK='/*
 * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
 *
 * SPDX-License-Identifier: LicenseRef-SEL
 */'

# --- SEL-only files fail
clean; printf '%s\n\nexport const sel = 1;\n' "$SEL_BLOCK" > "$TREE/src/lib/sel.ts"
expect "SEL-only source file" 1 "src/lib/sel.ts"
clean; printf '// SPDX-License-Identifier: LicenseRef-SEL\nexport const sel = 1;\n' > "$TREE/src/lib/line.ts"
expect "SEL header in a //-comment" 1 "src/lib/line.ts"
clean; mkdir -p "$TREE/public"; printf '<!-- SPDX-License-Identifier: LicenseRef-SEL -->\n<svg/>\n' > "$TREE/public/logo.svg"
expect "SEL-only file that is not source" 1 "public/logo.svg"
clean; mkdir -p "$TREE/src/docs"; printf 'LicenseRef-SEL\n' > "$TREE/src/docs/README.md"
expect "SEL-only README below the top level" 1 "src/docs/README.md"

# --- SEL lines in dual-licensed files fail
clean; cat >> "$TREE/src/lib/dual.ts" <<'EOF'
// SPDX-SnippetBegin
// SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
// SPDX-License-Identifier: LicenseRef-SEL
export const sel = 1;
// SPDX-SnippetEnd
EOF
expect "SEL-only snippet" 1 "src/lib/dual.ts:8"
clean; printf '/* LicenseRef-SEL */ export const sel = 1;\n' >> "$TREE/src/lib/dual.ts"
expect "SEL marker in another form" 1 "src/lib/dual.ts:6"

# --- a tree the check cannot rely on fails
rm -rf "$TREE"; mkdir -p "$TREE/src"; printf 'export {};\n' > "$TREE/src/main.ts"
expect "tree without a dual-licensed file" 1 "not a WebUI tree"

# --- the clean tree passes
clean
expect "dual-licensed, headerless, documentation and dependency files" 0 "2 files, 1 dual-licensed"

echo "failures: $fails"
[ "$fails" -eq 0 ]
