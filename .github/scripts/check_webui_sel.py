#!/usr/bin/env python3
"""Fail if the patched WebUI tree still holds code licensed under LicenseRef-SEL.

Dockerfile.itsh builds the WebUI from upstream's source after webui/sel.patch
removes its SEL-only files and snippets. Upstream can add more of either in a
new release, so the build runs this check on the patched tree before it
installs anything.

A file naming LicenseRef-SEL anywhere, in any comment style, is SEL-only unless
it names the dual license. In a dual-licensed file every other line naming
LicenseRef-SEL marks an SEL-only snippet, or a marker in a form this check does
not parse, and fails either way. Only the documentation that never reaches the
bundle is skipped.

usage: check_webui_sel.py <webui tree>
"""

from __future__ import annotations

import pathlib
import sys

SEL = "LicenseRef-SEL"
DUAL = "AGPL-3.0-only OR LicenseRef-SEL"
# Not installed or not bundled: git metadata, dependencies, the license texts
# and the top-level README.
SKIPPED_DIRS = {".git", "node_modules", "LICENSES"}
SKIPPED_FILES = {"README.md"}


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit("usage: check_webui_sel.py <webui tree>")
    root = pathlib.Path(sys.argv[1])
    sel_only: list[str] = []
    sel_lines: list[str] = []
    scanned = dual = 0

    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if (not path.is_file() or relative.parts[0] in SKIPPED_DIRS
                or str(relative) in SKIPPED_FILES):
            continue
        scanned += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        if SEL not in text:
            continue
        if DUAL not in text:
            sel_only.append(str(relative))
            continue
        dual += 1
        sel_lines.extend(f"{relative}:{n}" for n, line in enumerate(text.splitlines(), 1)
                         if SEL in line and DUAL not in line)

    if dual == 0:
        print(f"no dual-licensed file among {scanned} files under {root}: not a WebUI tree")
        return 1
    if sel_only:
        print("SEL-only files in the WebUI tree:")
        print("".join(f"  {p}\n" for p in sel_only), end="")
    if sel_lines:
        print("Lines naming LicenseRef-SEL outside the dual license identifier:")
        print("".join(f"  {p}\n" for p in sel_lines), end="")
    if sel_only or sel_lines:
        print(f"\n{len(sel_only)} SEL-only files and {len(sel_lines)} SEL lines "
              f"among {scanned} files")
        return 1

    print(f"WebUI: {scanned} files, {dual} dual-licensed, none SEL-only, "
          f"no LicenseRef-SEL outside the dual license identifier.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
