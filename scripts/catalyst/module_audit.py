"""`catalyst module audit <module dir>`: a module's standard role-ownership audit (fw-IDENTITY-000020, REQ-000134).

A module declares its own roles and names neither the kernel's roles nor another module's (laws L9, INV-30). This
reads a module's checkout and reports, without changing anything:

- errors: a `roles` entry in the old grant form (no `name`), one whose id the kernel holds, one granting a `/command`
  that is not the module's own; a `merge` line that is malformed or names a type or role not the module's; a kernel role or another catalogued module's role named in the module's files;
- warnings: a one-word role name of another owner written as a capitalised word (ordinary prose uses those too).

The module's frozen history (`migrations/`, `CHANGELOG.md`) is not read. The kernel's own side of the audit is
`scripts/check_kernel_purity.py`, which checks that the kernel names no module's role.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".txt", ".ts", ".tsx", ".js"}
SKIPPED_DIRS = {".git", "node_modules", "migrations", "dist", "out", "__pycache__", ".venv"}
SKIPPED_FILES = {"CHANGELOG.md"}
CATALOG_ROW = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|")


@dataclass
class Audit:
    """What the audit found: `errors` fail it, `warnings` need a human look."""

    module: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def catalogued_modules(kernel: Path | None, module_dir: Path) -> list[Path]:
    """The other catalogued modules' checkouts found beside this one (`../catalyst-<id>`), from the kernel's catalog
    (`framework/modules/catalog.md`) when this catalyst has it."""
    catalog = None
    if kernel is not None and (kernel.parent / "modules" / "catalog.md").is_file():
        catalog = (kernel.parent / "modules" / "catalog.md").read_text(encoding="utf-8")
    ids = [m.group(1) for line in (catalog or "").splitlines() if (m := CATALOG_ROW.match(line))]
    found = []
    for mid in ids:
        for d in (module_dir.parent / f"catalyst-{mid}", module_dir.parent / mid):
            if (d / "module.yaml").is_file() and d.resolve() != module_dir.resolve():
                found.append(d)
                break
    return found


def _files(module_dir: Path) -> list[Path]:
    out = []
    for f in module_dir.rglob("*"):
        rel = f.relative_to(module_dir)
        if f.is_file() and f.suffix in SUFFIXES and f.name not in SKIPPED_FILES and not set(rel.parts) & SKIPPED_DIRS:
            out.append(f)
    return sorted(out)


def audit(module_dir: Path, kernel: Path | None = None, others: list[Path] | None = None) -> Audit:
    """Audit the module checked out at `module_dir` (see the module docstring)."""
    from catalyst import command_groups, merge_table, roles
    from module_loader import load_module

    manifest = load_module(module_dir=module_dir)
    if manifest is None:
        return Audit(module_dir.name, errors=[f"{module_dir}: no readable module.yaml"])
    result = Audit(manifest.id)
    kernel_roles = roles.kernel_roles(kernel)
    kernel_ids = {str(r["id"]) for r in kernel_roles}
    own = set(manifest.commands)
    for r in manifest.roles:
        where = f"module.yaml: roles: {r.id!r}"
        if not r.declared:
            result.errors.append(f"{where} has no name: the grant form kernels before 0.130.0 took; declare the role")
        if r.id in kernel_ids:
            result.errors.append(f"{where} is the kernel's role: a module never names or manages it")
        for action in r.actions:
            if action.startswith("/") and action[1:].split()[0] not in own:
                result.errors.append(f"{where} grants {action}, which is not one of this module's commands")
    result.errors += [f"module.yaml: {p}" for p in merge_table.module_problems(manifest)]
    found_wrong = [*command_groups.module_problems(manifest, module_dir), command_groups.clash(manifest, [])]
    result.errors += [f"module.yaml: {p}" for p in found_wrong if p]
    patterns = [roles.name_patterns(kernel_roles, "the kernel")]
    others = catalogued_modules(kernel, module_dir) if others is None else others
    for other in others:
        m = load_module(module_dir=other)
        if m is not None and m.id != manifest.id:
            declared = [{"id": r.id, "name": r.name} for r in m.roles if r.declared]
            patterns.append(roles.name_patterns(declared, f"module {m.id}"))
    for f in _files(module_dir):
        rel = f.relative_to(module_dir).as_posix()
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found: list[tuple[int, str, str]] = []  # (line, how, label): a name may run across a line break
        for errors, warnings in patterns:
            found += [(n, "names", label) for rx, label in errors for n in roles.lines_matching(text, rx)]
            found += [(n, "mentions", label) for rx, label in warnings for n in roles.lines_matching(text, rx)]
        for n, how, label in sorted(found, key=lambda x: x[0]):
            (result.errors if how == "names" else result.warnings).append(f"{rel}:{n}: {how} {label}")
    return result
