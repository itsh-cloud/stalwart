#!/usr/bin/env bash
# Planted cases for .github/scripts/check_sel_gating.py. Each case copies the
# tree, plants code, runs the check and compares its exit status and output.
# Needs cargo and python3; the check runs `cargo tree` in every copy.
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
SCRATCH=$(mktemp -d)
trap 'rm -rf "$SCRATCH"' EXIT
WORK=$SCRATCH/tree
REAL_CARGO=$(command -v cargo)
PASS='gated behind features this build does not enable'
fails=0

SEL_HDR='// SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>
// SPDX-License-Identifier: LicenseRef-SEL'
DUAL_FILE=crates/common/src/auth/mod.rs
AGPL_FILE=crates/exchange/src/access.rs

fresh() {
  rm -rf "$WORK"
  mkdir -p "$WORK"
  (cd "$ROOT" && tar --exclude=./.git --exclude=./target -cf - .) | (cd "$WORK" && tar -xf -)
}

snippet() { # $1: body lines, $2: file to append to, by default a dual-licensed compiled one
  printf '\n// SPDX-SnippetBegin\n%s\n%s\n// SPDX-SnippetEnd\n' "$SEL_HDR" "$1" >> "$WORK/${2:-$DUAL_FILE}"
}

sel_file() { # $1: attribute line(s) above `mod planted;` in common/src/lib.rs, "" for none
  printf '/*\n * SPDX-FileCopyrightText: 2020 Stalwart Labs LLC <hello@stalw.art>\n *\n * SPDX-License-Identifier: LicenseRef-SEL\n */\n\npub fn planted() {}\n' > "$WORK/crates/common/src/planted.rs"
  printf '\n%s\npub mod planted;\n' "$1" >> "$WORK/crates/common/src/lib.rs"
}

expect() { # $1: name, $2: expected exit (0 pass / 1 fail), $3: text the output must hold
  local out rc
  out=$(cd "$WORK" && python3 .github/scripts/check_sel_gating.py 2>&1); rc=$?
  [ "$rc" -ne 0 ] && rc=1
  if [ "$rc" = "$2" ] && grep -qF -- "$3" <<<"$out"; then
    echo "ok    $1 (exit $rc)"
  else
    echo "FAIL  $1 (exit $rc, wanted $2 with '$3')"; echo "$out" | grep -v Download | tail -5
    fails=$((fails + 1))
  fi
}

# --- SEL-only files
fresh; sel_file ""
expect "ungated SEL-only file" 1 "crates/common/src/planted.rs"
fresh; sel_file '#[cfg(feature = "redis")]'
expect "SEL-only file gated on an enabled feature" 1 "crates/common/src/planted.rs"
fresh; sel_file '#[cfg(not(feature = "enterprise"))]'
expect "SEL-only file gated on not(enterprise)" 1 "crates/common/src/planted.rs"
fresh; sel_file '#[cfg(any(feature = "enterprise", feature = "redis"))]'
expect "SEL-only file gated on any(enterprise, redis)" 1 "crates/common/src/planted.rs"
fresh; sel_file '#[cfg(feature = "enterprise")]'
expect "SEL-only file gated on enterprise" 0 "$PASS"

fresh; sel_file ""; printf '\n// SPDX-SnippetBegin\n// SPDX-License-Identifier: AGPL-3.0-only\npub fn planted_agpl() {}\n// SPDX-SnippetEnd\n' >> "$WORK/crates/common/src/planted.rs"
expect "ungated SEL-only file holding an AGPL snippet" 1 "crates/common/src/planted.rs"

# --- snippets
fresh; snippet 'pub fn planted() {}'
expect "ungated snippet" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(feature = "enterprise")]
pub fn planted_a() {}
pub fn planted_b() {}'
expect "snippet whose second item is ungated" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(feature = "redis")]
pub fn planted() {}'
expect "snippet gated on an enabled feature" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(not(feature = "enterprise"))]
pub fn planted() {}'
expect "snippet gated on not(enterprise)" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(any(feature = "enterprise", feature = "redis"))]
pub fn planted() {}'
expect "snippet gated on any(enterprise, redis)" 1 "$DUAL_FILE:"
fresh; snippet '{
    planted();
}'
expect "bare block snippet" 1 "$DUAL_FILE:"
fresh; snippet '.planted()'
expect "method-chain link snippet" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(feature = "enterprise")] a: u32,
b: u32,'
expect "inline-gated parameter followed by an ungated one" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(any(
    feature = "redis",
    feature = "enterprise"
))]
pub fn planted() {}'
expect "multi-line gate on any(redis, enterprise)" 1 "$DUAL_FILE:"
fresh; snippet 'Planted::A
| Planted::B => planted(),'
expect "ungated match arm pattern" 1 "$DUAL_FILE:"
fresh; snippet '#[cfg(feature = "enterprise")]
Planted::A
| Planted::B => planted(),
Planted::C => planted(),'
expect "gated match arm followed by an ungated one" 1 "$DUAL_FILE:"

# --- snippets in a file whose header names the AGPL alone
grep -qxF ' * SPDX-License-Identifier: AGPL-3.0-only' "$ROOT/$AGPL_FILE" || echo "PLANT FAILED: $AGPL_FILE is not AGPL-only"
fresh; snippet 'pub fn planted() {}' "$AGPL_FILE"
expect "ungated snippet in an AGPL-only file" 1 "$AGPL_FILE:"
fresh; snippet '#[cfg(feature = "enterprise")]
pub fn planted() {}' "$AGPL_FILE"
expect "gated snippet in an AGPL-only file" 0 "$PASS"

# --- a snippet that opens by continuing a statement begun outside it
fresh; snippet '.planted()
#[cfg(feature = "enterprise")]
pub fn planted() {}'
expect "snippet opening with a method-chain link" 1 "$DUAL_FILE:"
fresh; snippet '} else {
    planted();
#[cfg(feature = "enterprise")]
pub fn planted() {}'
expect "snippet opening with } else {" 1 "$DUAL_FILE:"

fresh; printf '\nif outside() {\n// SPDX-SnippetBegin\n%s\n        sel_only_code();\n    }\n#[cfg(feature = "enterprise")] gated();\n// SPDX-SnippetEnd\n' "$SEL_HDR" >> "$WORK/$DUAL_FILE"
expect "snippet opening deeper inside a block from outside it" 1 "$DUAL_FILE:"

# --- per-crate features
fresh
sed -i -E 's|^common = \{ path = +"../common" \}|common = { path = "../common", features = ["enterprise"] }|' "$WORK/crates/smtp/Cargo.toml"
grep -q 'features = \["enterprise"\]' "$WORK/crates/smtp/Cargo.toml" || echo "PLANT FAILED: smtp dependency edge"
expect "enterprise turned on through a dependency edge" 1 "crates/common: enterprise"
fresh; snippet '#[cfg(feature = "jmap")]
pub fn planted() {}' crates/calcard/src/lib.rs
grep -q 'AGPL-3.0-only OR LicenseRef-SEL' "$WORK/crates/calcard/src/lib.rs" || echo "PLANT FAILED: calcard lib.rs is not dual-licensed"
expect "snippet gated on calcard's own jmap feature" 1 "crates/calcard/src/lib.rs:"

# --- marker lines in forms the check does not parse
fresh; printf '\n/* SPDX-SnippetBegin */\n' >> "$WORK/$DUAL_FILE"
expect "block-comment SnippetBegin" 1 "a form this check does not parse"
fresh; printf '\n//SPDX-SnippetBegin\n%s\npub fn planted() {}\n// SPDX-SnippetEnd\n' "$SEL_HDR" >> "$WORK/$DUAL_FILE"
expect "SnippetBegin without a space" 1 "a form this check does not parse"
fresh; printf '\n// SPDX-License-Identifier: LicenseRef-SEL\npub fn planted() {}\n' >> "$WORK/$DUAL_FILE"
expect "SEL identifier outside a snippet header" 1 "a form this check does not parse"

# --- correctly gated snippets of each shape pass
fresh; snippet '#[cfg(feature = "enterprise")] a: u32,'
expect "inline-gated parameter" 0 "$PASS"
fresh; snippet '#[cfg(all(
    feature = "enterprise",
    any(feature = "redis", feature = "mysql")
))]
pub fn planted() {}'
expect "multi-line gate on all(enterprise, ...)" 0 "$PASS"
fresh; snippet '#[cfg(feature = "enterprise")]
Planted::A
| Planted::B => planted(),'
expect "gated match arm pattern" 0 "$PASS"

fresh; snippet '#[cfg(feature = "postgres")]
pub fn planted() {}'
expect "gate on a feature only other crates enable" 0 "$PASS"

# --- cargo tree that leaves out a compiled crate
fresh
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/cargo" <<EOF
#!/usr/bin/env bash
if [ "\$1" = tree ]; then "$REAL_CARGO" "\$@" | grep -v '/crates/smtp)'; else exec "$REAL_CARGO" "\$@"; fi
EOF
chmod +x "$SCRATCH/bin/cargo"
PATH=$SCRATCH/bin:$PATH expect "truncated cargo tree" 1 "crates/smtp"

# --- build-time code that differs from the pins
fresh; printf 'fn main() {}\n' > "$WORK/crates/utils/build.rs"
expect "unpinned build script" 1 "not pinned ['crates/utils']"
fresh
mkdir -p "$WORK/crates/utils/planted-macro/src"
printf '[package]\nname = "planted_macro"\nversion = "0.0.1"\nedition = "2024"\n\n[lib]\nproc-macro = true\n' > "$WORK/crates/utils/planted-macro/Cargo.toml"
: > "$WORK/crates/utils/planted-macro/src/lib.rs"
sed -i 's|^\[dependencies\]$|[dependencies]\nplanted_macro = { path = "planted-macro" }|' "$WORK/crates/utils/Cargo.toml"
# Record the new crate in the lock, as a real addition would.
(cd "$WORK" && cargo metadata --format-version 1 > /dev/null 2>&1) || echo "PLANT FAILED: lock update"
expect "unpinned proc-macro crate" 1 "not pinned ['crates/utils/planted-macro']"
fresh; printf '// planted\n' >> "$WORK/crates/nlp/build.rs"
expect "changed pinned build script" 1 "crates/nlp/build.rs (sha256"
fresh; printf '// planted\n' >> "$WORK/crates/nlp/build/whatlang.rs"
expect "changed module of a pinned build script" 1 "crates/nlp/build/whatlang.rs (sha256"
fresh; printf '// planted\n' > "$WORK/crates/nlp/build/planted.rs"
expect "new file next to a build script's modules" 1 "crates/nlp/build/planted.rs (sha256"
fresh; printf '// planted\n' >> "$WORK/crates/trc/event-macro/src/lib.rs"
expect "changed pinned proc-macro source" 1 "crates/trc/event-macro/src/lib.rs (sha256"

echo "failures: $fails"
[ "$fails" -eq 0 ]
