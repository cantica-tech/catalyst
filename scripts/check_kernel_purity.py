#!/usr/bin/env python3
"""Validate that the kernel never names a process module or its entities (INV-30).

The kernel (framework/kernel/) and catalyst's own tooling and root docs must
stay module-agnostic: they may speak of "a module", "the active module's
entity types" or `<entity-type>`, but never of a specific module, its entity
id prefixes, entity folders, commands, templates or definitions.

The denylist is never hardcoded here. It is derived from the manifests of the
modules listed in framework/modules/catalog.md, found as sibling checkouts
(`../catalyst-<id>/`), under framework/modules/<id>/, or under
$CATALYST_MODULES_DIR/<id>/ (or $CATALYST_MODULES_DIR/catalyst-<id>/).

Two tiers:
  - errors (exit 1): the module id (one that is a single word, only where it
    means the module: `catalyst-<id>`, `<id> module`, `module <id>`,
    `modules/<id>`), entity id prefixes (`PREFIX-...` or the
    bare uppercase prefix; a numbered citation, `PREFIX-000125`, is an ID and
    passes), entity folders in a criterion path (`.criterion/folder/`,
    `location/folder/`, `folder/PREFIX-`, `folder.md`),
    module command names, template/definition file names, and the module's
    roles (fw-IDENTITY-000020): a role id quoted, a role name quoted or, with
    several words, anywhere;
  - warnings (exit 0): a one-word module id anywhere else, entity names and
    plural names as words, and one-word role names as capitalised words, which
    also occur as ordinary English and need a human look.

The kernel's frozen migrations (framework/kernel/migrations/) and CHANGELOG.md
are history: no module's name is reported there. Entity types come from a
format-3 manifest's `entities` map or a format-2 manifest's `entity_types`
(BUG-000102).

`--rules <criterion>` also checks the kernel's rule documents, which live in
catalyst's criterion, not its checkout: `rules/framework/fw-*.md` and
`rules/domains/fw-*.md`, with a retired rule (🗑) and an `**Amended …**` note
left out as history (BUG-000070). A name is found across a line break.

Exit 0 = clean (warnings allowed), exit 1 = violations found.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from module_loader import parse_simple_yaml

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "framework" / "modules" / "catalog.md"

# What must stay module-agnostic, relative to ROOT.
SCAN_DIRS = ("framework/kernel", "scripts")
SCAN_ROOT_GLOBS = ("*.md", "*.txt")
SCAN_SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".jsonl", ".txt"}
FROZEN = ("framework/kernel/migrations/", "CHANGELOG.md")  # history: no module name is reported there

CATALOG_ROW_RE = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|")


@dataclass
class Pattern:
    regex: re.Pattern[str]
    label: str
    # paths (relative to ROOT, posix) under which this pattern is not reported: frozen history
    skip_under: tuple[str, ...] = ()


@dataclass
class Denylist:
    errors: list[Pattern] = field(default_factory=list)
    warnings: list[Pattern] = field(default_factory=list)


def catalog_module_ids(catalog: Path = CATALOG) -> list[str]:
    if not catalog.is_file():
        return []
    ids: list[str] = []
    for line in catalog.read_text(encoding="utf-8").splitlines():
        m = CATALOG_ROW_RE.match(line)
        if m:
            ids.append(m.group(1))
    return ids


def find_module_dir(module_id: str, root: Path = ROOT) -> Path | None:
    candidates = [
        root.parent / f"catalyst-{module_id}",
        root / "framework" / "modules" / module_id,
    ]
    env = os.environ.get("CATALYST_MODULES_DIR")
    if env:
        base = Path(env).expanduser()
        candidates[:0] = [base / module_id, base / f"catalyst-{module_id}"]
    for cand in candidates:
        if (cand / "module.yaml").is_file():
            return cand
    return None


def _word(text: str) -> str:
    """Whole-word regex for a (possibly hyphenated, multi-word) term."""
    return r"(?<![\w-])" + re.escape(text) + r"(?![\w-])"


def entity_types(manifest: dict, module_dir: Path) -> list[tuple[str, dict]]:
    """A module's entity types as (ID prefix, declaration): format 3's `entities` map, declared inline, or format 2's
    `entity_types` list, each declared in the ETD file its `schema` names (BUG-000102)."""
    entities = manifest.get("entities")
    if isinstance(entities, dict):
        return [(str(prefix), etd) for prefix, etd in entities.items() if isinstance(etd, dict)]
    types: list[tuple[str, dict]] = []
    for entry in manifest.get("entity_types") or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        schema = entry.get("schema")
        etd = (
            parse_simple_yaml((module_dir / schema).read_text(encoding="utf-8"))
            if schema and (module_dir / schema).is_file()
            else {}
        )
        types.append((str(entry["id"]), etd if isinstance(etd, dict) else {}))
    return types


def folder_pattern(folder: str, prefix: str, location: str = "") -> str:
    """Where an entity folder is the module's: in a criterion path only, `.criterion/<folder>/`,
    `<location>/<folder>/`, `<folder>/<PREFIX>-` or its index `<folder>.md`; a bare `tests/` is any project's
    (BUG-000102)."""
    f = re.escape(folder)
    forms = [
        r"\.criterion/" + f + "/",
        r"(?<![\w-])" + f + "/" + re.escape(prefix) + "-",
        r"(?<![\w-])" + f + r"\.md\b",
    ]
    if location:
        forms.append(r"(?<![\w-])" + re.escape(location) + "/" + f + "/")
    return "|".join(forms)


def module_id_pattern(module_id: str) -> str:
    """Where a one-word module id means the module: `catalyst-<id>`, `<id> module`, `module <id>` (quoted or not) and
    `modules/<id>`. Elsewhere it is an ordinary word (BUG-000115)."""
    i, quote = re.escape(module_id), "[`'\"]?"
    forms = (
        rf"(?<![\w-])catalyst-{i}(?![\w-])",
        rf"(?<![\w-]){i}{quote}\s+(?:process\s+)?modules?(?![\w-])",
        rf"(?<![\w-])module\s+{quote}{i}(?![\w-])",
        rf"(?<![\w-])modules/{i}(?![\w-])",
    )
    return "|".join(forms)


def build_denylist(module_dir: Path) -> Denylist:
    deny = Denylist()
    manifest = parse_simple_yaml((module_dir / "module.yaml").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        return deny
    module_id = str(manifest.get("id", module_dir.name))
    if "-" in module_id:  # coined: it means the module wherever it is
        deny.errors.append(Pattern(re.compile(_word(module_id)), f"module id '{module_id}'"))
    else:
        deny.errors.append(Pattern(re.compile(module_id_pattern(module_id)), f"module id '{module_id}'"))
        deny.warnings.append(Pattern(re.compile(_word(module_id)), f"module id '{module_id}' as a word", FROZEN))

    for prefix, etd in entity_types(manifest, module_dir):
        # a numbered citation (`PREFIX-000125`) is an artifact's ID, not the module's vocabulary (BUG-000102);
        # the bare prefix, `PREFIX-` and the `PREFIX-NNNNNN` placeholder are
        deny.errors.append(
            Pattern(
                re.compile(r"(?<![\w-])" + re.escape(prefix) + r"(?:-(?!\d)|(?![\w-]))"),
                f"entity prefix '{prefix}'",
                FROZEN,
            )
        )
        deny.errors.append(
            Pattern(re.compile(re.escape(f"DEFINITION-{prefix}"), re.I), f"definition of '{prefix}'", FROZEN)
        )
        folder = str(etd.get("folder", ""))
        if folder:
            deny.errors.append(
                Pattern(
                    re.compile(folder_pattern(folder, prefix, str(etd.get("location") or ""))),
                    f"entity folder '{folder}'",
                    FROZEN,
                )
            )
        for key in ("name", "plural_name"):
            term = str(etd.get(key) or "")
            if term:
                deny.warnings.append(Pattern(re.compile(_word(term), re.I), f"entity {key} '{term}'", FROZEN))

    for cmd in manifest.get("commands") or []:
        name = str(cmd.get("name", "")) if isinstance(cmd, dict) else ""
        if name:
            # a coined name ("create-item") is denied as a word; a plain one ("board") as `/board` only
            pattern = _word(name) if "-" in name else r"(?<![\w/-])/" + re.escape(name) + r"(?![\w-])"
            deny.errors.append(Pattern(re.compile(pattern), f"module command '{name}'"))

    for tpl in manifest.get("templates") or []:
        path = str(tpl.get("template_path", "")) if isinstance(tpl, dict) else ""
        if path:
            base = Path(path).name
            deny.errors.append(Pattern(re.compile(re.escape(base)), f"module template '{base}'"))

    from catalyst import roles

    declared = [r for r in manifest.get("roles") or [] if isinstance(r, dict) and r.get("name")]
    errors, warnings = roles.name_patterns(declared, f"module {module_id}")
    deny.errors += [Pattern(rx, label, FROZEN) for rx, label in errors]
    deny.warnings += [Pattern(rx, label, FROZEN) for rx, label in warnings]
    return deny


def scan_files(root: Path = ROOT) -> list[Path]:
    files: set[Path] = set()
    for d in SCAN_DIRS:
        base = root / d
        if base.is_dir():
            for f in base.rglob("*"):
                if f.is_file() and f.suffix in SCAN_SUFFIXES and "__pycache__" not in f.parts:
                    files.add(f)
    for pattern in SCAN_ROOT_GLOBS:
        files.update(f for f in root.glob(pattern) if f.is_file())
    # Submodule checkouts (plugins) carry their own repositories' content.
    return sorted(f for f in files if not _inside_submodule(f, root))


def _inside_submodule(path: Path, root: Path) -> bool:
    for parent in path.relative_to(root).parents:
        if parent != Path() and (root / parent / ".git").exists():
            return True
    return False


def _scan(posix: str, text: str, denylists: list[Denylist]) -> tuple[list[str], list[str]]:
    """What `text` (the file at `posix`) names: a match may run across a line break, reported on the line it starts."""
    from catalyst.roles import lines_matching

    found: list[tuple[int, str, str]] = []
    for deny in denylists:
        for how, patterns in (("names", deny.errors), ("mentions", deny.warnings)):
            for p in patterns:
                if not posix.startswith(p.skip_under or ("\0",)):
                    found += [(n, how, p.label) for n in lines_matching(text, p.regex)]
    errors = [f"{posix}:{n}: {how} {label}" for n, how, label in sorted(found, key=lambda x: x[0]) if how == "names"]
    warnings = [f"{posix}:{n}: {how} {label}" for n, how, label in sorted(found, key=lambda x: x[0]) if how != "names"]
    return errors, warnings


def check(files: list[Path], denylists: list[Denylist], root: Path = ROOT) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        e, w = _scan(f.relative_to(root).as_posix(), text, denylists)
        errors += e
        warnings += w
    return errors, warnings


RULE_HEADING_RE = re.compile(r"^#{2,3} ")


def live_rule_text(text: str) -> str:
    """A rule document's text with its history blanked, line numbers kept: a retired rule (its heading marked 🗑) up
    to the next heading, and each `**Amended …**` note up to the blank line that ends it."""
    out: list[str] = []
    retired = amended = False
    for line in text.split("\n"):
        if RULE_HEADING_RE.match(line):
            retired, amended = "🗑" in line, False
        elif line.startswith("**Amended"):
            amended = True
        elif not line.strip():
            amended = False
        out.append("" if retired or amended else line)
    return "\n".join(out)


def rule_documents(criterion: Path) -> list[Path]:
    """The kernel's rule documents in catalyst's criterion."""
    return sorted(
        f for d in ("rules/framework", "rules/domains") for f in (criterion / d).glob("fw-*.md") if f.is_file()
    )


def check_rules(criterion: Path, denylists: list[Denylist]) -> tuple[list[str], list[str]]:
    """The kernel's rule documents checked as the kernel's text is, their history left out (BUG-000070)."""
    errors: list[str] = []
    warnings: list[str] = []
    for f in rule_documents(criterion):
        try:
            text = live_rule_text(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        e, w = _scan(f.relative_to(criterion).as_posix(), text, denylists)
        errors += e
        warnings += w
    return errors, warnings


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    argv = sys.argv[1:] if argv is None else argv
    criterion = None
    if "--rules" in argv:
        at = argv.index("--rules")
        if at + 1 >= len(argv):
            print("kernel purity: --rules needs catalyst's criterion (a directory)", file=sys.stderr)
            return 2
        criterion = Path(argv[at + 1]).expanduser()
        if not (criterion / "rules").is_dir():
            print(f"kernel purity: {criterion} holds no rules/: pass catalyst's criterion", file=sys.stderr)
            return 2
    ids = catalog_module_ids(root / "framework" / "modules" / "catalog.md")
    denylists: list[Denylist] = []
    for module_id in ids:
        module_dir = find_module_dir(module_id, root)
        if module_dir is None:
            print(
                f"kernel purity: warning: module '{module_id}' is not checked out; its names cannot be checked",
                file=sys.stderr,
            )
            continue
        denylists.append(build_denylist(module_dir))
    if not denylists:
        print("kernel purity: no catalogued module found; nothing to check")
        return 0

    errors, warnings = check(scan_files(root), denylists, root)
    if criterion is not None:
        e, w = check_rules(criterion, denylists)
        errors += e
        warnings += w
    verbose = "-v" in argv or "--warnings" in argv
    if warnings and verbose:
        for w in warnings:
            print(f"  warning: {w}")
    if errors:
        print(f"kernel purity validation FAILED ({len(errors)} issue(s), {len(warnings)} warning(s)):")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"kernel purity validation PASSED ({len(warnings)} warning(s); -v to list)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
