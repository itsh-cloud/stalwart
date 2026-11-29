#!/bin/sh
# Planted cases for .github/scripts/strip_webui_sel.py. Each case builds a
# small WebUI tree and pins file and compares the exit status, the output and,
# for a clean strip, what is left of the file.
#
# usage: webui_strip.sh [strip command], by default the script in this tree
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
STRIP=${1:-python3 $ROOT/.github/scripts/strip_webui_sel.py}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
TREE=$WORK/webui
PINS=$WORK/pins.txt
fails=0

expect() { # $1: name, $2: expected exit (0 pass / 1 fail), $3: text the output must hold
  out=$($STRIP "$TREE" "$PINS" 2>&1); rc=$?
  [ "$rc" -ne 0 ] && rc=1
  if [ "$rc" = "$2" ] && printf '%s\n' "$out" | grep -qF -- "$3"; then
    echo "ok    $1 (exit $rc)"
  else
    echo "FAIL  $1 (exit $rc, wanted $2 with '$3')"; printf '%s\n' "$out" | tail -3
    fails=$((fails + 1))
  fi
}

snippet() { # $1: indent, $2: license
  printf '%s// SPDX-SnippetBegin\n%s// SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>\n%s// SPDX-License-Identifier: %s\n%sexport const sel = 1;\n%s// SPDX-SnippetEnd\n' \
    "$1" "$1" "$1" "$2" "$1" "$1"
}

tree() { # a dual-licensed file with one top-level and one indented SEL snippet
  rm -rf "$TREE"; mkdir -p "$TREE/src"
  {
    printf '/*\n * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL\n */\nexport const a = 1;\n'
    snippet '' LicenseRef-SEL
    printf 'function f() {\n'
    snippet '  ' LicenseRef-SEL
    printf '  return 1;\n}\n'
    snippet '' MIT
  } > "$TREE/src/dual.ts"
  printf 'src/dual.ts 2\n' > "$PINS"
}

# --- the pinned snippets go, the rest stays
tree
expect "pinned snippets, one of them indented" 0 "removed 2 SEL-only snippets from 1 files"
if grep -q 'Identifier: LicenseRef-SEL$' "$TREE/src/dual.ts" || ! grep -q 'SPDX-License-Identifier: MIT' "$TREE/src/dual.ts" \
   || ! grep -q 'return 1;' "$TREE/src/dual.ts"; then
  echo "FAIL  stripped file keeps its code and its non-SEL snippet"; fails=$((fails + 1))
else
  echo "ok    stripped file keeps its code and its non-SEL snippet"
fi

# --- a rewritten file keeps every other byte, CRLF line endings included
rm -rf "$TREE"; mkdir -p "$TREE/src"
printf '/*\r\n * SPDX-License-Identifier: AGPL-3.0-only OR LicenseRef-SEL\r\n */\r\nexport const a = 1;\r\n' > "$WORK/head"
printf 'export const b = 2;\r\n' > "$WORK/tail"
snippet '' LicenseRef-SEL | sed 's/$/\r/' > "$WORK/sel"
cat "$WORK/head" "$WORK/sel" "$WORK/tail" > "$TREE/src/crlf.ts"
cat "$WORK/head" "$WORK/tail" > "$WORK/expected"
printf 'src/crlf.ts 1\n' > "$PINS"
expect "file with CRLF line endings" 0 "removed 1 SEL-only snippets from 1 files"
cmp -s "$WORK/expected" "$TREE/src/crlf.ts" && echo "ok    CRLF file keeps its other bytes" \
  || { echo "FAIL  CRLF file keeps its other bytes"; fails=$((fails + 1)); }

# --- a file holding a snippet marker that is not UTF-8 fails, unchanged
tree; printf 'const bad = "\377";\n' >> "$TREE/src/dual.ts"; cp "$TREE/src/dual.ts" "$WORK/before"
expect "snippet file that is not valid UTF-8" 1 "src/dual.ts: not valid UTF-8"
cmp -s "$WORK/before" "$TREE/src/dual.ts" && echo "ok    invalid UTF-8 file is left unchanged" \
  || { echo "FAIL  invalid UTF-8 file is left unchanged"; fails=$((fails + 1)); }

# --- counts or files other than pinned fail, and nothing is written
tree; printf 'src/dual.ts 2\nsrc/other.ts 1\n' > "$PINS"
expect "pinned file without SEL snippets" 1 "src/other.ts: found 0, pinned 1"
grep -q 'SPDX-SnippetBegin' "$TREE/src/dual.ts" && echo "ok    mismatch leaves the tree unchanged" \
  || { echo "FAIL  mismatch leaves the tree unchanged"; fails=$((fails + 1)); }
tree; printf 'src/dual.ts 3\n' > "$PINS"
expect "pinned count above the snippets found" 1 "src/dual.ts: found 2, pinned 3"
tree; snippet '' LicenseRef-SEL > "$TREE/src/new.ts"
expect "SEL snippet in an unpinned file" 1 "src/new.ts: found 1, pinned 0"

# --- snippets the line-wise removal cannot handle fail
tree; printf '// SPDX-SnippetBegin\n// SPDX-License-Identifier: LicenseRef-SEL\nexport const sel = 1;\n' >> "$TREE/src/dual.ts"
expect "snippet that does not end" 1 "snippet does not end"
tree; { printf '// SPDX-SnippetBegin\n'; snippet '' LicenseRef-SEL; } >> "$TREE/src/dual.ts"
expect "snippet inside another" 1 "begins inside another"
tree; printf 'const x = 1; /* SPDX-SnippetBegin LicenseRef-SEL SPDX-SnippetEnd */\n' >> "$TREE/src/dual.ts"
expect "snippet on one line" 1 "begins and ends on one line"

echo "failures: $fails"
[ "$fails" -eq 0 ]
