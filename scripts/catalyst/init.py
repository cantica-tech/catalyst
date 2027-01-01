"""`catalyst init`: install catalyst into a project, deterministically
(INSTANTIATION-GUIDE.md, INSTANTIATION-CHECKLIST.md).

Everything mechanical in the checklist happens here: the working copy's
skeleton (every entity folder with its index, templates catalog and
README), the governing documents composed from kernel + module, definitions,
the first user with a userid, an empty journal, the vendored CLI, the
pointer, the `.criterion` access path and its .gitignore entry. The agent
keeps the judgment: the project's name, its rule documents, its first rules.

Installing is always an explicit request (INV-2): nothing here runs on load.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from catalyst import compose, proc, provider
from catalyst.ids import generate_userid
from module_loader import load_module

KERNEL_TYPES = {  # kernel entity folders, their template source and index
    "rules": ("RULE", "rule.template.md"),
    "rules/domains": ("DOMAIN", "domain.template.md"),
    "reconciliations": ("RECONCILIATION", "reconciliation.template.md"),
    "workflows": ("WORKFLOW", "workflow.template.md"),
    "analyses": ("ANALYSIS", "analysis.template.md"),
}


class InitError(Exception):
    pass


def git_user_name(project: Path) -> str | None:
    """`git config user.name` as the project's repository sees it, or None."""
    res = proc.git(project, "config", "user.name")
    return (res.stdout.strip() or None) if res.returncode == 0 else None


def local_modules(project: Path) -> dict[str, Path]:
    """Process modules checked out where `init` looks for them (next to the
    project or to catalyst, as `catalyst-<id>/`): id -> directory. Listed
    when `--module` is missing so the user can choose; never chosen here."""
    from module_loader import REPO_ROOT

    found: dict[str, Path] = {}
    for base in dict.fromkeys([project.resolve().parent, REPO_ROOT.parent]):
        for mdir in sorted(base.glob("catalyst-*")):
            if (mdir / "module.yaml").is_file():
                found.setdefault(mdir.name[len("catalyst-") :], mdir)
    return found


#: The three pull-request gates of design 35 §4, by key: (its flag, how the proposal names it).
GATES = {
    "criterion_prs": ("--gate-criterion-prs", "gate (i)   the criterion's changes land through pull requests"),
    "merge_moves": ("--gate-merge-moves", "gate (ii)  a merged product pull request proposes status moves"),
    "merge_checks": ("--gate-merge-checks", "gate (iii) `catalyst gate` checks product pull requests"),
}


@dataclass
class Chosen:
    """One choice of the install proposal: its value and where it came from (a flag, the profile, a URL, a
    default), so the proposal says why (L10)."""

    value: object
    source: str


@dataclass
class Choices:
    """The repository providers and the gates `init` proposes and records (design 35 §3 to §4, REQ-000125
    Requirement 3). A provider's value is (kind, REST root), kind None when it is left to the remote's URL."""

    product: Chosen
    criterion: Chosen
    gates: dict[str, Chosen]


def choose(
    project: Path,
    provider: str | None = None,
    provider_api: str | None = None,
    criterion_provider: str | None = None,
    criterion_provider_api: str | None = None,
    gates: dict[str, bool | None] | None = None,
    machine: dict | None = None,
) -> Choices:
    """Resolve the install's providers and gates: a flag wins; else `origin`'s URL when it names a public host;
    else the machine profile's default (`catalyst setup`); else the URL's plain git, or nothing yet. The criterion
    takes the product's unless named. A gate is on unless its flag turns it off."""
    from catalyst import profile, providers

    for kind in (provider, criterion_provider):
        if kind and kind not in providers.KINDS:
            raise InitError(f"provider {kind!r}: one of {', '.join(providers.KINDS)}")
    machine = profile.read() if machine is None else machine
    if provider:
        product = Chosen((provider, provider_api), "--provider")
    else:
        origin = proc.git(project, "remote", "get-url", "origin")
        url = origin.stdout.strip() if origin.returncode == 0 else ""
        detected = providers.detect(url) if url else None
        default = profile.provider_for(machine)
        if detected and detected != "git":
            product = Chosen((detected, provider_api), "origin's URL")
        elif default[0]:
            product = Chosen((default[0], provider_api or default[1]), f"profile: repository = {machine['repository']}")
        elif detected:
            product = Chosen(("git", None), "origin's URL: no public host")
        else:
            product = Chosen((None, provider_api), "not recorded: read from origin's URL once it has one")
    if criterion_provider:
        criterion = Chosen((criterion_provider, criterion_provider_api), "--criterion-provider")
    else:
        kind, api = product.value  # type: ignore[misc]
        criterion = Chosen((kind, criterion_provider_api or api), "as the product's")
    chosen = {
        key: Chosen(True, "default") if (gates or {}).get(key) is None else Chosen(bool(gates[key]), flag)
        for key, (flag, _) in GATES.items()
    }
    return Choices(product, criterion, chosen)


def describe(choices: Choices) -> list[str]:
    """The proposal's lines for the providers and the gates, each with where it came from."""

    def provider_text(chosen: Chosen) -> str:
        kind, api = chosen.value  # type: ignore[misc]
        what = (kind or "from the remote's URL") + (f" at {api}" if api else "")
        return f"{what}  ({chosen.source})"

    lines = [
        f"product provider    {provider_text(choices.product)}",
        f"criterion provider  {provider_text(choices.criterion)}",
    ]
    for key, (_, label) in GATES.items():
        g = choices.gates[key]
        lines.append(f"{label}: {'on' if g.value else 'off'}  ({g.source})")
    return lines


@dataclass
class InitRequest:
    project: Path
    name: str
    module_id: str | None  # None: a deployment with the kernel's types only (`--no-module`)
    user: str
    kernel: Path  # framework/kernel of a catalyst checkout or release
    module: Path | None = None  # the module's directory (found if None)
    git_username: str | None = None
    rule_docs: list[tuple[str, str]] = field(default_factory=list)  # (file name, prefix)
    test_locations: str | None = None
    at: Path | None = None  # legacy agent-owned location; None = the home store (ADR-010)
    agent: str = "unknown"
    userid: str | None = None  # fixed first userid (reproducible examples); else drawn
    runtime: bool = True  # fill the home criterion's .venv (R3.1a)
    identity: dict | None = None  # the pointer to catalyst-users (design 29); the tests' static one from `user` if None
    # who to sign as, when named (`--user`, `--git-username`); None: whoever the provider verifies, so a git
    # name that differs from the provider's never refuses the install (BUG-000040)
    verify_as: str | None = None
    # the repository providers and gates chosen at install (REQ-000125 Requirement 3); None: nothing recorded,
    # every gate on (today's behaviour)
    choices: Choices | None = None
    # a single-user criterion (fw-IDENTITY-000016): `duke`, `duchess` or `jōshi`; its one person is this machine's
    # local account, verified by the operating system, with no catalyst-users at all
    mode: str | None = None


def static_identity(req: InitRequest) -> dict:
    """The tests' static pointer, its one person the installer as Admin: refused without the tests' flag."""
    if os.environ.get(provider.STATIC_FLAG) != "1":
        raise InitError(
            "people are catalyst-users' (design 29): pass --identity-issuer <url> and log in first "
            "(`catalyst identity login --issuer <url>`)"
        )
    username = req.git_username or req.user
    return {
        "provider": "static",
        "people": [{"username": username, "name": req.user, "subject": username, "roles": ["catalyst-admin"]}],
        "roles": [{"id": "catalyst-admin", "name": "Admin", "grants": ["cmd:*", "reconcile:full"]}],
    }


def today() -> str:
    return datetime.date.today().isoformat()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _latest_definition(type_dir: Path) -> Path | None:
    versioned = [
        (int(m.group(1)), p) for p in type_dir.glob("DEFINITION-*.md") if (m := re.search(r"-v(\d+)\.md$", p.name))
    ]
    return max(versioned)[1] if versioned else None


def seeded_text(src: Path, params: compose.Params | None) -> str:
    """A template as a deployment holds it: its "copy this file to ..."
    notice dropped and its instantiation placeholders resolved, so it reads
    as the project's own (`catalyst migrate` compares with it)."""
    text = src.read_text(encoding="utf-8")
    if src.suffix != ".md" or params is None:
        return text
    return compose.sign_meta_ids(compose.resolve(compose.strip_notice(text), params), params.userid)


def _seed_template(src: Path, dest: Path, params: compose.Params | None) -> None:
    if src.suffix != ".md" or params is None:
        shutil.copyfile(src, dest)
        return
    dest.write_text(seeded_text(src, params), encoding="utf-8")


PARAMS: compose.Params | None = None  # set by _install for _type_folder


def _type_folder(
    root: Path,
    rel: str,
    type_name: str,
    template_src: Path | None,
    index_text: str,
    readme: str,
    stamp: str,
    template_text: str | None = None,
) -> None:
    folder = root / rel
    templates = folder / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    if template_src is not None and template_src.is_file():
        suffix = template_src.suffix if template_src.suffix != ".md" else ".md"
        _seed_template(template_src, templates / f"TEMPLATE-{type_name}-v1{suffix}", PARAMS)
        catalog_file = f"TEMPLATE-{type_name}-v1{suffix}"
    elif template_text is not None:  # a v3 type's generated template (module v3, M3)
        _write(templates / f"TEMPLATE-{type_name}-v1.md", template_text)
        catalog_file = f"TEMPLATE-{type_name}-v1.md"
    else:
        catalog_file = None
    lower = type_name.lower()
    _write(
        templates / f"templates-{lower}.md",
        f"# `{type_name}` templates — catalog\n\n| Version | File | Timestamp | Notes |\n|---|---|---|---|\n"
        + (f"| v1 | `{catalog_file}` | {stamp} | Initial version. |\n" if catalog_file else ""),
    )
    _write(
        templates / "README.md",
        f"# `{type_name}` templates\n\nVersioned templates for this folder's entities, catalogued in "
        f"`templates-{lower}.md` (INV-20). A new version is a new file and a new catalog row.\n",
    )
    if index_text:
        index = folder / f"{folder.name}.md"
        if not index.exists():
            _write(index, index_text)
    _write(folder / "README.md", readme)


def type_rel(etd) -> str:
    """A type's folder in the criterion, relative to its root."""
    return f"{etd.location}/{etd.folder}" if etd.location else etd.folder


def type_templates(tree: Path, manifest, etd) -> tuple[str, Path | None, Path | None]:
    """A module type's template name (`TEMPLATE-<name>-vN`), its item
    template and its index template in the module's tree."""
    srcs = [tree / t.template_path for t in manifest.templates if t.entity_type == etd.id_prefix]
    # with two templates, the index one is named after the folder
    # (<folder>.template.md); a single template is the item's, unless
    # the type is generated (v3): then it can only be the index's
    index_src = next((t for t in srcs if (len(srcs) > 1 or etd.generated) and t.name.split(".")[0] == etd.folder), None)
    item = next((t for t in srcs if t is not index_src), None)
    return re.sub(r"[^A-Z0-9]+", "-", etd.name.upper()).strip("-"), item, index_src


def scaffold_type(root: Path, tree: Path, manifest, etd, stamp: str) -> None:
    """One module type's folder: its templates (the module's, or the
    generated one of a v3 type), their catalog and README, its index and its
    README — at `init`, at `catalyst module install`, and when a sync brings
    a type the deployment has no folder for yet."""
    from catalyst import generate

    prefix, rel = etd.id_prefix, type_rel(etd)
    type_name, item, index_src = type_templates(tree, manifest, etd)
    index_text = (
        ""
        if etd.naming == "free-form"
        else (
            index_src.read_text(encoding="utf-8")
            if index_src and index_src.is_file()
            else f"# {etd.plural_name} index\n\n| ID | Title | Status |\n|---|---|---|\n"
        )
    )

    _type_folder(
        root,
        rel,
        type_name,
        item,
        index_text,
        f"# {etd.plural_name}\n\n`{prefix}-NNNNNN` {etd.plural_name.lower()} — see `CODE-OF-CONDUCT.md` §3/§4.\n",
        stamp,
        generate.template(etd) if etd.generated and etd.naming != "free-form" else None,
    )


def _module_dir(req: InitRequest) -> Path:
    if req.module is not None:
        return req.module
    from module_loader import find_module_dir

    found = find_module_dir(req.project, req.module_id) if req.module_id else None
    if found is None:
        raise InitError(f"module '{req.module_id}' not found — pass --module-dir")
    return found


def _vendor_cli(dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    from catalyst.bundle import running_pyz

    running = running_pyz()  # `python catalyst.pyz`, or a runtime's `python -m catalyst` (REQ-000106)
    if running is not None:
        shutil.copyfile(running, dest)
        return
    try:  # from catalyst's own checkout
        import package_release

        package_release.build_cli(Path(package_release.ROOT), dest)
    except Exception as exc:
        raise InitError(f"cannot vendor the CLI ({exc}); run init from catalyst.pyz") from exc


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


LEDGER = ".ledger"
WORKING_COPY = ".criterion"  # INV-6: the working copy is always named .criterion


def _ledger_only(folder: Path) -> bool:
    """A directory holding nothing but the deployment ledger (`.ledger/`),
    which BOOTSTRAP §2 creates before the install runs."""
    entries = list(folder.iterdir())
    return len(entries) == 1 and entries[0].name == LEDGER and entries[0].is_dir() and not entries[0].is_symlink()


def working_copy_root(project: Path, at: Path | None, name: str | None = None) -> Path:
    """Where the criterion goes: the home store `$CATALYST_HOME/projects/<name>/criterion`
    (ADR-010), or — legacy, for one minor — `--at`, which may name the
    working copy itself (`<dir>/.criterion`) or the agent-owned directory
    that holds it: the working copy is `<dir>/.criterion` either way."""
    if at is None:
        import project_file

        return project_file.home_criterion(name or project.name)
    at = Path(os.path.abspath(at.expanduser()))
    root = at if at.name == WORKING_COPY else at / WORKING_COPY
    return root.resolve()


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def init(req: InitRequest) -> list[str]:
    """Install, all or nothing: on any failure every path this created is
    removed (a directory that existed before is emptied back to what it
    held, never deleted), an adopted ledger is put back and .gitignore
    restored, so the install can simply be re-run."""
    created: list = []  # paths this created, or undo callables, in order
    gitignore = req.project.resolve() / ".gitignore"
    old_gitignore = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else None
    try:
        return _install(req, created)
    except BaseException as exc:
        for item in reversed(created):
            if callable(item):
                try:
                    item()
                except Exception:
                    pass
            else:
                _remove(item)
        if old_gitignore is None:
            gitignore.unlink(missing_ok=True) if gitignore in created else None
        else:
            gitignore.write_text(old_gitignore, encoding="utf-8")
        if isinstance(exc, InitError):
            raise
        raise InitError(f"install failed and was rolled back: {exc}") from exc


def _freeze_definitions(source: Path, defs: Path) -> None:
    """The latest version of each type's definition under `source`, as
    `definitions/<type>.md`."""
    for type_dir in sorted(d for d in source.iterdir() if d.is_dir()) if source.is_dir() else []:
        latest = _latest_definition(type_dir)
        if latest is not None:
            shutil.copyfile(latest, defs / f"{type_dir.name}.md")


def seed_module(
    root: Path,
    tree: Path,
    manifest,
    params: compose.Params,
    stamp: str,
    source: str | None = None,
    commit: str | None = None,
    first: bool = True,
    pointer: dict | None = None,
) -> None:
    """Everything a module adds to the criterion at `root`, the same at
    `init` and at `catalyst module install`: its tree (`tree`: what a release
    ships, `modules.release_tree`) and its record, a folder per entity type
    with index, templates catalog and README, the paths it requires, the
    definition of each of its types, its guides rendered with the project
    file's values (`pointer`; fw-STRUCTURE-000039), and its invariants
    (`first`: it is the deployment's first module)."""
    from catalyst import generate, guides, modules

    global PARAMS
    PARAMS = params
    shutil.copytree(tree, root / "modules" / manifest.id)
    modules.record(root, manifest.id, source, commit)
    # --- module entity folders --------------------------------------------
    for etd in sorted(manifest.entity_types.values(), key=lambda e: e.id_prefix):
        scaffold_type(root, tree, manifest, etd, stamp)
    for rp in manifest.required_paths:
        target = root / rp.path
        if not target.exists():
            seed = tree / rp.seed if rp.seed else None
            # a seed is used only when it is that file's own template
            # (x.template.md for x.md); otherwise the path gets an empty index
            own = seed is not None and seed.is_file() and seed.name.split(".")[0].lower() == target.stem.lower()
            _write(target, seed.read_text(encoding="utf-8") if own else f"# {target.stem.title()}\n\n*(none yet)*\n")
    defs = root / "definitions"
    defs.mkdir(parents=True, exist_ok=True)
    _freeze_definitions(tree / "definitions", defs)
    for etd in manifest.entity_types.values():  # a v3 type's definition, unless the module ships one
        target = defs / f"{generate.type_slug(etd)}.md"
        if etd.generated and not target.exists():
            _write(target, generate.definition(etd))
    guides.deploy_missing(root, manifest, tree, pointer or {})
    # the first module's invariants sit at the criterion's root; a module
    # installed beside it keeps its own in its folder (`laws.files`)
    if first and (tree / "INVARIANTS.module.md").is_file():
        shutil.copyfile(tree / "INVARIANTS.module.md", root / "INVARIANTS.module.md")


def _install(req: InitRequest, created: list[Path]) -> list[str]:
    if not NAME_RE.match(req.name):
        raise InitError(f"--name '{req.name}' must be letters, digits, '.', '_' or '-' (no path)")
    project = req.project.resolve()
    import project_file

    if project_file.is_project(project):
        raise InitError(f"{project} already has {project_file.find(project).name} — catalyst is installed")
    link = project / WORKING_COPY
    # BOOTSTRAP §2 starts the deployment ledger before the install: a
    # .criterion holding only .ledger/ is adopted, anything else refused
    project_ledger = link.is_dir() and not link.is_symlink() and _ledger_only(link)
    if (link.exists() or link.is_symlink()) and not project_ledger:
        raise InitError(
            f"{link} already exists (only a .criterion holding nothing but the {LEDGER}/ deployment ledger is adopted)"
        )
    from catalyst.scope import IGNORE_FILE, opted_out

    if opted_out(project):
        raise InitError(
            f"{project} is opted out of catalyst by a {IGNORE_FILE} (there, or in a "
            "directory above it) — remove that opt-out first"
        )
    kernel = req.kernel.resolve()
    if not (kernel / "rules-of-rules.template.md").is_file():
        raise InitError(f"{kernel} is not a catalyst kernel (no rules-of-rules.template.md)")
    module_src = _module_dir(req).resolve() if req.module_id else None
    manifest = load_module(module_dir=module_src) if module_src else None
    if module_src is not None and manifest is None:
        raise InitError(f"{module_src} has no readable module.yaml")
    if manifest is not None and module_src is not None:
        from catalyst import guides

        if wrong := guides.problems(manifest, module_src):
            raise InitError(f"{manifest.id}'s guides: " + "; ".join(wrong))
    if (kernel / "manifest.json").is_file():  # a kernel release
        version = json.loads((kernel / "manifest.json").read_text(encoding="utf-8"))["version"]
    elif (kernel.parent.parent / "version.txt").is_file():  # catalyst's checkout
        version = (kernel.parent.parent / "version.txt").read_text(encoding="utf-8").strip()
    else:
        raise InitError(f"cannot tell the kernel version of {kernel}")
    from catalyst.versions import satisfies

    if manifest is not None and not satisfies(version, manifest.kernel_version):
        raise InitError(
            f"{manifest.id} {manifest.version} works with kernel {manifest.kernel_version}, not {version}: "
            "install a module release that does, or a kernel inside that range"
        )
    stamp = today()
    root = working_copy_root(project, req.at, req.name)
    home_store = req.at is None
    if home_store and root.is_dir() and any(root.iterdir()) and not _ledger_only(root):
        raise InitError(f"a criterion named '{req.name}' already exists ({root}) — choose another --name")
    if req.at and (root == project or project in root.parents):
        raise InitError(
            "--at must be outside the project (it is the agent-owned location); omit it for an in-project working copy"
        )
    if req.at and root.exists() and not root.is_dir():
        raise InitError(f"{root} exists and is not a directory")
    if root.is_dir() and any(root.iterdir()) and not _ledger_only(root):
        raise InitError(
            f"{root} exists and is not empty (only an empty directory, or one holding "
            f"nothing but the {LEDGER}/ deployment ledger, is adopted)"
        )
    if project_ledger and (root / LEDGER).exists():
        raise InitError(f"two deployment ledgers: {link / LEDGER} and {root / LEDGER} — keep one")
    if root.is_dir():
        # existing (empty or ledger-only): a rollback empties it back, never deletes it
        before = {p.name for p in root.iterdir()}
        created.append(lambda: [_remove(p) for p in root.iterdir() if p.name not in before])
    else:
        missing = root
        while not missing.parent.exists():  # the highest folder this creates
            missing = missing.parent
        created.append(missing)
        root.mkdir(parents=True)
    steps: list[str] = []

    # --- who installs: catalyst-users' verified identity (design 29) ---------
    from catalyst import joshi

    mode, joshi_signer = "", {}  # set for a single-user criterion only
    if req.mode:  # single-user: the local account is the jōshi (fw-IDENTITY-000016)
        if req.identity:
            raise InitError("a single-user criterion (--mode) has no catalyst-users: leave out --identity-issuer")
        try:
            mode = joshi.mode_of(req.mode)
            joshi_signer = joshi.new_signer()
            installer = joshi.whoami(joshi_signer)
            joshi.machine_hash()  # a machine whose id cannot be read cannot hold a single-user criterion
        except joshi.JoshiError as exc:
            raise InitError(str(exc)) from None
        identity: dict = {}
    else:
        identity = req.identity or static_identity(req)
        try:
            static = identity.get("provider") == "static"
            installer = provider.verify(identity, (req.git_username or req.user) if static else req.verify_as)
        except provider.ProviderError as exc:
            raise InitError(str(exc)) from None

    # --- the first signer and the composed documents ------------------------
    userid = req.userid or generate_userid(set())
    if not re.fullmatch(r"[A-Za-z0-9]{8}", userid) or not any(c.isupper() for c in userid):
        raise InitError(f"userid '{userid}' is not 8 letters/digits with an uppercase letter")
    rule_docs = req.rule_docs or [(f"{re.sub(r'[^a-z0-9]+', '-', req.name.lower()).strip('-')}-rules.md", "br")]
    params = compose.Params(
        manifest.id if manifest else "",
        userid,
        [d for d, _ in rule_docs],
        req.test_locations or compose.Params.test_locations,
        kernel=version,
    )
    _write(root / "CODE-OF-CONDUCT.md", compose.code_of_conduct(kernel, module_src, params))
    _write(root / "rules" / "Rules-of-Rules.md", compose.rules_of_rules(kernel, module_src, params))
    _write(root / "ACCESS-CONTROL.md", compose.access_control(kernel, params))
    _write(root / "Taskfile.common.yml", compose.taskfile(kernel, module_src, params))
    _write(root / compose.PARAMS_FILE, json.dumps(params.as_dict(), indent=2))
    global PARAMS
    PARAMS = params
    steps.append("composed CODE-OF-CONDUCT.md, rules/Rules-of-Rules.md, ACCESS-CONTROL.md, Taskfile.common.yml")

    # --- kernel entity folders --------------------------------------------
    kt = kernel / "templates"
    _type_folder(
        root,
        "rules",
        "RULE",
        kt / "rule.template.md",
        "",
        "# Rules\n\nRule documents, one per project seam, each with `## Contents` and "
        "`## Linked Artifacts — Quick Index`; `rules.md` indexes every rule ID (INV-8).\n",
        stamp,
    )
    _write(
        root / "rules" / "rules.md",
        "# Rules index\n\n## Documents\n\n| Prefix | Document | Domains |\n"
        "|---|---|---|\n"
        + "".join(f"| `{p}` | [`{d}`]({d}) | |\n" for d, p in rule_docs)
        + "\n## Rule IDs\n\n*(none yet)*\n",
    )
    for doc, prefix in rule_docs:
        _write(
            root / "rules" / doc,
            f"# {doc[:-3].replace('-', ' ').title()}\n\nPrefix: `{prefix}`. "
            "Rules are added with the rule template (`rules/templates/`), numbered with "
            f"`catalyst id next-rule {prefix} <DOMAIN>`.\n\n## Contents\n\n*(no rules yet)*\n\n"
            "## Linked Artifacts — Quick Index\n\n*(none yet)*\n",
        )
    _type_folder(
        root,
        "rules/domains",
        "DOMAIN",
        kt / "domain.template.md",
        "# Domains index\n\n| Code | Document | Defined |\n|---|---|---|\n",
        "# Domains\n\nOne file per DOMAIN code, registered in `domains.md`.\n",
        stamp,
    )
    for rel, (tname, src) in KERNEL_TYPES.items():
        if rel.startswith("rules"):
            continue
        folder_name = rel.rsplit("/", 1)[-1]
        _type_folder(
            root,
            rel,
            tname,
            kt / src,
            f"# {folder_name.replace('-', ' ').title()} index\n\n| ID | Title | Status |\n|---|---|---|\n",
            f"# {folder_name.replace('-', ' ').title()}\n\nSee `CODE-OF-CONDUCT.md`.\n",
            stamp,
        )

    steps.append("created the kernel's entity folders, each with index, templates catalog and README")

    # --- definitions ------------------------------------------------------
    defs = root / "definitions"
    defs.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(kernel / "definitions" / "README.md", defs / "README.md")
    _freeze_definitions(kernel / "definitions", defs)
    steps.append("froze the latest definition of every kernel type (INV-23)")

    # --- the module: its tree, record, entity folders, definitions, invariants
    if manifest is not None and module_src is not None:
        import tempfile

        from catalyst import modules

        with tempfile.TemporaryDirectory(prefix="catalyst-init-") as tmp:
            tree = modules.release_tree(module_src, Path(tmp) / "module", version)
            seed_module(
                root,
                tree,
                manifest,
                params,
                stamp,
                *modules.source_of(module_src),
                pointer={"project_name": req.name, "agent": req.agent},
            )
        steps.append(
            f"seeded module {manifest.id} {manifest.version} (recorded in {modules.RECORD}): "
            f"{len(manifest.entity_types)} entity folder(s), definitions, invariants"
        )

    # --- IAM: the pointer, the ledger, the display templates (design 29) ---
    for kind, template in (
        ("users", "users.template.json"),
        ("roles", "roles.template.json"),
        ("groups", "groups.template.json"),
    ):
        tdir = root / "IAM" / kind / "templates"
        tdir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(kt / template, tdir / f"TEMPLATE-{kind.upper()}-v1.json")
        if kind == "roles":  # each role under its owner: the kernel's, then the module's (fw-IDENTITY-000020)
            from catalyst import roles as owned

            composed, _ = owned.compose([manifest] if manifest is not None else [], owned.kernel_roles(kt.parent))
            _write(tdir / "TEMPLATE-ROLES-v1.json", json.dumps({"roles": composed}, indent=2, ensure_ascii=False))
        _write(
            tdir / f"templates-{kind[:-1]}.md",
            f"# `{kind.upper()}` templates — catalog\n\n| Version | File | Timestamp | Notes |\n"
            f"|---|---|---|---|\n| v1 | `TEMPLATE-{kind.upper()}-v1.json` | {stamp} | Initial version. |\n",
        )
        _write(
            tdir / "README.md",
            f"# `{kind}` templates\n\nHow {kind} are shown (fw-IDENTITY-000010): display only, no person, no grant.\n",
        )
        _write(
            root / "IAM" / kind / "README.md",
            f"# {kind.title()}\n\nManaged in catalyst-users (`IAM/identity.json`), read-only here (design 29).\n",
        )
    if req.mode:
        identity = joshi.pointer_for(mode, {**joshi_signer, "userid": userid})
    _write(root / provider.POINTER, json.dumps(identity, indent=2, ensure_ascii=False))
    first = {
        "userid": userid,
        "iss": installer.issuer,
        "sub": installer.subject,
        "username": installer.username,
        "name": installer.name,
        "first_signed": stamp,
    }
    _write(root / provider.SIGNERS, json.dumps(first, ensure_ascii=False))
    steps.append(
        f"pointed the deployment at catalyst-users ({identity.get('provider')}"
        + (f", {identity['issuer']}" if identity.get("issuer") else "")
        + f"); {installer.username} (userid {userid}) signs first, in the signers ledger"
    )

    # --- journal, version, docs, CLI --------------------------------------
    (root / "development").mkdir(parents=True, exist_ok=True)  # the journal's shards go here
    _write(root / "version.txt", version)
    _write(
        root / "DEPLOYMENT.md",
        f"# Deployment\n\n- Project: `{req.name}`\n- Kernel: {version}\n"
        + (f"- Active module: `{manifest.id}` v{manifest.version}\n" if manifest else "- Active module: none\n")
        + f"- Installed: {stamp} by {installer.name or installer.username} "
        f"with `catalyst init`\n- Shared: no (local-only; `catalyst criterion create <url>` shares it)\n",
    )
    _write(
        root / "README.md",
        f"# `{req.name}` — catalyst working copy\n\nGoverned by `CODE-OF-CONDUCT.md` "
        "and `rules/Rules-of-Rules.md`; run `catalyst check` from the project (the launcher "
        "`$HOME/.catalyst/bin/catalyst` runs this criterion's own runtime). Folders: `rules/`, `definitions/`, `IAM/`, `development/` (journal), and one "
        "folder per entity type (see each folder's README).\n",
    )
    _vendor_cli(root / "bin" / "catalyst.pyz")
    # the analysis process's prompts and findings format (/run-analysis)
    shutil.copyfile(kernel / "ANALYSIS-PLAYBOOK.md", root / "ANALYSIS-PLAYBOOK.md")
    # the invariants, printed at every session start (`catalyst hook start`)
    shutil.copyfile(kernel / "INVARIANTS.md", root / "INVARIANTS.md")
    steps.append(
        "wrote the journal, version.txt, DEPLOYMENT.md, README.md, ANALYSIS-PLAYBOOK.md, "
        "INVARIANTS.md; vendored bin/catalyst.pyz"
    )

    # --- the project side ---------------------------------------------------
    from catalyst.check import FORMAT

    pointer = {
        "project_name": req.name,
        "format": FORMAT,
        "kernel_version": version,
        "module": manifest.id if manifest else None,
        "agent": req.agent,
        "catalyst_repo_url": None,
        "created_by": installer.name or installer.username,
        "criterion_branch": None,
        "created": stamp,
        "updated": stamp,
    }
    # changes committed after this point must be journaled (unrecorded.py); "" = the whole history
    head = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "--verify", "-q", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    pointer["journal_since"] = head.stdout.strip() if head.returncode == 0 else ""
    if req.choices is not None:
        for side, chosen in (("product", req.choices.product), ("criterion", req.choices.criterion)):
            kind, api = chosen.value  # type: ignore[misc]
            if kind:
                pointer[f"{side}_provider"] = kind
            if api:
                pointer[f"{side}_provider_api"] = api
        steps.extend(_write_gates(root, manifest, req.choices))
    import project_file

    pointer_path = project / (project_file.NAME if home_store else f"{req.name}.catalyst")
    created.append(pointer_path)
    project_file.write(pointer_path, pointer)
    if home_store:
        if project_ledger:  # BOOTSTRAP's ledger moves into the criterion
            shutil.move(str(link / LEDGER), str(root / LEDGER))
            link.rmdir()

            def put_ledger_back_home() -> None:
                link.mkdir(exist_ok=True)
                shutil.move(str(root / LEDGER), str(link / LEDGER))

            created.append(put_ledger_back_home)
            steps.append(f"adopted the deployment ledger: moved {LEDGER}/ into the criterion")
    elif req.at:
        if project_ledger:  # the ledger moves into the working copy
            shutil.move(str(link / LEDGER), str(root / LEDGER))
            link.rmdir()

            def put_ledger_back() -> None:
                link.mkdir(exist_ok=True)
                shutil.move(str(root / LEDGER), str(link / LEDGER))

            created.append(put_ledger_back)
            steps.append(f"adopted the deployment ledger: moved {LEDGER}/ into the working copy")
        created.append(link)
        link.symlink_to(root)
    elif project_ledger:
        steps.append(f"adopted the deployment ledger ({LEDGER}/) already in .criterion")
    if home_store:
        steps.append(f"wrote {pointer_path.name} (the only file catalyst adds to the project); the criterion is {root}")
    else:
        gitignore = project / ".gitignore"
        if not gitignore.exists():
            created.append(gitignore)
        lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.is_file() else []
        if "/.criterion" not in lines:
            _write(gitignore, "\n".join(lines + ["/.criterion"]))
        steps.append(f"wrote {pointer_path.name} (legacy); .criterion links to {root}; /.criterion gitignored")
    steps.append(
        "wrote no agent files into the project: `catalyst agent install <agent>` wires an agent once "
        "per machine, at user level"
    )

    # --- the working copy's own history, and the first journal entry ------
    if home_store and req.runtime:
        from catalyst import runtime as rt

        pyz = root / "bin" / "catalyst.pyz"
        label = rt.pyz_version(pyz)  # the vendored CLI's own label, as `catalyst open` names it: one runtime
        venv, _ = rt.install_into(root, label, pyz)
        steps.append(f"filled the criterion's runtime {venv} (catalyst {label}, git-ignored)")
        launcher = rt.install_launcher()  # the `catalyst` command, as `runtime install` leaves it (BUG-000041)
        steps.append(f"installed the catalyst command {launcher} (put {launcher.parent} on PATH)")
    what = f"kernel {version}, " + (f"module {manifest.id} {manifest.version}" if manifest else "no module")
    _git(root, "init", "-q")
    # journaled before the first commit, so the commit holds the entry and every installed file is recorded as
    # new (no "before"): the working copy has no HEAD yet, and the project commits nothing of catalyst. Every
    # file, not a few: `check` compares only what the journal names, so one left out could be edited by hand
    # unnoticed (BUG-000107)
    from catalyst import journal
    from catalyst.deployment import load

    dep = load(project)
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst init",
            action="create",
            artifact=f"deployment of {req.name}",
            targets=[],
            intent=[f"Install catalyst ({what}) into {req.name}, on the user's explicit request (INV-2)."],
            files=(
                [str(pointer_path)] + ([str(project / ".gitignore")] if not home_store else [])
                if _is_repo(project)
                else []
            )
            + [str(f) for f in _installed(root)],
            actor=installer.username,
            allow_unchanged=True,
        ),
    )
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        f"user.name={installer.username}",
        "-c",
        f"user.email={installer.username}@catalyst.invalid",
        "commit",
        "-q",
        "-m",
        f"catalyst init: {req.name} ({what})",
    )
    steps.append("initialised the working copy's git history and journaled the install")
    if _is_repo(project):
        steps.append(PRODUCT_GIT_NOTICE)
    return steps


# INV-17 needs every journaled version retrievable: the product files' blobs
# go into the product repository's object store, kept by a ref of their own.
PRODUCT_GIT_NOTICE = (
    "note: wrote the journaled product files' blobs into the product repository's .git, "
    "kept by the ref refs/catalyst/journal (no commit, no branch, nothing pushed)"
)


def _write_gates(root: Path, manifest, choices: Choices) -> list[str]:
    """Write what turns a gate off; a gate on writes nothing (no file is today's behaviour). Gate (i) off: the
    `standard` landing policy with `pull_requests: false`, the batch landing after the check alone. Gates (ii) and
    (iii) off: the installed module's default `propose` / `block` rule ids in `IAM/gates.json` `pull_requests.off`
    (a module installed later contributes its own, on)."""
    from catalyst import landing

    said: list[str] = []
    on = {key: bool(c.value) for key, c in choices.gates.items()}
    if not on["criterion_prs"]:
        policy = landing.policy(landing.DEFAULT_POLICY)
        policy["pull_requests"] = False
        path = root / landing.LANDING
        _write(path, json.dumps(policy, indent=2, ensure_ascii=False))
        said.append(f"gate (i) off: wrote {landing.LANDING.as_posix()} (standard policy, `pull_requests: false`)")
    declared = getattr(manifest, "pull_requests", None) or {}
    off = [
        str(rule["id"])
        for key, kind in (("merge_moves", "propose"), ("merge_checks", "block"))
        if not on[key]
        for rule in declared.get(kind) or []
        if isinstance(rule, dict) and rule.get("id")
    ]
    for key, kind, n in (("merge_moves", "propose", "ii"), ("merge_checks", "block", "iii")):
        if not on[key] and not (declared.get(kind) or []):
            said.append(f"gate ({n}) off: no module default `{kind}` rule to turn off")
    if off:
        from catalyst.gates import GATES as GATES_FILE

        path = root / GATES_FILE
        _write(path, json.dumps({"pull_requests": {"off": off}}, indent=2, ensure_ascii=False))
        said.append(f"gates off: wrote {GATES_FILE.as_posix()} pull_requests.off = {', '.join(off)}")
    return said


def _installed(root: Path) -> list[Path]:
    """Every file the first commit of the working copy at `root` will hold, for the install's journal entry: what
    git neither ignores nor tracks yet. The deployment ledger is left out: it is the installer's to-do list, ticked
    by hand and never journaled."""
    res = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return [root / rel for rel in sorted(filter(None, res.stdout.split("\0"))) if not rel.startswith(f"{LEDGER}/")]


def _is_repo(path: Path) -> bool:
    return proc.git(path, "rev-parse", "--git-dir").returncode == 0


def _git(repo: Path, *args: str) -> None:
    res = proc.git(repo, *args)
    if res.returncode != 0:
        raise InitError(f"git {' '.join(args)} failed: {res.stderr.strip()}")
