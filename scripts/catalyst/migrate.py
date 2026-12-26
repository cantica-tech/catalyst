"""`catalyst migrate` (roadmap R3.4, design G-43): what a deployment is
behind on, and the mechanical part of catching up.

Three kinds of step, in this order:

- `layout`: a legacy deployment (a `*.catalyst` pointer, an in-project
  `.criterion`, a symlink or a submodule) moves to catalyst's home store,
  as `catalyst move --to-home` does.
- `template`: a type whose deployed templates do not hold the template the
  kernel or its module ships today gets it as its next version, with a row
  in its catalog — the step the migrations ask for in prose ("add the
  kernel's template as its next version"). A template already held, as any
  version, is never added again: a team's own later version stays the
  latest.
- `reference`: a living Markdown file of the criterion that still names
  a path under `.criterion/`, the in-project place a criterion had before
  catalyst's home store, gets it rewritten to
  `$HOME/.catalyst/projects/<name>/criterion/` (fw-STRUCTURE-000037-yCNjAMXO). Every
  run looks, whatever the kernel: it is part of every future migration.
  History is left alone (the journal, the ledger, migration notes,
  DEPLOYMENT.md's dated lines, closed entities, superseded template
  versions), and so are the files a sync owns (fixed at their source) and the
  generated indexes. Any other mention (the folder alone, the
  `.criterion/<path>` notation, a bare `.criterion` naming the old layout),
  any in a rule document and any in a deployed definition (frozen, INV-23)
  are a person's: `judgment` steps.
- `journal`: the criterion files no journal entry names, because the catalyst
  that installed them journaled only a few (BUG-000107), get their first
  recorded state, once: `catalyst check` then reports a later hand edit to any.
  Only a file that is as git has it committed is recorded. One changed since,
  or never committed, and any found once this was done, was made by hand: a
  `judgment` step, since recording it here would hide who made it.
- `sections`: a flat `catalyst.toml` can be written in sections (REQ-000143).
  Offered, and taken only by `apply` with `sections`: a catalyst before
  0.139.0, or a tool that reads only the flat keys, finds no project in a
  sectioned file, and catalyst cannot see which ones open this project. A file
  that contradicts itself is reported and left as it is.
- `judgment`: each step a migration since the previous sync leaves to a
  person, listed, never taken. One whose outcome catalyst can read on disk
  (`checkable`: a definition's version, `IAM/landing.json`, no mention of the
  criterion's old place left) is listed only until it is done (BUG-000075).

`plan` changes nothing; `apply` takes the layout, journal, template and
reference steps, journaled, and lists the judgment ones again. `decline` records a module
template the person does not want in `modules/declined.json`, by its text's
hash: `plan` stops offering that template, and offers the module's next one.
`keep` records there a line naming `.criterion` that a person keeps as written,
such as an example a check must match, by its file and its text: `plan` stops
listing it and `apply` leaves it, until the line changes (BUG-000106).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import project_file
from catalyst import compose, journal, proc
from catalyst.deployment import Deployment, load

# a migration's step that adds a template as the next version: catalyst does it (`template` steps)
# the judgment steps whose outcome is on disk (BUG-000075): a definition moved, the landing policy chosen, the
# mentions of the criterion's old place settled
DEFINITION_MIGRATE = re.compile(r"`catalyst definition migrate ([\w-]+) (\d+)`")
LANDING_INIT = re.compile(r"`catalyst landing init\b")
OLD_PLACE = "catalyst: the criterion's old place"
TEMPLATE_STEP = re.compile(r"templates/[\w.-]+\.template\.md`? as (?:its|the) next version")
JUDGMENT = re.compile(r"^\d+\.\s+\*\*Judgment(?:,\s*([^*:]*))?:?\*\*:?\s*(.*)$")
CATALOG_ROW = re.compile(r"^\| v(\d+) \|")
DECLINED = "modules/declined.json"
# a path under the criterion's old in-project place (a name follows the slash), and any other mention of it: the
# folder alone, or the notation (`.criterion/<path>`). Not `~/.criterion`, `x.criterion`, `a/.criterion` or
# `<branch>.criterion`: other things.
OLD_PATH = re.compile(r"(?<![\w~./>-])\.criterion/(?=[\w.])")
OLD_BARE = re.compile(r"(?<![\w~./>-])\.criterion(?![\w-]|/[\w.])")
# a dated history line of DEPLOYMENT.md: what was done then, kept as it was written
DATED = re.compile(r"^\s*(?:[-*]|\|)\s*\d{4}-\d{2}-\d{2}\b")
# what the entry recording an older install's files is about: a criterion whose journal has one is done with it
FIRST_RECORD = "files the install did not journal"
# written by every `init`, and named in its entry only by one that journals all it installs (BUG-000107)
INSTALLED = "INVARIANTS.md"
# folders that hold history or no prose: the git store, the ledger, the runtime, migration notes, the journal
HISTORY = {".git", ".ledger", "bin", ".venv", "migrations", "journal"}


class MigrateError(Exception):
    pass


@dataclass
class Step:
    kind: str  # layout, journal, template, identity, reference, sections, judgment
    target: str  # what it is about: the project, a templates folder, a migration file
    detail: str
    auto: bool  # whether `apply` takes it
    source: str | None = None  # the migration that asks for it (judgment)
    type: str | None = None  # a module type's prefix (a template step the person opts into)
    taken: bool = False  # `apply` took it
    checkable: bool = False  # a judgment step whose outcome catalyst reads on disk: listed only until it is done


@dataclass
class Plan:
    project: str
    criterion: str | None
    kernel: str | None
    since: str | None  # the kernel before the last sync: judgment steps are listed from there
    steps: list[Step] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {**{k: v for k, v in asdict(self).items() if k != "steps"}, "steps": [asdict(s) for s in self.steps]}


def kernel_dir(path: Path, tmp: Path) -> Path:
    """A kernel release as a directory: `framework/kernel` of a checkout, a
    release's kernel directory, or its zip (extracted under `tmp`)."""
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            zf.extractall(tmp / "kernel")
        found = next((p.parent for p in sorted((tmp / "kernel").rglob("rules-of-rules.template.md"))), None)
        if found is None:
            raise MigrateError(f"{path} holds no catalyst kernel")
        return found
    if not (path / "rules-of-rules.template.md").is_file():
        raise MigrateError(f"{path} is not a catalyst kernel (framework/kernel or a kernel release)")
    return path


def _versions(folder: Path) -> dict[int, Path]:
    out = {}
    for p in folder.glob("TEMPLATE-*-v*.*"):
        m = re.search(r"-v(\d+)\.\w+$", p.name)
        if m:
            out[int(m.group(1))] = p
    return out


def _norm(text: str, params: compose.Params | None) -> str:
    """A template's text as a seeded copy reads: a version copied raw from the
    kernel (its notice and placeholders kept) counts as the same template."""
    if params is not None:
        text = compose.sign_meta_ids(compose.resolve(compose.strip_notice(text), params), params.userid)
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def _wanted(dep: Deployment, kernel: Path | None) -> list[tuple[Path, str, str, str, str | None]]:
    """Each templates folder the deployment keeps, with the template's name,
    the text a deployment made today would hold, where that comes from, and
    the module type's prefix (None for a kernel type)."""
    from catalyst import generate, init as init_mod

    root = dep.root
    params = compose.deployed_params(root, dep.module.id if dep.module else "")
    out: list[tuple[Path, str, str, str, str | None]] = []
    if kernel is not None:
        for rel, (name, src) in init_mod.KERNEL_TYPES.items():
            folder = root / rel / "templates"
            if folder.is_dir() and (kernel / "templates" / src).is_file():
                text = init_mod.seeded_text(kernel / "templates" / src, params)
                out.append((folder, name, text, f"kernel templates/{src}", None))
    for manifest in dep.installed():
        tree = root / "modules" / manifest.id
        for etd in sorted(manifest.entity_types.values(), key=lambda e: e.id_prefix):
            folder_dir = dep.folder(etd)
            if folder_dir is None or not (folder_dir / "templates").is_dir():
                continue
            name, item, _ = init_mod.type_templates(tree, manifest, etd)
            if item is not None and item.is_file():
                text = init_mod.seeded_text(item, params)
                where = f"module {manifest.id} {item.relative_to(tree).as_posix()}"
            elif etd.generated and etd.naming != "free-form":
                text, where = generate.template(etd), f"module {manifest.id} (generated {etd.id_prefix} template)"
            else:
                continue
            out.append((folder_dir / "templates", name, text, where, etd.id_prefix))
    return out


def _declined_doc(root: Path) -> dict:
    """`modules/declined.json`: the module templates declined (`templates`) and the lines naming `.criterion` kept
    (`references`)."""
    path = root / DECLINED
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise MigrateError(f"{DECLINED} is not JSON ({exc})") from None
    if not isinstance(doc, dict):
        raise MigrateError(f"{DECLINED} is not a JSON object")
    return doc


def _declined(root: Path) -> list[dict]:
    return list(_declined_doc(root).get("templates") or [])


def _kept(root: Path) -> list[dict]:
    """The lines a person keeps as written, each `{"file", "line", ...}` (BUG-000106)."""
    return list(_declined_doc(root).get("references") or [])


def _write_doc(root: Path, key: str, rows: list[dict]) -> Path:
    """Write one part of `modules/declined.json`, keeping the other."""
    doc = _declined_doc(root)
    doc[key] = rows
    # `templates` first, as the file always began; a part never written stays out
    out = {k: doc[k] for k in ("templates", "references") if k == key or doc.get(k)}
    out.update({k: v for k, v in doc.items() if k not in ("templates", "references")})
    path = root / DECLINED
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return path


def _write_declined(root: Path, rows: list[dict]) -> Path:
    return _write_doc(root, "templates", rows)


def _template_steps(dep: Deployment, kernel: Path | None, declined: bool = False) -> list[tuple[Step, Path, str, str]]:
    """The template steps; a module template the person declined (the same
    text) only when `declined`."""
    steps = []
    params = compose.deployed_params(dep.root, dep.module.id if dep.module else "")
    refused = {(d.get("template"), d.get("sha256")) for d in _declined(dep.root)}
    for folder, name, text, where, prefix in _wanted(dep, kernel):
        held = _versions(folder)
        if any(_norm(p.read_text(encoding="utf-8"), params) == _norm(text, params) for p in held.values()):
            continue
        if prefix is not None and not declined and (name, _digest(text, params)) in refused:
            continue
        n = max(held, default=0) + 1
        rel = folder.relative_to(dep.root).as_posix()
        target = f"{rel}/TEMPLATE-{name}-v{n}.md"
        if prefix is None:  # the kernel's migrations require it wherever templates are kept
            step = Step("template", target, f"add {where} as {name}'s v{n}", True)
        else:  # a module's are optional (its migrations say so): the person opts in, per type
            step = Step(
                "template",
                target,
                f"add {where} as {name}'s v{n} (optional: `catalyst migrate --apply --template {prefix}`)",
                False,
                type=prefix,
            )
        steps.append((step, folder, name, text))
    return steps


def _digest(text: str, params: compose.Params | None) -> str:
    return hashlib.sha256(_norm(text, params).encode("utf-8")).hexdigest()


# --- people out of the criterion (migration 0.106.0, design 29) ---------------------------
# Roles the kernel's template gained after a deployment was made, added once to its roles template (migration
# 0.109.0): never again once any version it holds has had one, so a team that removes it is not overridden.
ADDED_KERNEL_ROLES = {
    "criterion-admin": {
        "name": "Criterion Admin",
        "id": "criterion-admin",
        "scope": "criterion",
        "actions": ["*"],
        "reconciliation": "full",
    },
}


def _kernel_role_ids(kernel: Path | None) -> dict[str, str]:
    """Every name a kernel role had, with its id: those kernel 0.129.0 shipped, then the kernel's own now."""
    from catalyst import roles

    return {
        **roles.former_kernel_names(kernel),
        **{str(r["name"]): str(r["id"]) for r in roles.kernel_roles(kernel) if r.get("name")},
    }


def _role_entry(role: dict, ids: dict[str, str]) -> dict:
    """A kept role for the display template: the kernel's id for a kernel role, else its own (provider_role, slug)."""
    from catalyst import provider

    own = role.get("id") or role.get("provider_role")
    rid = str(own) if own else ids.get(str(role["name"])) or provider.role_id(role)
    return {
        "name": role["name"],
        "id": rid,
        **{k: v for k, v in role.items() if k not in ("name", "id", "provider_role")},
    }


def _latest_roles_template(folder: Path) -> tuple[int, Path | None]:
    held = [
        (int(m.group(1)), f)
        for f in folder.glob("TEMPLATE-ROLES-v*.json")
        if (m := re.search(r"-v(\d+)\.json$", f.name))
    ]
    return max(held, default=(0, None))


def _misnamed_roles(dep: Deployment, ids: dict[str, str]) -> list[dict] | None:
    """The latest roles template with the kernel's ids where 0.106.0's migration slugged a kernel role's name
    (BUG-000031), or None when it needs no correction."""
    import json

    _, latest = _latest_roles_template(dep.root / "IAM" / "roles" / "templates")
    if latest is None or not (dep.root / "IAM" / "roles" / "roles.retired.json").is_file():
        return None
    try:
        roles = json.loads(latest.read_text(encoding="utf-8")).get("roles") or []
    except (OSError, ValueError, AttributeError):
        return None
    fixed = [
        {**r, "id": ids[r["name"]]}
        if isinstance(r, dict) and r.get("name") in ids and r.get("id") != ids[r["name"]]
        else r
        for r in roles
    ]
    return fixed if fixed != roles else None


def _absent_kernel_roles(dep: Deployment, kernel: Path | None) -> tuple[list[dict], list[dict]]:
    """The roles of `ADDED_KERNEL_ROLES` that no version of the deployment's roles template has ever held (as the
    kernel's template has them, else as listed here), and its latest version's roles; nothing without a roles
    template."""
    import json

    folder = dep.root / "IAM" / "roles" / "templates"
    _, latest = _latest_roles_template(folder)
    if latest is None:
        return [], []
    held: set[str] = set()
    for f in folder.glob("TEMPLATE-ROLES-v*.json"):
        try:
            held |= {str(r.get("id")) for r in json.loads(f.read_text(encoding="utf-8")).get("roles") or []}
        except (OSError, ValueError, AttributeError):
            continue
    try:
        current = json.loads(latest.read_text(encoding="utf-8")).get("roles") or []
    except (OSError, ValueError, AttributeError):
        current = []
    try:
        shipped = json.loads((kernel / "templates" / "roles.template.json").read_text(encoding="utf-8"))["roles"]  # type: ignore[operator]
    except (TypeError, OSError, ValueError, KeyError):
        shipped = list(ADDED_KERNEL_ROLES.values())
    wanted = {str(r.get("id")): r for r in shipped if str(r.get("id")) in ADDED_KERNEL_ROLES}
    return [r for rid, r in wanted.items() if rid not in held], list(current)


def _write_roles_template(folder: Path, roles: list[dict], stamp: str, note: str) -> list[Path]:
    import json

    folder.mkdir(parents=True, exist_ok=True)
    n = _latest_roles_template(folder)[0] + 1
    file = folder / f"TEMPLATE-ROLES-v{n}.json"
    file.write_text(json.dumps({"roles": roles}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    catalog = folder / "templates-role.md"
    rows = (
        catalog.read_text(encoding="utf-8")
        if catalog.is_file()
        else "# `ROLES` templates — catalog\n\n| Version | File | Timestamp | Notes |\n|---|---|---|---|\n"
    )
    catalog.write_text(rows.rstrip("\n") + f"\n| v{n} | `{file.name}` | {stamp} | {note} |\n", encoding="utf-8")
    return [file, catalog]


def _identity_step(dep: Deployment) -> Step | None:
    """What a deployment still holds of people that catalyst-users now holds: a registry to retire, a
    `catalyst.toml` pointer to move into `IAM/identity.json`, the groups templates to add."""
    from catalyst import provider

    iam = dep.root / "IAM"
    parts = []
    if not (dep.root / provider.POINTER).is_file() and (dep.pointer or {}).get("identity_issuer"):
        parts.append("write IAM/identity.json from catalyst.toml's identity_* keys")
    own = provider.read_pointer(dep.root)
    if own is not None and provider.normalised(own) != own:
        parts.append("name IAM/identity.json's provider by its issuer instead of url and realm (migration 0.120.0)")
    for kept in ("users/users.json", "roles/roles.json"):
        if (iam / kept).is_file():
            parts.append(f"retire IAM/{kept} as {kept.split('/')[1].replace('.json', '.retired.json')}")
    if (iam / "roles" / "roles.json").is_file():
        parts.append("keep its roles as the roles template's next version (display names and ids)")
    if not (iam / "groups" / "templates").is_dir():
        parts.append("add the groups templates")
    if _misnamed_roles(dep, _kernel_role_ids(None)) is not None:
        parts.append("give the roles template's kernel roles the kernel's ids, as the provider's (BUG-000031)")
    absent, _ = _absent_kernel_roles(dep, None)
    if absent:
        names = ", ".join(str(r["name"]) for r in absent)
        parts.append(f"add the kernel's {names} role to the roles template (migration 0.109.0)")
    if _owned_roles(dep, None) is not None:
        parts.append(
            "hold each role under its owner in the roles template: the kernel's, its modules' (migration 0.130.0)"
        )
    return Step("identity", "IAM", "; ".join(parts), True) if parts else None


def _owned_roles(dep: Deployment, kernel: Path | None) -> list[dict] | None:
    """The roles template the deployment should hold, each role under its owner (fw-IDENTITY-000020, migration
    0.130.0), or None when its latest version already does, or it has none."""
    from catalyst import roles

    _, latest, held = roles.latest_template(dep.root)
    if latest is None:
        return None
    wanted = roles.wanted_template(dep, kernel)
    return None if wanted == held else wanted


def _take_identity(dep: Deployment, kernel: Path | None, stamp: str) -> tuple[list[Path], list[str]]:
    import json

    from catalyst import provider

    iam = dep.root / "IAM"
    touched: list[Path] = []
    done: list[str] = []
    toml = project_file.find(dep.project_root) if not dep.standalone else None
    data = project_file.read(toml) if toml is not None else {}
    if not (dep.root / provider.POINTER).is_file() and data.get("identity_issuer"):
        doc = {"provider": "keycloak", "issuer": str(data["identity_issuer"]).rstrip("/")}
        if data.get("identity_client"):
            doc["client"] = data["identity_client"]
        (dep.root / provider.POINTER).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        touched.append(dep.root / provider.POINTER)
        for key in ("identity", "identity_issuer", "identity_client"):
            data.pop(key, None)
        if toml is not None:
            project_file.write(toml, data)
        done.append(f"wrote IAM/identity.json ({doc['issuer']}); catalyst.toml's identity keys removed")
    own = provider.read_pointer(dep.root)
    if own is not None and provider.normalised(own) != own:  # one shape (migration 0.120.0, BUG-000057)
        doc = provider.normalised(own)
        (dep.root / provider.POINTER).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        touched.append(dep.root / provider.POINTER)
        done.append(f"IAM/identity.json names its provider by its issuer ({doc['issuer']})")
    ids = _kernel_role_ids(kernel)
    roles = iam / "roles" / "roles.json"
    if roles.is_file():
        try:
            listed = json.loads(roles.read_text(encoding="utf-8")).get("roles") or []
        except (OSError, ValueError, AttributeError):
            listed = []
        kept_roles = [_role_entry(r, ids) for r in listed if isinstance(r, dict) and r.get("name")]
        written = _write_roles_template(
            iam / "roles" / "templates", kept_roles, stamp, "The deployment's roles, for display (migration 0.106.0)."
        )
        touched += written
        done.append(f"kept the deployment's {len(kept_roles)} role(s) as {written[0].name} (display only)")
    for kept in ("users", "roles"):
        old = iam / kept / f"{kept}.json"
        if old.is_file():
            new = old.with_name(f"{kept}.retired.json")
            old.rename(new)
            touched += [old, new]
            done.append(f"retired IAM/{kept}/{kept}.json as {new.name}")
    groups = iam / "groups" / "templates"
    if not groups.is_dir():
        groups.mkdir(parents=True)
        src = (kernel / "templates" / "groups.template.json") if kernel else None
        text = src.read_text(encoding="utf-8") if src and src.is_file() else '{\n  "groups": []\n}\n'
        (groups / "TEMPLATE-GROUPS-v1.json").write_text(text, encoding="utf-8")
        (groups / "templates-group.md").write_text(
            f"# `GROUPS` templates — catalog\n\n| Version | File | Timestamp | Notes |\n|---|---|---|---|\n| v1 | `TEMPLATE-GROUPS-v1.json` | {stamp} | Initial version (migration 0.106.0). |\n",
            encoding="utf-8",
        )
        (groups / "README.md").write_text(
            "# `groups` templates\n\nHow groups are shown (fw-IDENTITY-000010): display only.\n", encoding="utf-8"
        )
        touched += [groups / "TEMPLATE-GROUPS-v1.json", groups / "templates-group.md", groups / "README.md"]
        done.append("added the groups templates")
    fixed = _misnamed_roles(dep, ids)
    if fixed is not None:  # migrated by 0.106.0, which slugged the kernel roles' names (BUG-000031)
        written = _write_roles_template(
            iam / "roles" / "templates", fixed, stamp, "The kernel roles under the kernel's ids (BUG-000031)."
        )
        touched += written
        done.append(f"gave the kernel roles the kernel's ids in {written[0].name}")
    absent, current = _absent_kernel_roles(dep, kernel)
    if absent:
        names = ", ".join(str(r["name"]) for r in absent)
        written = _write_roles_template(
            iam / "roles" / "templates", current + absent, stamp, f"The kernel's {names} role (migration 0.109.0)."
        )
        touched += written
        done.append(f"added the kernel's {names} role to the roles template as {written[0].name}")
    owned = _owned_roles(dep, kernel)
    if owned is not None:
        written = _write_roles_template(
            iam / "roles" / "templates",
            owned,
            stamp,
            "Each role under its owner: the kernel's overarching roles, then the installed modules' (migration 0.130.0).",
        )
        touched += written
        done.append(f"held each role under its owner in {written[0].name} (migration 0.130.0)")
    return touched, done


def new_place(name: str) -> str:
    """Where the criterion of project `name` lives: what a path under `.criterion/` becomes."""
    return f"$HOME/.catalyst/projects/{name}/criterion/"


def _living(dep: Deployment) -> list[tuple[Path, str | None]]:
    """The criterion's living Markdown files, each with why catalyst may not rewrite their paths, None when it may: a
    rule document's words are a person's to change, and a deployed definition is frozen (INV-23). Not living: history
    (`HISTORY` folders, closed entities, superseded template versions and template catalogs), the files a sync owns
    (the invariants, the kernel documents copied or composed, the module trees) and the generated indexes. The walk
    never enters a `HISTORY` folder or a module tree, and never follows a symlink."""
    from catalyst import sync
    from catalyst.corpus import load_corpus

    root = dep.root
    owned = {root / n for n in ("INVARIANTS.md", "INVARIANTS.module.md", *sync.VERBATIM, *compose.DOCUMENTS)}
    corpus = load_corpus(dep)
    for prefix, arts in corpus.by_prefix.items():
        etd = dep.etds.get(prefix)
        folder = dep.folder(etd) if etd else None
        if folder is not None:
            owned.add(folder / f"{folder.name}.md")  # its index, regenerated from the entities
        states = {s.lower() for s in etd.workflow.closed_states} if etd else set()
        for art in arts:
            m = re.match(r"[\s*`_]*([A-Za-z][A-Za-z -]*[A-Za-z])", art.get("Status") or "")
            if m and m.group(1).lower() in states:
                owned.add(art.file)
    out: list[tuple[Path, str | None]] = []
    found: list[Path] = []
    for here, dirs, files in os.walk(root):
        top = Path(here) == root / "modules"
        dirs[:] = [] if top else [d for d in dirs if d not in HISTORY]
        found += [Path(here) / f for f in files if f.endswith(".md")]
    for path in sorted(found):
        rel = path.relative_to(root).parts
        if path in owned:
            continue
        if rel[-1].startswith("templates-"):
            continue  # a templates catalog: one row per version, as it was added
        versions = _versions(path.parent) if path.name.startswith("TEMPLATE-") else {}
        if versions and versions[max(versions)] != path:
            continue  # a superseded template version
        if rel[0] == "rules":
            out.append((path, "names `.criterion` in a rule's words"))
        elif rel[0] == "definitions":
            kind = path.stem
            out.append(
                (path, f"is a deployed definition, frozen (INV-23): `catalyst definition migrate {kind} <version>`")
            )
        else:
            out.append((path, None))
    return out


def _reference_steps(dep: Deployment, name: str | None) -> list[tuple[Step, Path]]:
    """A `reference` step for each living file naming a path under `.criterion/` (taken by `--apply`), and a
    `judgment` step for each one naming `.criterion` bare, or at all in a rule document (listed, never taken)."""
    if not name:
        return []
    kept = _kept_lines(dep.root)
    steps: list[tuple[Step, Path]] = []
    for path, frozen in _living(dep):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if ".criterion" not in text:
            continue
        rel = path.relative_to(dep.root).as_posix()
        dated = rel == "DEPLOYMENT.md"
        paths, bare = [], []
        for n, line in enumerate(text.splitlines(), 1):
            if (dated and DATED.match(line)) or (rel, line) in kept:
                continue
            if OLD_PATH.search(line):
                (bare if frozen else paths).append(n)
            if OLD_BARE.search(line):
                bare.append(n)
        if paths:
            detail = f"rewrite the path(s) under `.criterion/` to `{new_place(name)}` (line(s) {_lines(paths)})"
            steps.append((Step("reference", rel, detail, True), path))
        if bare:
            if frozen and frozen.startswith("is a deployed definition"):
                detail = (
                    f"{rel} names `.criterion` (line(s) {_lines(bare)}) and {frozen}, to a version naming "
                    f"`{new_place(name)}` when the kernel has one"
                )
            else:
                detail = (
                    f"{rel} {frozen or 'names `.criterion`'} (line(s) {_lines(bare)}): reword it to the "
                    f"criterion's place, `{new_place(name)}`, or keep it where it describes the old layout"
                )
            # checkable: it is listed while the file names `.criterion` (BUG-000075)
            steps.append((Step("judgment", rel, detail, False, OLD_PLACE, checkable=True), path))
    return steps


def _kept_lines(root: Path) -> set[tuple[str, str]]:
    """The kept lines as (file, text) pairs: a line is kept while its text is unchanged."""
    return {(str(k.get("file")), str(k.get("line"))) for k in _kept(root) if k.get("file") and "line" in k}


def keep(project: Path, actor: str, intent: list[str], specs: set[str]) -> list[str]:
    """Record the lines naming `.criterion` that `specs` names (`<file>`: every such line the file has now;
    `<file>:<n>[,<n>…]`: those lines), file paths relative to the criterion, as kept as written, journaled:
    `plan` stops listing them and `apply` leaves them while their text is unchanged (BUG-000106)."""
    dep = load(project)
    rows = _kept(dep.root)
    have = {(str(r.get("file")), str(r.get("line"))) for r in rows}
    done: list[str] = []
    for spec in sorted(specs):
        rel, _, numbers = spec.partition(":") if re.search(r":[\d,]+$", spec) else (spec, "", "")
        path = (dep.root / rel).resolve()
        if not path.is_relative_to(dep.root.resolve()) or not path.is_file():
            raise MigrateError(f"{rel} is not a file of the criterion")
        rel = path.relative_to(dep.root.resolve()).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        naming = {n for n, line in enumerate(lines, 1) if OLD_PATH.search(line) or OLD_BARE.search(line)}
        wanted = {int(n) for n in numbers.split(",") if n} if numbers else naming
        for n in sorted(wanted):
            if n not in naming:
                raise MigrateError(f"{rel}:{n} names no `.criterion`: nothing to keep")
        for n in sorted(wanted):
            if (rel, lines[n - 1]) in have:
                continue
            rows.append({"file": rel, "line": lines[n - 1], "date": datetime.date.today().isoformat(), "by": actor})
            have.add((rel, lines[n - 1]))
            done.append(f"kept {rel}:{n} as written")
    if not done:
        raise MigrateError(f"nothing new to keep in {', '.join(sorted(specs))}")
    path = _write_doc(dep.root, "references", rows)
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst migrate --keep",
            action="update",
            artifact=f"kernel {(dep.root / 'version.txt').read_text(encoding='utf-8').strip()}",
            targets=[],
            intent=intent or [f"kept as written: {', '.join(d[5:-11] for d in done)}"],
            files=[str(path)],
            actor=actor,
            tier="chore",
        ),
    )
    return done


def _lines(numbers: list[int]) -> str:
    return ", ".join(str(n) for n in dict.fromkeys(numbers))


def _take_references(dep: Deployment, name: str) -> tuple[list[Path], list[str]]:
    """Rewrite each living file's paths under `.criterion/` (DEPLOYMENT.md's dated lines kept); the files
    changed and what was done."""
    touched: list[Path] = []
    said: list[str] = []
    kept = _kept_lines(dep.root)
    for step, path in _reference_steps(dep, name):
        if step.kind != "reference":
            continue
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        keep = step.target == "DEPLOYMENT.md"
        count = 0
        for i, line in enumerate(lines):
            if (keep and DATED.match(line)) or (step.target, line.rstrip("\r\n")) in kept:
                continue
            lines[i], n = OLD_PATH.subn(new_place(name), line)
            count += n
        if count:
            path.write_text("".join(lines), encoding="utf-8")
            touched.append(path)
            said.append(f"rewrote {count} path(s) under .criterion/ in {step.target}")
    return touched, said


@dataclass
class _Unnamed:
    """The criterion files no journal entry names."""

    committed: list[str] = field(default_factory=list)  # as the last commit (or the shared version) has them
    by_hand: list[str] = field(default_factory=list)  # changed or removed since, or never committed
    due: bool = False  # the install did not journal its files, and no migrate has recorded them yet


def _unnamed(dep: Deployment) -> _Unnamed:
    """The files of the criterion's working copy that no journal entry names, the journal itself and the install
    ledger aside. None for a criterion kept in the product's own git history: it moves to the home store first."""
    from catalyst.init import LEDGER

    root = dep.root
    top = proc.git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
        return _Unnamed()

    def listed(*args: str) -> list[str]:
        """The NUL-separated rows a git command prints."""
        res = proc.git(root, *args)
        if res.returncode != 0:
            raise MigrateError(f"git {args[0]} failed in {root}: {res.stderr.strip()}")
        return [row for row in res.stdout.split("\0") if row]

    named = set(journal.last_after(dep))

    def counts(rel: str) -> bool:
        """Whether a file belongs in the journal and is not in it."""
        inside = rel.startswith((f"{LEDGER}/", f"{journal.SHARDS}/")) or rel == journal.LEGACY
        return not inside and rel.rsplit("/", 1)[-1] not in journal.NOISE and journal.WC + rel not in named

    held: dict[str, str | None] = {}  # path -> the blob git, or the server it is shared through, holds
    if journal.has_commit(root):
        for row in listed("ls-tree", "-r", "-z", "HEAD"):
            meta, rel = row.split("\t", 1)
            if meta.split()[1] == "blob" and counts(rel):
                held[rel] = meta.split()[2]
    for rel in listed("ls-files", "--cached", "--others", "--exclude-standard", "-z"):
        if rel not in held and counts(rel):
            held[rel] = journal.head_blob(root, rel)
    now = journal.current_hashes(root, sorted(held))
    out = _Unnamed(due=not _first_recorded(dep))
    for rel, blob in now.items():
        (out.committed if blob and blob == held[rel] else out.by_hand).append(rel)
    return out


def _first_recorded(dep: Deployment) -> bool:
    """Whether the install's files were journaled: by the install itself, or by a `journal` step since."""
    for _, entry, _ in journal.read(dep):
        if not entry:
            continue
        if entry.get("command") == "catalyst migrate" and entry.get("artifact") == FIRST_RECORD:
            return True
        if entry.get("command") == "catalyst init" and any(
            isinstance(f, dict) and f.get("path") == journal.WC + INSTALLED for f in entry.get("files") or []
        ):
            return True
    return False


def _changed_in_git(root: Path, rels: list[str]) -> list[str]:
    """Those of `rels` a commit changed after they were added: someone did, and the journal does not say who."""
    res = proc.git(root, "log", "--no-merges", "--no-renames", "--diff-filter=M", "--format=", "--name-only", "-z")
    changed = set(res.stdout.replace("\n", "\0").split("\0")) if res.returncode == 0 else set()
    return [r for r in rels if r in changed]


def _some(rels: list[str], most: int = 5) -> str:
    """The first of `rels`, and how many more there are."""
    return ", ".join(rels[:most]) + (f" and {len(rels) - most} more" if len(rels) > most else "")


def _journal_steps(dep: Deployment) -> list[Step]:
    """The `journal` step for the files an older install left out of the journal, and the `judgment` step for those
    a person made or changed by hand."""
    found = _unnamed(dep)
    steps = []
    by_hand = found.by_hand if found.due else sorted(found.committed + found.by_hand)
    if found.due and found.committed:
        changed = _changed_in_git(dep.root, found.committed)
        detail = f"record {len(found.committed)} file(s) of the criterion the journal does not name, as committed"
        if changed:
            detail += f"; git changed {len(changed)} after adding, and the journal cannot say who: {_some(changed)}"
        steps.append(Step("journal", "development/journal", detail, True))
    if by_hand:
        detail = (
            f"{len(by_hand)} file(s) changed or added by hand are not in the journal: {_some(by_hand)}. Whoever did "
            "records each (`catalyst journal append`) or reverts it"
        )
        steps.append(Step("judgment", "development/journal", detail, False, checkable=True))
    return steps


def _take_journal(dep: Deployment, actor: str) -> list[str]:
    """Give the files an older install did not journal their first recorded state, once, in an entry of their own;
    what was done."""
    found = _unnamed(dep)
    if not found.due or not found.committed:
        return []
    changed = _changed_in_git(dep.root, found.committed)
    intent = [
        "Record the first state of the files installed by a catalyst that did not journal them (BUG-000107), as "
        "committed today. Who changed them before this entry is not known to the journal."
    ]
    if changed:
        intent.append(f"Changed in git after they were added, by whom only git may say: {', '.join(changed)}.")
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst migrate",
            action="update",
            artifact=FIRST_RECORD,
            targets=[],
            intent=intent,
            files=[str(dep.root / rel) for rel in found.committed],
            actor=actor,
            tier="chore",
            allow_unchanged=True,
        ),
    )
    return [f"recorded the first state of {len(found.committed)} file(s) the journal did not name"]


def _sections_step(dep: Deployment) -> tuple[Step, Path] | None:
    """The step that writes a flat `catalyst.toml` in sections, a person's to ask for, and the file; None when it is
    in sections already, or a legacy pointer (whose move writes sections)."""
    path = project_file.find(dep.project_root) if not dep.standalone else None
    if path is None or not project_file.is_flat(path):
        return None
    problems = _section_problems(dep, path)
    if problems:
        detail = f"{path.name} cannot be written in sections yet: {'; '.join(problems)}"
    else:
        lost = project_file.comments(path)
        detail = (
            f"write {path.name} in sections, once every catalyst (0.139.0 or later) and tool that opens this project "
            "reads them (optional: `catalyst migrate --apply --sections`)"
            + (f"; its {lost} comment line(s) are not kept" if lost else "")
        )
    return Step("sections", path.name, detail, False), path


def _section_problems(dep: Deployment, path: Path) -> list[str]:
    """`project_file.section_problems` of `path`, with whether the criterion has a git remote."""
    from catalyst import proc

    return project_file.section_problems(path, bool(proc.git(dep.root, "remote").stdout.strip()))


def _since(dep: Deployment, current: str) -> str | None:
    """The kernel this deployment was at before its last sync, from the
    journal's sync entries; None when the journal names none."""
    seen: list[str] = []
    for _, entry, _ in journal.read(dep):
        if not entry or entry.get("action") != "sync":
            continue
        m = re.match(r"kernel (\d+\.\d+\.\d+)", str(entry.get("artifact") or ""))
        if m and (not seen or seen[-1] != m.group(1)):
            seen.append(m.group(1))
    older = [v for v in seen if _vt(v) < _vt(current)]
    return older[-1] if older else None


def _vt(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def _done(dep: Deployment, text: str, references: bool) -> bool | None:
    """Whether a judgment step's outcome is on disk: True when done, False when not yet, None when catalyst cannot
    tell (BUG-000075). `references`: whether a living file still names the criterion's old place."""
    from catalyst.admin import definition_version
    from catalyst.landing import LANDING

    wanted = DEFINITION_MIGRATE.findall(text)
    if wanted:
        return all(definition_version(dep, entity) >= int(version) for entity, version in wanted)
    if LANDING_INIT.search(text):
        return (dep.root / LANDING).is_file()
    if OLD_PLACE in text:
        return not references
    return None


def _judgment_steps(
    dep: Deployment, kernel: Path | None, since: str | None, current: str, references: bool = False
) -> list[Step]:
    """Each step left to a person by a migration in (since, current], kernel's then each module's; one whose
    outcome is on disk and done is left out, the others say whether catalyst can tell (`checkable`)."""
    from catalyst import sync

    if since is None:
        return []
    from catalyst import modules

    indexes = [(kernel / "migrations" if kernel else None, "kernel")]
    indexes += [(dep.root / "modules" / m.id / "migrations", m.id) for m in dep.installed()]
    moves = {e["id"]: e.get("history") or [] for e in modules.read_record(dep.root)}
    steps = []
    for folder, owner in indexes:
        if folder is None:
            continue
        top = current if owner == "kernel" else "999.0.0"
        # a module migration naming its release is due when a move recorded since `since` crossed it (BUG-000042)
        crossed = {
            m["file"]
            for h in moves.get(owner, [])
            if isinstance(h, dict) and (not h.get("kernel") or _vt(str(h["kernel"])) > _vt(since))
            for m in sync.module_migrations(folder / "migrations.md", "999.0.0", "0.0.0", h.get("from"), h.get("to"))
        }
        # a migration applies when its target is past `since`, whatever version it starts from
        for m in sync.migrations(folder / "migrations.md", "0.0.0", top, owner):
            if owner != "kernel" and sync.MODULE_RELEASE.search(m["summary"]):
                if m["file"] not in crossed:
                    continue
            elif _vt(m["to"]) <= _vt(since):
                continue
            doc = folder / m["file"]
            if not doc.is_file():
                continue
            for line in _items(doc.read_text(encoding="utf-8")):
                j = JUDGMENT.match(line)
                if not j:
                    continue
                text = " ".join(j.group(2).split())
                if j.group(1):  # "optional", "only if the owner asks": the qualifier stays
                    text = f"({j.group(1).strip()}) {text}"
                if TEMPLATE_STEP.search(text):
                    continue  # catalyst takes it: a `template` step
                done = _done(dep, text, references)
                if done:
                    continue  # taken: its outcome is on disk (BUG-000075)
                source = f"{owner}: migrations/{m['file']}"
                steps.append(Step("judgment", f"{owner} {m['to']}", text, False, source, checkable=done is not None))
    return steps


def _items(text: str) -> list[str]:
    """A migration's numbered steps, each joined onto one line."""
    items: list[str] = []
    in_steps = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_steps = line.strip().lower() == "## steps"
            continue
        if not in_steps:
            continue
        if re.match(r"^\d+\.\s", line):
            items.append(line.strip())
        elif items and line.startswith("   ") and line.strip():
            items[-1] += " " + line.strip()
    return items


def plan(project: Path, kernel: Path | None, since: str | None = None) -> Plan:
    """What `project` is behind on; judgment steps from the migrations after `since`
    (default: the kernel before its last sync)."""
    data = project_file.read_dir(project)
    name = project_file.project_name(data)
    criterion = project_file.resolve(project)
    home = project_file.home_criterion(name) if name else None
    p = Plan(str(project), str(criterion) if criterion else None, None, None)
    legacy = project_file.find(project)
    if legacy is not None and (legacy.name != "catalyst.toml" or criterion is None or criterion != home):
        what = ", ".join(project_file.legacy_parts(project, criterion)) if criterion else "a legacy pointer"
        p.steps.append(Step("layout", str(project), f"move the criterion to the home store ({what})", True))
    if criterion is None:
        return p
    dep = load(project)
    current = (dep.root / "version.txt").read_text(encoding="utf-8").strip()
    p.kernel = current
    p.steps += _journal_steps(dep)
    p.steps += [s for s, *_ in _template_steps(dep, kernel)]
    identity = _identity_step(dep)
    if identity is not None:
        p.steps.append(identity)
    references = [s for s, _ in _reference_steps(dep, name)]
    p.steps += references
    sections = _sections_step(dep)
    if sections is not None:
        p.steps.append(sections[0])
    p.since = since or _since(dep, current)
    p.steps += _judgment_steps(dep, kernel, p.since, current, bool(references))
    return p


def apply(
    project: Path,
    kernel: Path | None,
    actor: str,
    intent: list[str],
    runtime: bool = True,
    templates: set[str] | None = None,
    since: str | None = None,
    sections: bool = False,
) -> tuple[Plan, list[str]]:
    """Take the layout step, the kernel's template steps and the module
    template steps `templates` opts into (type prefixes or template names,
    or `all`), and with `sections` write a flat `catalyst.toml` in sections;
    return the plan as it stood and what was done. A `catalyst.toml` that
    cannot be converted refuses the whole run, before anything is taken."""
    if sections and project_file.resolve(project) is not None:
        dep = load(project)
        step = _sections_step(dep)
        problems = _section_problems(dep, step[1]) if step else []
        if problems:
            raise MigrateError(f"catalyst.toml is not written in sections: {'; '.join(problems)}")
    chosen = {t.upper() for t in templates or set()}
    from catalyst import move

    before = plan(project, kernel, since)
    done: list[str] = []
    layout = next((s for s in before.steps if s.kind == "layout"), None)
    if layout is not None:
        _, moved = move.to_home(project, runtime=runtime, actor=actor)
        done += moved
        layout.taken = True
    dep = load(project)
    # first, on its own: the steps below change files, and theirs is another entry
    recorded = _take_journal(dep, actor)
    done += recorded
    for s in before.steps:
        if s.kind == "journal":
            s.taken = bool(recorded)
    touched: list[Path] = []
    stamp = datetime.date.today().isoformat()
    named = {(name, step.target) for step, _, name, _ in _template_steps(dep, kernel)}
    refused = _declined(dep.root)
    for step, folder, name, text in _template_steps(dep, kernel, declined=True):
        offered = (name, step.target) in named
        # `all` takes what is offered; a declined template only when its type or name is named
        if not (step.auto or ("ALL" in chosen and offered) or step.type in chosen or name in chosen):
            continue
        if not offered:
            refused = [d for d in refused if d.get("template") != name]
            path = _write_declined(dep.root, refused)
            if path not in touched:
                touched.append(path)
        n = int(step.target.rsplit("-v", 1)[1].split(".")[0])
        file = folder / f"TEMPLATE-{name}-v{n}.md"
        file.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        catalog = folder / f"templates-{name.lower()}.md"
        rows = (
            catalog.read_text(encoding="utf-8")
            if catalog.is_file()
            else (f"# `{name}` templates — catalog\n\n| Version | File | Timestamp | Notes |\n|---|---|---|---|\n")
        )
        what = step.detail[4:].split(" (optional")[0]
        rows = rows.rstrip("\n") + f"\n| v{n} | `{file.name}` | {stamp} | {what} (`catalyst migrate`). |\n"
        catalog.write_text(rows, encoding="utf-8")
        touched += [file, catalog]
        done.append(f"added {what}")
        for s in before.steps:
            if s.target == step.target:
                s.taken = True
    identity = next((s for s in before.steps if s.kind == "identity"), None)
    if identity is not None:
        moved, said = _take_identity(dep, kernel, stamp)
        touched += moved
        done += said
        identity.taken = True
    name = project_file.project_name(project_file.read_dir(project))
    if name:
        rewritten, said = _take_references(load(project), name)
        touched += rewritten
        done += said
        for s in before.steps:
            if s.kind == "reference":
                s.taken = True
    flat = _sections_step(load(project)) if sections else None
    if flat is not None:
        path = flat[1]
        project_file.write(path, project_file.read(path), sectioned=True)
        touched.append(path)
        done.append(f"wrote {path.name} in sections (not committed)")
        for s in before.steps:
            if s.kind == "sections":
                s.taken = True
    if touched:
        journal.append(
            dep,
            journal.AppendRequest(
                command="catalyst migrate",
                action="update",
                artifact=f"kernel {before.kernel}",
                targets=[],
                intent=intent or [f"catalyst migrate to kernel {before.kernel}: " + "; ".join(done)],
                files=[str(t) for t in touched],
                actor=actor,
                tier="chore",
                allow_unchanged=True,  # it may restore a file as the install journaled it (BUG-000107)
            ),
        )
    return before, done


def decline(project: Path, kernel: Path | None, actor: str, intent: list[str], templates: set[str]) -> list[str]:
    """Record the module templates `templates` names (type prefixes or
    template names, or `all`) as declined, journaled: `plan` stops offering
    them until the module ships a different one."""
    chosen = {t.upper() for t in templates}
    dep = load(project)
    params = compose.deployed_params(dep.root, dep.module.id if dep.module else "")
    rows = _declined(dep.root)
    done: list[str] = []
    for step, _, name, text in _template_steps(dep, kernel):
        if step.auto or not ("ALL" in chosen or step.type in chosen or name in chosen):
            continue
        rows = [d for d in rows if d.get("template") != name]
        rows.append(
            {
                "template": name,
                "type": step.type,
                "file": step.target,
                "source": step.detail[4:].split(" as ")[0],
                "sha256": _digest(text, params),
                "date": datetime.date.today().isoformat(),
                "by": actor,
            }
        )
        done.append(f"declined {step.target}")
    if not done:
        raise MigrateError(f"no optional template step matches {', '.join(sorted(templates))}")
    path = _write_declined(dep.root, rows)
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst migrate --decline",
            action="update",
            artifact=f"kernel {(dep.root / 'version.txt').read_text(encoding='utf-8').strip()}",
            targets=[],
            intent=intent or [f"declined the optional module template(s): {', '.join(d[9:] for d in done)}"],
            files=[str(path)],
            actor=actor,
            tier="chore",
        ),
    )
    return done


def with_kernel(path: Path | None):
    """A context giving the kernel directory for `path` (None: no kernel)."""

    class _Ctx:
        def __enter__(self) -> Path | None:
            self.tmp = Path(tempfile.mkdtemp(prefix="catalyst-migrate-"))
            return kernel_dir(path, self.tmp) if path is not None else None

        def __exit__(self, *exc) -> None:
            shutil.rmtree(self.tmp, ignore_errors=True)

    return _Ctx()
