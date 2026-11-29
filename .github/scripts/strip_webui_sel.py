#!/usr/bin/env python3
"""Remove the SEL-only snippets from a WebUI tree, as pinned.

A snippet runs from the line naming SPDX-SnippetBegin to the next line naming
SPDX-SnippetEnd, both removed with it, and is SEL-only if a license identifier
inside it names LicenseRef-SEL without the dual license. The pins file lists
each file holding such snippets with how many it holds. Any other file or
count fails, so a new base is reviewed before its snippets go. A snippet that
does not end, begins inside another or ends on its own first line fails too,
since this line-wise removal cannot handle it, and so does a file holding a
snippet marker that is not valid UTF-8. Every other byte of a rewritten file,
line endings included, is kept.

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

    found: dict[str, int] = {}
    rewrites: list[tuple[pathlib.Path, list[str]]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or relative.parts[0] in SKIPPED_DIRS:
            continue
        if BEGIN.encode() not in path.read_bytes():
            continue
        try:
            with path.open(encoding="utf-8", newline="") as file:
                text = file.read()
        except UnicodeDecodeError as err:
            sys.exit(f"{relative}: not valid UTF-8: {err}")
        kept, removed = strip(text.splitlines(keepends=True), str(relative))
        if removed:
            found[str(relative)] = removed
            rewrites.append((path, kept))

    if found != pins:
        print(f"SEL-only snippets differ from {pins_file}:")
        for name in sorted(found.keys() | pins.keys()):
            have, pinned = found.get(name, 0), pins.get(name, 0)
            if have != pinned:
                print(f"  {name}: found {have}, pinned {pinned}")
        return 1
    for path, kept in rewrites:
        with path.open("w", encoding="utf-8", newline="") as file:
            file.write("".join(kept))
    print(f"removed {sum(found.values())} SEL-only snippets from {len(found)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
