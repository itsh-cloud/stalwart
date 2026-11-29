#!/usr/bin/env python3
"""Remove the SEL-only snippets from a WebUI tree, as pinned.

A snippet runs from the line naming SPDX-SnippetBegin to the next line naming
SPDX-SnippetEnd, both removed with it, and is SEL-only if a license identifier
inside it names LicenseRef-SEL without the dual license. The pins file lists
each file holding such snippets with how many it holds; any other file or
count fails, so a new base is reviewed before its snippets go. So does a
snippet that does not end, begins inside another or ends on its own first
line, which this line-wise removal cannot handle.

usage: strip_webui_sel.py <webui tree> <pins file>
"""

from __future__ import annotations

import pathlib
import sys

SEL = "LicenseRef-SEL"
DUAL = "AGPL-3.0-only OR LicenseRef-SEL"
BEGIN, END = "SPDX-SnippetBegin", "SPDX-SnippetEnd"
SKIPPED_DIRS = {".git", "node_modules"}


def strip(lines: list[str], name: str) -> tuple[list[str], int]:
    """The lines without their SEL-only snippets, and how many there were."""
    kept: list[str] = []
    removed = n = 0
    while n < len(lines):
        if BEGIN not in lines[n]:
            kept.append(lines[n])
            n += 1
            continue
        if END in lines[n]:
            sys.exit(f"{name}:{n + 1}: snippet begins and ends on one line")
        end = next((j for j in range(n + 1, len(lines)) if END in lines[j]), None)
        if end is None:
            sys.exit(f"{name}:{n + 1}: snippet does not end")
        if any(BEGIN in line for line in lines[n + 1:end]):
            sys.exit(f"{name}:{n + 1}: snippet begins inside another")
        region = lines[n:end + 1]
        if any("SPDX-License-Identifier:" in line and SEL in line and DUAL not in line
               for line in region):
            removed += 1
        else:
            kept.extend(region)
        n = end + 1
    return kept, removed


def main() -> int:
    if len(sys.argv) != 3:
        sys.exit("usage: strip_webui_sel.py <webui tree> <pins file>")
    root, pins_file = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    pins: dict[str, int] = {}
    for line in pins_file.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            path, count = line.split()
            pins[path] = int(count)

    stripped: dict[str, tuple[pathlib.Path, list[str], int]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or relative.parts[0] in SKIPPED_DIRS:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if BEGIN not in text:
            continue
        kept, removed = strip(text.splitlines(keepends=True), str(relative))
        if removed:
            stripped[str(relative)] = (path, kept, removed)

    found = {name: removed for name, (_, _, removed) in stripped.items()}
    if found != pins:
        print(f"SEL-only snippets differ from {pins_file}:")
        for name in sorted(found.keys() | pins.keys()):
            if found.get(name, 0) != pins.get(name, 0):
                print(f"  {name}: found {found.get(name, 0)}, pinned {pins.get(name, 0)}")
        return 1
    for path, kept, _ in stripped.values():
        path.write_text("".join(kept), encoding="utf-8")
    print(f"removed {sum(found.values())} SEL-only snippets from {len(found)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
