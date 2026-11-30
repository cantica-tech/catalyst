#!/usr/bin/env python3
"""Every catalyst CLI command is named in catalyst-docs' cheat sheet (docs/guide/manual/31-cli-cheat-sheet.md).

Walks this checkout's own parser (`scripts/catalyst/__main__.py`, `build_parser()`) and fails, listing them, when a
leaf command (`catalyst signal settle`, `catalyst monitor`, …) appears nowhere on the page as a command: written in
backticks, in full (`` `catalyst signal settle` ``) or as its group's table row writes it (`` `signal settle` ``).
The page is the sibling `../catalyst-docs` checkout's by default, or `--sheet <file>`.

    python3 scripts/check_cheat_sheet.py [--sheet <cheat sheet>] [--json]

Exit 0 when every command is named, 1 when some are missing, 2 when the page cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHEET = ROOT.parent / "catalyst-docs" / "docs" / "guide" / "manual" / "31-cli-cheat-sheet.md"


def commands() -> list[str]:
    """Every leaf command of the CLI, as `catalyst <group> <verb>`, from this checkout's parser."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from catalyst.__main__ import build_parser

    out: list[str] = []

    def walk(parser: argparse.ArgumentParser, path: list[str]) -> None:
        subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            out.append(" ".join(path))
            return
        seen: set[int] = set()
        for name, sub in subs[0].choices.items():
            if id(sub) in seen:  # an alias of a subcommand already walked
                continue
            seen.add(id(sub))
            walk(sub, [*path, name])

    walk(build_parser(), ["catalyst"])
    return [c for c in out if c != "catalyst"]


def named(sheet: str, command: str) -> bool:
    """Whether the page names `command` as a command: in backticks, in full or as its group's row writes it."""
    words = command.split(" ")[1:]
    forms = [" ".join(["catalyst", *words])]
    if len(words) > 1:
        forms.append(" ".join(words))  # `signal settle`, as the group's table row writes it
    end = r"(?=[\s`\[<|\\]|$)"
    return any(re.search("`" + re.escape(form) + end, sheet) for form in forms)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--sheet", type=Path, default=SHEET, help="the cheat sheet (default: catalyst-docs' beside)")
    parser.add_argument("--json", action="store_true", help="the commands and the missing ones, as JSON")
    args = parser.parse_args(argv)
    try:
        sheet = args.sheet.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"check_cheat_sheet: {exc}", file=sys.stderr)
        return 2
    found = commands()
    missing = [c for c in found if not named(sheet, c)]
    if args.json:
        print(json.dumps({"commands": len(found), "missing": missing}))
    elif missing:
        print(f"{args.sheet} does not name {len(missing)} of the CLI's {len(found)} commands:")
        for c in missing:
            print(f"  {c}")
        print("Add each to Part 1 (I need to …), Part 2 (its domain) and Part 4 (who may run it).")
    else:
        print(f"the cheat sheet names every one of the CLI's {len(found)} commands")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
