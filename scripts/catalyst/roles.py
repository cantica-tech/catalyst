"""Who owns each role (fw-IDENTITY-000014, fw-IDENTITY-000020, REQ-000134).

The kernel's roles template holds the overarching roles, present in every criterion whatever its modules. A module
declares its own roles in `module.yaml` `roles` and never names, extends or manages a kernel role or another
module's. This module composes the two into the roles document `catalyst-users roles provision` takes, says what a
deployment's roles template (display only, fw-IDENTITY-000010) should hold, and reports a role held outside its
owner. It reads only; `migrate` writes the template and `check` reports.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

KERNEL = "kernel"
TEMPLATE = "templates/roles.template.json"
# The kernel's roles template as kernel 0.129.0 shipped it: some of its roles were one module's, which that module now
# declares itself (migration 0.130.0). Frozen history, read only to recognise those roles in an older criterion.
BEFORE_0_130 = "migrations/0.130.0/kernel-roles-before-0.130.0.json"
FOLDER = Path("IAM") / "roles" / "templates"


def _kernel_json(relative: str, kernel: Path | None) -> list[dict]:
    """The `roles` of one of the kernel's JSON files: from `kernel` when given, else the kernel this runs with."""
    text: str | None = None
    if kernel is not None and (kernel / relative).is_file():
        text = (kernel / relative).read_text(encoding="utf-8")
    if text is None:
        from catalyst import bundle

        text = bundle.kernel_text(relative)
    try:
        roles = json.loads(text or "{}").get("roles") or []
    except (ValueError, AttributeError):
        return []
    return [r for r in roles if isinstance(r, dict) and r.get("id")]


def kernel_roles(kernel: Path | None = None) -> list[dict]:
    """The kernel's overarching roles, as its roles template ships them."""
    return _kernel_json(TEMPLATE, kernel)


def former_kernel_ids(kernel: Path | None = None) -> set[str]:
    """The ids the kernel's template held before 0.130.0 and holds no more: roles a module now owns."""
    now = {str(r["id"]) for r in kernel_roles(kernel)}
    return {str(r["id"]) for r in _kernel_json(BEFORE_0_130, kernel)} - now


def former_kernel_names(kernel: Path | None = None) -> dict[str, str]:
    """Every role name the kernel's template held before 0.130.0, with its id (migration 0.106.0's slug fix)."""
    return {str(r["name"]): str(r["id"]) for r in _kernel_json(BEFORE_0_130, kernel) if r.get("name")}


def compose(modules: list[Any], kernel: list[dict]) -> tuple[list[dict], list[str]]:
    """The kernel's roles, then each module's own, in install order, each tagged with its `owner`; and what was left
    out, one line each: an entry in the grant form older modules used (no `name`), an entry naming a kernel role's
    id, and an id another module already declares (fw-IDENTITY-000020)."""
    roles = [{**copy.deepcopy(r), "owner": KERNEL} for r in kernel]
    owner = {str(r["id"]): KERNEL for r in roles}
    skipped: list[str] = []
    for m in modules:
        seen: set[str] = set()
        for role in getattr(m, "roles", None) or []:
            if role.id in seen:
                continue
            seen.add(role.id)
            held = owner.get(role.id)
            if not role.declared:
                skipped.append(
                    f"module {m.id}: role entry {role.id!r} has no name, the grant form kernels before 0.130.0 took; "
                    "a module declares its own roles and never extends another owner's (fw-IDENTITY-000020)"
                )
            elif held == KERNEL:
                skipped.append(
                    f"module {m.id}: {role.id!r} is the kernel's role; a module never names or manages it "
                    "(fw-IDENTITY-000020)"
                )
            elif held is not None and held != m.id:
                skipped.append(f"module {m.id}: role {role.id!r} is already module {held}'s; left out")
            else:
                owner[role.id] = m.id
                roles.append(
                    {
                        "name": role.name,
                        "id": role.id,
                        "owner": m.id,
                        "actions": list(role.actions),
                        "reconciliation": role.reconciliation,
                    }
                )
    return roles, skipped


def latest_template(root: Path) -> tuple[int, Path | None, list[dict]]:
    """The deployment's latest roles template: its version, its file and its roles."""
    held = [
        (int(m.group(1)), f)
        for f in (root / FOLDER).glob("TEMPLATE-ROLES-v*.json")
        if (m := re.search(r"-v(\d+)\.json$", f.name))
    ]
    n, path = max(held, default=(0, None))
    if path is None:
        return 0, None, []
    try:
        roles = json.loads(path.read_text(encoding="utf-8")).get("roles") or []
    except (OSError, ValueError, AttributeError):
        roles = []
    return n, path, [r for r in roles if isinstance(r, dict)]


def _pending_upgrade(modules: list[Any]) -> bool:
    """Whether an installed module still uses the grant form, so the roles it means to declare are not known yet."""
    return any(not r.declared for m in modules for r in getattr(m, "roles", None) or [])


def wanted_template(dep: Any, kernel: Path | None = None) -> list[dict]:
    """What the deployment's roles template should hold: the kernel's roles and its installed modules' roles, as
    their owners declare them, then the roles the criterion added itself, as it has them. A role the kernel used to
    hold is the criterion's own no longer: it stays only while an installed module has yet to declare its roles."""
    modules = list(dep.installed())
    composed, _ = compose(modules, kernel_roles(kernel))
    ids = {str(r["id"]) for r in composed}
    former = former_kernel_ids(kernel)
    keep_former = _pending_upgrade(modules)
    own = []
    for r in latest_template(dep.root)[2]:
        rid = str(r.get("id") or "")
        if not rid or rid in ids or r.get("owner"):
            continue  # an owner's role its owner no longer declares, or one not installed here
        if rid in former and not keep_former:
            continue
        own.append(r)
    return composed + own


def problems(dep: Any, kernel: Path | None = None) -> list[str]:
    """Each role of the deployment's roles template held outside its owner, one line each (for `catalyst check`)."""
    _, path, held = latest_template(dep.root)
    if path is None:
        return []
    modules = list(dep.installed())
    composed, _ = compose(modules, kernel_roles(kernel))
    by_id = {str(r["id"]): r for r in composed}
    former = former_kernel_ids(kernel)
    out: list[str] = []
    where = f"{FOLDER.as_posix()}/{path.name}"
    for r in held:
        rid, owner = str(r.get("id") or ""), r.get("owner")
        want = by_id.get(rid)
        if want is not None and owner is not None and owner != want["owner"]:
            out.append(f"{where}: role {rid!r} is {want['owner']}'s, not {owner}'s (fw-IDENTITY-000020)")
        elif want is None and owner is not None:
            out.append(f"{where}: role {rid!r} names {owner} as its owner, which declares no such role here")
        elif want is None and rid in former and not _pending_upgrade(modules):
            out.append(
                f"{where}: role {rid!r} was the kernel's before 0.130.0 and no installed module declares it "
                "(`catalyst sync apply`, migration 0.130.0)"
            )
    held_ids = {str(r.get("id")) for r in held}
    for rid, r in by_id.items():
        if rid not in held_ids:
            out.append(f"{where}: lacks {r['owner']}'s role {rid!r} (`catalyst sync apply`)")
    return out


def lines_matching(text: str, rx: re.Pattern[str]) -> list[int]:
    """The lines (from 1) where `rx` matches `text`, each once: a match may run across a line break, and is reported
    on the line it starts (BUG-000070)."""
    return sorted({text.count("\n", 0, m.start()) + 1 for m in rx.finditer(text)})


def name_patterns(
    roles: list[dict], owner: str
) -> tuple[list[tuple[re.Pattern[str], str]], list[tuple[re.Pattern[str], str]]]:
    """How text names the given roles of `owner`, for an audit (fw-IDENTITY-000020): errors for a role's id quoted
    (backticks or quotes) and for its name quoted or, when it has several words, written anywhere; warnings for a
    one-word name written as a capitalised word, which ordinary prose also uses."""
    errors: list[tuple[re.Pattern[str], str]] = []
    warnings: list[tuple[re.Pattern[str], str]] = []
    for r in roles:
        rid, name = str(r.get("id") or ""), str(r.get("name") or "")
        if rid:
            errors.append((re.compile(r"[`\"']" + re.escape(rid) + r"[`\"']"), f"{owner}'s role id '{rid}'"))
        if not name:
            continue
        label = f"{owner}'s role '{name}'"
        errors.append((re.compile(r"[`\"']" + re.escape(name) + r"[`\"']"), label))
        words = name.split()
        if len(words) > 1:
            # anywhere, its words split by any run of space, a line break included, and its plural (BUG-000070)
            spaced = r"\s+".join(re.escape(w) for w in words)
            errors.append((re.compile(r"(?<![\w-])" + spaced + r"s?(?![\w-])"), label))
        else:
            warnings.append((re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])"), label))
    return errors, warnings
