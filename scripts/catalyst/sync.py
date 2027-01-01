"""`catalyst sync plan|apply` (roadmap R2 W4): the mechanical half of
`/sync-framework` (SYNCHRONIZE.md).

`plan` compares a deployment with a target kernel (and module) release and
lists what a sync would do; `apply` does it: re-vendor the CLI, copy the
invariants, refresh the module tree, recompose the governing documents,
retire the agent files catalyst once wrote into the project (command files
and hooks: `catalyst agent install` wires agents at user level now — never
a file edited locally),
create definitions for new entity types (never touch a deployed one,
INV-23), set the versions, and journal it. What stays with the agent: the
migrations' judgment steps, which `plan` lists, and conflicts it reports.

Sources are a directory or a release `.zip`: the kernel's `framework/kernel`
(or the extracted `kernel-vX.Y.Z.zip`), the module's directory or zip. The
base the deployment was composed from is found next to a release zip
(`…/kernel/v<deployed>/kernel-v<deployed>.zip`) or, for a catalyst checkout,
from the git tag of the deployed version.
"""

from __future__ import annotations

import datetime
import filecmp
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import project_file
from catalyst import compose, journal
from catalyst.deployment import Deployment

MIGRATION_ROW = re.compile(r"^\|\s*\[`([^`]+)`\]\([^)]*\)\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*$")
AGENT_COMMANDS_DIR = ".claude/commands"  # where init wrote command files up to 0.48
VERBATIM = ("ANALYSIS-PLAYBOOK.md", "definitions/README.md")  # kernel documents init copies as they are


class SyncError(Exception):
    pass


def vt(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


REQUIRED, WAIVED = "required", "waived"
"""A sync's four-eyes verification, as its plan says it and its journal entry's `verification` records it."""


def approval(kernel: str) -> str:
    """The `--artifact` of the journal entry that records both verifiers' approval of a sync to `kernel`."""
    return f"four-eyes verification of kernel {kernel} approved"


def unfinished(dep: Deployment, target: str | None, before: str) -> str | None:
    """What an upgrade from kernel `before` to `target` (None: whichever version it chose) still lacks, read from the deployment and never
    from what the agent says (BUG-000114): the version, the sync's journal entry, and both verifiers' approval when the
    sync asked for it. None: nothing. A sync journaled by a catalyst that recorded no `verification` is not asked for
    one."""
    deployed = (dep.root / "version.txt").read_text(encoding="utf-8").strip()
    if target is not None and deployed != target:
        return f"the project is on kernel {deployed}, not {target}: the upgrade was not applied"
    synced, waiting = False, False
    for _, entry, _ in journal.read(dep):
        if not entry or entry.get("command") != "/sync-framework" or entry.get("action") != "sync":
            continue
        artifact = str(entry.get("artifact"))
        if artifact == approval(deployed):
            waiting = False
        elif artifact.split(",", maxsplit=1)[0] == f"kernel {deployed}":
            synced = True
            waiting = waiting or entry.get("verification") == REQUIRED
    if deployed != before and not synced:
        return f"no journal entry records a sync to kernel {deployed}"
    if waiting:
        return f"kernel {deployed} is deployed, but its four-eyes verification is not recorded as approved"
    return None


@dataclass
class Action:
    kind: str  # cli, invariants, module, document, command, definition, guide, version
    target: str  # what it touches
    change: str  # add, update, conflict, skip
    detail: str = ""


@dataclass
class Plan:
    from_kernel: str
    to_kernel: str
    from_module: str | None
    to_module: str | None
    actions: list[Action] = field(default_factory=list)
    migrations: list[dict] = field(default_factory=list)

    @property
    def verification(self) -> str:
        """Whether this sync needs the four-eyes verification (SYNCHRONIZE.md, item 13): `waived` when it changes only
        the vendored CLI and the version and no migration applies, so no document is left to judge. Documents that
        could not be compared are a `skip` in the plan, so it is not waived."""
        light = all(a.kind in ("cli", "version") and a.change in ("add", "update") for a in self.actions)
        return WAIVED if light and not self.migrations else REQUIRED

    def as_dict(self) -> dict:
        return {
            **{k: v for k, v in asdict(self).items() if k not in ("actions",)},
            "actions": [asdict(a) for a in self.actions],
            "verification": self.verification,
        }


def composed(dep: Deployment) -> str:
    """The kernel version the governing documents were last composed from: what `composition.json` records, else the
    deployed one. Before BUG-000117's fix a sync with no module left them at the version installed and recorded
    nothing: that version is read from the journal, as `version.txt` stood before the first sync."""
    deployed = (dep.root / "version.txt").read_text(encoding="utf-8").strip()
    recorded = compose.deployed_params(dep.root, "").kernel
    if recorded or dep.installed():
        return recorded or deployed
    for _, entry, _ in journal.read(dep):
        if not entry or entry.get("command") != "/sync-framework":
            continue
        for f in entry.get("files") or []:
            if f.get("path") == ".criterion/version.txt" and f.get("before"):
                try:
                    return journal.git(dep.root, "cat-file", "blob", f["before"]).strip() or deployed
                except journal.JournalError:  # a blob this copy of the criterion lacks
                    return deployed
    return deployed


# --- sources --------------------------------------------------------------
WORKSPACE_REFUSAL = (
    "a workspace criterion is not synced: it vendors no CLI and holds only what its members share (rules, domains, "
    "IAM, its journal), not a deployment's layout; the catalyst installed on the machine checks it (BUG-000094)"
)


class Sources:
    """Resolved directories for the new kernel/module, their bases and the CLI."""

    def __init__(self, dep: Deployment, kernel: Path, module: Path | None, base_kernel: Path | None, cli: Path | None):
        if project_file.is_workspace_criterion(dep.root):
            raise SyncError(WORKSPACE_REFUSAL)
        self.tmp = Path(tempfile.mkdtemp(prefix="catalyst-sync-"))
        self.kernel_arg = kernel
        self.kernel = self._open(kernel, "kernel")
        if not (self.kernel / "rules-of-rules.template.md").is_file():
            raise SyncError(f"{kernel} is not a catalyst kernel (framework/kernel or a kernel release)")
        self.deployed = (dep.root / "version.txt").read_text(encoding="utf-8").strip()
        self.version = self._kernel_version(self.kernel, kernel)
        self.base_kernel = self._open(base_kernel, "base-kernel") if base_kernel else self._find_base()
        self.composed = composed(dep)
        self.base_documents = self._base_documents(base_kernel)
        self.module_arg = module  # as given: where the module comes from (the record's source)
        self.module = self._open_module(module) if module else None
        installed = dep.installed()
        # the module this sync moves: the installed one the source names; with no source, none moves
        self.target = installed[0] if installed else None
        if self.module is not None and installed:
            from catalyst import modules

            named = modules.deployed_identity(self.module)["id"]
            self.target = next((m for m in installed if m.id == named), None)
            if self.target is None:
                raise SyncError(
                    f"{named} is not installed here (installed: {', '.join(m.id for m in installed)}): "
                    "`catalyst module install` adds a module"
                )
        # each installed module as deployed, before anything is written
        self.base_modules: dict[str, Path] = {}
        for m in installed:
            deployed_mod = dep.root / "modules" / m.id
            if deployed_mod.is_dir():
                self.base_modules[m.id] = self.tmp / "base-modules" / m.id
                shutil.copytree(deployed_mod, self.base_modules[m.id])
        self.base_module = self.base_modules.get(self.target.id) if self.target else None
        self.cli = cli or self._find_cli()

    def moves(self, module) -> bool:
        """Whether this sync brings a new tree for `module`."""
        return self.module is not None and self.target is not None and module.id == self.target.id

    def base_list(self, dep: Deployment) -> list[Path]:
        """The installed modules as deployed, in install order."""
        return [self.base_modules[m.id] for m in dep.installed() if m.id in self.base_modules]

    def new_list(self, dep: Deployment) -> list[Path]:
        """The installed modules as the sync leaves them, in install order."""
        return [
            self.module if self.module is not None and self.moves(m) else dep.root / "modules" / m.id
            for m in dep.installed()
        ]

    def root_invariants(self, dep: Deployment) -> Path | None:
        """Where the criterion's root `INVARIANTS.module.md` comes from: the
        first module (the others keep theirs in their own folder)."""
        first = dep.module
        if first is None:
            return None
        moved = self.module if self.module is not None and self.moves(first) else None
        return (moved or dep.root / "modules" / first.id) / "INVARIANTS.module.md"

    def _open(self, path: Path, name: str) -> Path:
        if path.suffix == ".zip":
            out = self.tmp / name
            with zipfile.ZipFile(path) as zf:
                zf.extractall(out)
            return out
        if not path.is_dir():
            raise SyncError(f"{path} is neither a directory nor a .zip")
        return path

    def _open_module(self, path: Path) -> Path:
        """A module release: its zip, or a checkout reduced to what its release
        ships (plus the manifest the release would carry)."""
        from catalyst import modules

        try:
            return modules.release_tree(path, self.tmp / "module", self.version)
        except modules.ModuleError as exc:
            raise SyncError(str(exc)) from None

    @staticmethod
    def _kernel_version(kernel: Path, arg: Path) -> str:
        for candidate in (kernel / "manifest.json",):
            if candidate.is_file():
                return str(json.loads(candidate.read_text(encoding="utf-8"))["version"])
        root_version = kernel.parent.parent / "version.txt"
        if root_version.is_file():
            return root_version.read_text(encoding="utf-8").strip()
        raise SyncError(f"cannot tell the version of {arg}")

    def _base_documents(self, given: Path | None) -> Path | None:
        """The kernel the governing documents were composed from: the deployed one's, unless an earlier sync left
        them behind (BUG-000117). A `--base-kernel` counts when it is that version, or does not say which it is."""
        if self.composed == self.deployed:
            return self.base_kernel
        if given is not None and self.base_kernel is not None:
            try:
                version = self._kernel_version(self.base_kernel, given)
            except SyncError:
                return self.base_kernel
            if version == self.composed:
                return self.base_kernel
        return self._find_base(self.composed, "base-documents")

    def _find_base(self, version: str = "", name: str = "base-kernel") -> Path | None:
        """The kernel release `version` (default: the deployed one), beside the new one's zip or at its git tag."""
        version = version or self.deployed
        arg = self.kernel_arg
        if arg.suffix == ".zip":
            sibling = arg.parent.parent / f"v{version}" / f"kernel-v{version}.zip"
            return self._open(sibling, name) if sibling.is_file() else None
        repo = arg.parent.parent
        archive = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", version, "framework/kernel"], capture_output=True
        )
        if archive.returncode != 0:
            return None
        out = self.tmp / f"{name}-tree"
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(out)
        return out / "framework" / "kernel"

    def _find_cli(self) -> Path | None:
        shipped = self.kernel / "bin" / "catalyst.pyz"
        if shipped.is_file():
            return shipped
        repo = self.kernel.parent.parent
        if (repo / "scripts" / "catalyst" / "__main__.py").is_file():
            out = self.tmp / "catalyst.pyz"
            try:
                import package_release
            except ImportError:  # run from a deployment's single-file CLI: the checkout builds its own (BUG-000036)
                build = (
                    "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import package_release; "
                    "package_release.build_cli(Path(sys.argv[2]), Path(sys.argv[3]))"
                )
                done = subprocess.run(
                    [sys.executable, "-c", build, str(repo / "scripts"), str(repo), str(out)],
                    capture_output=True, text=True, check=False,
                )  # fmt: skip
                if done.returncode != 0:
                    raise SyncError(f"could not build catalyst's CLI from {repo}: {done.stderr.strip()}") from None
                return out
            return package_release.build_cli(repo, out)
        return None

    def close(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


# --- planning -------------------------------------------------------------
def _same(a: Path, b: Path) -> bool:
    """The same content, as the journal sees it: a text file whose line
    endings alone differ (a checkout that converts them) is the same."""
    if not (a.is_file() and b.is_file()):
        return False
    if filecmp.cmp(a, b, shallow=False):
        return True
    one, other = a.read_bytes(), b.read_bytes()
    return b"\0" not in one and b"\0" not in other and one.replace(b"\r\n", b"\n") == other.replace(b"\r\n", b"\n")


def _tree_changes(new: Path, old: Path) -> list[str]:
    rel = lambda base: {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()}
    new_files, old_files = rel(new), rel(old) if old.is_dir() else set()
    return sorted(
        f for f in new_files | old_files if f not in new_files or f not in old_files or not _same(new / f, old / f)
    )


def migrations(index: Path, deployed: str, target: str, owner: str) -> list[dict]:
    if not index.is_file():
        return []
    out = []
    for line in index.read_text(encoding="utf-8").splitlines():
        m = MIGRATION_ROW.match(line)
        if m and vt(m.group(2)) >= vt(deployed) and vt(m.group(3)) <= vt(target):
            out.append(
                {"owner": owner, "file": m.group(1), "from": m.group(2), "to": m.group(3), "summary": m.group(4)}
            )
    return out


MODULE_RELEASE = re.compile(r"\bModule `(\d+(?:\.\d+)*)`")


def module_migrations(
    index: Path, deployed: str, target: str, old_module: str | None, new_module: str | None
) -> list[dict]:
    """A module's migrations for this sync: a row naming the module release it belongs to ("Module `3.3.0`.") is
    due when the module moves across that release, whatever the kernel versions (BUG-000042); a row naming none,
    by the kernel versions, as before."""
    if not index.is_file():
        return []
    out = []
    for line in index.read_text(encoding="utf-8").splitlines():
        m = MIGRATION_ROW.match(line)
        if not m:
            continue
        release = MODULE_RELEASE.search(m.group(4))
        if release:
            due = bool(old_module and new_module) and vt(old_module) < vt(release.group(1)) <= vt(new_module)
        else:
            due = vt(m.group(2)) >= vt(deployed) and vt(m.group(3)) <= vt(target)
        if due:
            out.append(
                {"owner": "module", "file": m.group(1), "from": m.group(2), "to": m.group(3), "summary": m.group(4)}
            )
    return out


def commands_dir(dep: Deployment, override: Path | None) -> Path | None:
    """Where catalyst once wrote command files: --commands-dir, else Claude Code's."""
    if override is not None:
        return override if override.is_absolute() else dep.project_root / override
    return dep.project_root / AGENT_COMMANDS_DIR


def kernel_command_files(kernel: Path) -> list[Path]:
    """The command files a kernel release shipped (`commands/`, or a catalyst
    checkout's `.claude/commands/`) — never `/dogfood`."""
    for folder in (kernel / "commands", kernel.parent.parent / ".claude" / "commands"):
        if folder.is_dir():
            return sorted(p for p in folder.glob("*.md") if p.stem != "dogfood")
    return []


def _command_sources(kernel: Path | None, module: Path | None) -> dict[str, Path]:
    found = {p.stem: p for p in kernel_command_files(kernel)} if kernel else {}
    if module is not None:
        found.update({p.stem: p for p in (module / "commands").glob("*.md")})
    return found


def _module_ranges(dep: Deployment, src: Sources) -> list[tuple[str | None, str, bool]]:
    """(kernel range, which module, whether the sync brings it) for each
    module the sync leaves in place."""
    found = []
    for m in dep.installed():
        if src.module is not None and src.moves(m) and (src.module / "manifest.json").is_file():
            data = json.loads((src.module / "manifest.json").read_text(encoding="utf-8"))
            which = f"{data.get('id', 'the module')} {data.get('version', '')}".strip()
            found.append((data.get("kernelVersion"), which, True))
        else:
            found.append((m.kernel_version, f"{m.id} {m.version}", False))
    return found


def gate_version(dep: Deployment) -> str | None:
    """The kernel version that checks this criterion's pull requests, or None
    when nothing does: the gate runs the CLI of the shared branch as last
    fetched (CLI.md, "The CI workflow"), not the one a sync brings."""
    from catalyst import criterion as cr

    if not (dep.root / cr.CI_WORKFLOW).is_file():
        return None
    res = subprocess.run(
        ["git", "-C", str(dep.root), "show", f"origin/{cr.shared_branch(dep)}:version.txt"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return res.stdout.strip() or None if res.returncode == 0 else None


def plan(dep: Deployment, src: Sources, commands: Path | None) -> Plan:
    from catalyst.versions import satisfies

    gate = gate_version(dep) if src.module is not None else None
    for requires, which, brought in _module_ranges(dep, src):
        if not satisfies(src.version, requires):
            raise SyncError(
                f"{which} works with kernel {requires}, not {src.version}: sync a module release that does "
                f"(--module), or a kernel inside that range"
            )
        if brought and gate and not satisfies(gate, requires):
            raise SyncError(
                f"{which} needs kernel {requires}, and the shared criterion's gate still runs {gate}: it checks "
                f"every pull request with the CLI of the shared branch, which could not read this module. "
                f"Sync the kernel alone first (without --module), publish and merge it, pull, then sync the module"
            )
    mod = src.target
    new_mod_version = (
        (src.module / "version.txt").read_text(encoding="utf-8").strip()
        if src.module and (src.module / "version.txt").is_file()
        else None
    )
    p = Plan(src.deployed, src.version, getattr(mod, "version", None) if mod else None, new_mod_version)
    root = dep.root
    if src.cli is not None and not _same(src.cli, root / "bin" / "catalyst.pyz"):
        p.actions.append(Action("cli", ".criterion/bin/catalyst.pyz", "update", f"catalyst {src.version}"))
    for name, source in (
        ("INVARIANTS.md", src.kernel / "INVARIANTS.md"),
        ("INVARIANTS.module.md", src.root_invariants(dep)),
    ):
        if source is not None and source.is_file() and not _same(source, root / name):
            p.actions.append(
                Action("invariants", f".criterion/{name}", "add" if not (root / name).exists() else "update")
            )
    for rel in VERBATIM:
        new_doc, mine = src.kernel / rel, root / rel
        if not new_doc.is_file() or _same(new_doc, mine):
            continue
        base_doc = src.base_kernel / rel if src.base_kernel else None
        if not mine.exists():
            p.actions.append(Action("kernel-doc", f".criterion/{rel}", "add"))
        elif base_doc is not None and _same(base_doc, mine):
            p.actions.append(Action("kernel-doc", f".criterion/{rel}", "update"))
        else:
            p.actions.append(
                Action(
                    "kernel-doc",
                    f".criterion/{rel}",
                    "conflict",
                    "differs from the release it came from: compare by hand",
                )
            )
    if src.module is not None and mod is not None:
        changed = _tree_changes(src.module, root / "modules" / mod.id)
        if changed:
            p.actions.append(
                Action(
                    "module",
                    f".criterion/modules/{mod.id}",
                    "update",
                    f"{len(changed)} file(s), {p.from_module} -> {p.to_module}",
                )
            )
    if mod is not None:
        from catalyst import modules

        unrecorded = [m.id for m in dep.installed() if modules.needs_record(root, m.id)]
        if any(a.kind == "module" for a in p.actions) or unrecorded:
            moved = [mod.id] if any(a.kind == "module" for a in p.actions) else []
            named = ", ".join(dict.fromkeys(moved + unrecorded))
            p.actions.append(
                Action(
                    "record",
                    f".criterion/{modules.RECORD}",
                    "update" if (root / modules.RECORD).is_file() else "add",
                    f"what {named} is and where it came from",
                )
            )
    # with or without a module: the kernel's own part of them changes too (BUG-000117)
    moving = src.composed != p.to_kernel or any(a.kind == "module" for a in p.actions)
    if moving and src.base_documents is not None:
        params = compose.deployed_params(root, dep.module.id if dep.module else "")
        for r in compose.recompose(
            root,
            params,
            (src.base_documents, src.base_list(dep)),
            (src.kernel, src.new_list(dep)),
            write=False,
        ):
            if r.changed or r.frozen:
                p.actions.append(
                    Action(
                        "document",
                        f".criterion/{r.path}",
                        "skip" if r.frozen else ("conflict" if r.conflicts else "update"),
                        "frozen" if r.frozen else (f"{r.conflicts} conflict(s)" if r.conflicts else ""),
                    )
                )
    elif moving:
        p.actions.append(
            Action(
                "document",
                "governing documents",
                "skip",
                f"no base kernel {src.composed} found: pass --base-kernel to recompose",
            )
        )
    if commands is not None and commands.is_dir():
        p.actions += _retired_commands(dep, src, commands)
    settings = dep.project_root / ".claude" / "settings.json"
    if _catalyst_hooks(settings)[1]:
        p.actions.append(
            Action(
                "agent-hook",
                _rel(dep, settings),
                "remove",
                "catalyst's hooks: `catalyst agent install claude-code` holds them at user level",
            )
        )
    deployed_defs = root / "definitions"
    for source in (src.kernel, src.module):
        for folder in (
            sorted((source / "definitions").iterdir()) if source and (source / "definitions").is_dir() else []
        ):
            if folder.is_dir() and not (deployed_defs / f"{folder.name}.md").exists():
                p.actions.append(
                    Action(
                        "definition",
                        f".criterion/definitions/{folder.name}.md",
                        "add",
                        "new entity type; existing definitions are never touched (INV-23)",
                    )
                )
    from catalyst import guides

    for manifest, module_dir in _guide_sources(dep, src):
        for name, guide in sorted(manifest.guides.items()):
            if (
                not (deployed_defs.parent / "guides" / f"{name}.md").exists()
                and guides.template_path(module_dir, name, guide.version).is_file()
            ):
                p.actions.append(
                    Action(
                        "guide",
                        f".criterion/guides/{name}.md",
                        "add",
                        f"{manifest.id}'s guide, rendered from v{guide.version}; a deployed guide is never touched "
                        "(fw-STRUCTURE-000039)",
                    )
                )
    planned = {a.target for a in p.actions}
    for etd in _generated_types(src):  # a v3 type's definition, generated when the module ships none
        from catalyst import generate

        target = f".criterion/definitions/{generate.type_slug(etd)}.md"
        if target not in planned and not (deployed_defs / f"{generate.type_slug(etd)}.md").exists():
            p.actions.append(Action("definition", target, "add", "new entity type, defined in module.yaml (generated)"))
    for etd in _module_types(src):  # a type the deployment has no folder for: scaffolded as init does
        from catalyst.init import type_rel

        if dep.folder(etd) is None:
            p.actions.append(
                Action(
                    "type-folder",
                    f".criterion/{type_rel(etd)}",
                    "add",
                    "new entity type: its folder, templates and index",
                )
            )
    p.actions += _retired_types(dep)
    pointer = _old_pointer(dep)
    if pointer is not None:
        p.actions.append(_conversion(dep, pointer))
    if p.from_kernel != p.to_kernel:
        p.actions.append(
            Action("version", ".criterion/version.txt + pointer", "update", f"{p.from_kernel} -> {p.to_kernel}")
        )
    p.migrations = migrations(src.kernel / "migrations" / "migrations.md", src.deployed, src.version, "kernel")
    if src.module is not None:
        from catalyst import modules

        old = modules.deployed_identity(src.base_module)["version"] if src.base_module else None
        new = modules.deployed_identity(src.module)["version"]
        index = src.module / "migrations" / "migrations.md"
        p.migrations += module_migrations(index, src.deployed, src.version, old, new)
    p.migrations.sort(key=lambda m: (vt(m["to"]), m["owner"] != "kernel"))
    return p


def _old_pointer(dep: Deployment) -> Path | None:
    """The project's `catalyst.toml` when it is in the old layout, which a sync converts (fw-STRUCTURE-000042)."""
    path = None if dep.standalone else project_file.find(dep.project_root)
    return path if path is not None and project_file.is_flat(path) else None


def _conversion(dep: Deployment, path: Path) -> Action:
    """The action that writes `path` in sections; a conflict when it contradicts itself, a person's to settle."""
    from catalyst import proc

    problems = project_file.section_problems(path, bool(proc.git(dep.root, "remote").stdout.strip()))
    if problems:
        return Action("project-file", path.name, "conflict", "; ".join(problems))
    lost = project_file.comments(path)
    return Action(
        "project-file",
        path.name,
        "update",
        "written in sections" + (f"; its {lost} comment line(s) are not kept" if lost else ""),
    )


# Kernel types a release dropped: their folder and definition leave a
# deployment that holds none of them; one that holds some keeps them (L7).
RETIRED_TYPES = {"meta-tag": ("development/meta-tags", "tag-*.md", "0.69.0")}  # decision B4


def _retired_types(dep: Deployment) -> list[Action]:
    out, gate = [], gate_version(dep)
    for name, (folder, pattern, since) in RETIRED_TYPES.items():
        where, definition = dep.root / folder, dep.root / "definitions" / f"{name}.md"
        if not (where.is_dir() or definition.is_file()):
            continue
        if gate is not None and vt(gate) < vt(since):  # the shared gate's older checker still requires the type
            out.append(
                Action(
                    "retired-type",
                    f".criterion/{folder}",
                    "skip",
                    f"the {name} type is dropped: removed at the next sync, once the shared criterion runs {since}",
                )
            )
            continue
        if where.is_dir() and any(where.rglob(pattern)):
            out.append(
                Action(
                    "retired-type", f".criterion/{folder}", "skip", f"the {name} type is dropped; kept, it holds some"
                )
            )
            continue
        out.append(
            Action("retired-type", f".criterion/{folder}", "remove", f"the {name} type is dropped; it holds none")
        )
    return out


def _retired_commands(dep: Deployment, src: Sources, commands: Path) -> list[Action]:
    """Command files catalyst wrote (a §4 command's file as a release shipped
    it, or a generated one that defers to `catalyst spec`): removed. One edited
    locally: left to the user. Anything else (`/dogfood`, the user's own): kept."""
    from catalyst.spec import SpecError, load_section4

    try:
        s = load_section4(dep)
        names = set(s.bullets) | set(s.aliases)
    except (OSError, SpecError):
        names = set()
    shipped: dict[str, list[Path]] = {}
    for kernel, module in ((src.base_kernel, src.base_module), (src.kernel, src.module)):
        for name, path in _command_sources(kernel, module).items():
            shipped.setdefault(name, []).append(path)
    out = []
    for path in sorted(commands.glob("*.md")):
        name = path.stem
        if name not in names and name not in shipped:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(_same(source, path) for source in shipped.get(name, [])) or f"catalyst spec {name}" in text:
            out.append(Action("command", _rel(dep, path), "remove", "served by `catalyst mcp` now"))
        else:
            out.append(
                Action(
                    "command",
                    _rel(dep, path),
                    "conflict",
                    "edited locally: catalyst no longer writes command files — remove it by hand",
                )
            )
    return out


def _catalyst_hooks(settings: Path) -> tuple[dict, bool]:
    """The project's agent settings without catalyst's hooks, and whether it had any."""
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, False
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return data, False
    found = False
    for event in list(hooks):
        kept = [
            h for h in hooks[event] if not re.search(r"catalyst(?:\.pyz|\.cmd)?\W+hook\b|stop_hook\.py", json.dumps(h))
        ]
        found |= len(kept) != len(hooks[event])
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del data["hooks"]
    return data, found


def _rel(dep: Deployment, path: Path) -> str:
    try:
        return path.relative_to(dep.project_root).as_posix()
    except ValueError:
        return path.as_posix()


# --- applying -------------------------------------------------------------
def _manifest(src: Sources):
    from module_loader import load_module

    return load_module(module_dir=src.module) if src.module is not None else None


def _guide_sources(dep: Deployment, src: Sources) -> list:
    """(manifest, module directory) of each installed module, for its guides:
    the module being moved read from the release it moves to (`src.module`),
    every other one from its deployed copy."""
    from module_loader import load_module

    moving = src.target.id if src.target is not None and src.module is not None else None
    out = []
    for m in dep.installed():
        if m.id == moving:
            target = load_module(module_dir=src.module)
            if target is not None:
                out.append((target, src.module))
        else:
            out.append((m, dep.root / "modules" / m.id))
    return out


def _module_types(src: Sources) -> list:
    """Every type the target module declares."""
    manifest = _manifest(src)
    return sorted(manifest.entity_types.values(), key=lambda e: e.id_prefix) if manifest else []


def _generated_types(src: Sources) -> list:
    """The types a v3 module declares in its module.yaml (module v3, M3)."""
    return [e for e in _module_types(src) if e.generated]


def _latest_definition(folder: Path) -> Path | None:
    found = [
        (int(m.group(1)), p) for p in folder.glob("DEFINITION-*-v*.md") if (m := re.search(r"-v(\d+)\.md$", p.name))
    ]
    return max(found)[1] if found else None


def apply(
    dep: Deployment, src: Sources, commands: Path | None, actor: str, intent: list[str]
) -> tuple[Plan, list[Path]]:
    p = plan(dep, src, commands)
    blocking = [a for a in p.actions if a.change == "conflict" and a.kind == "document"]
    if blocking:
        raise SyncError(
            "recompose would leave conflicts in "
            + ", ".join(a.target for a in blocking)
            + ": resolve with `catalyst recompose` by hand, then sync"
        )
    unclear = next((a for a in p.actions if a.change == "conflict" and a.kind == "project-file"), None)
    if unclear is not None:
        raise SyncError(f"{unclear.target} cannot be written in sections yet: {unclear.detail}")
    root, touched = dep.root, []
    mod = src.target
    for a in p.actions:
        if a.kind == "cli":
            shutil.copyfile(src.cli, root / "bin" / "catalyst.pyz")
            touched.append(root / "bin" / "catalyst.pyz")
            # the CI gate verifies the vendored checker against its recorded hash: a criterion that has the gate
            # gets the new CLI's hash with it, so the sync leaves it consistent however it is published (BUG-000071)
            from catalyst.criterion import GATE_HASH, write_gate_hash

            if (root / GATE_HASH).is_file() and write_gate_hash(dep):
                touched.append(root / GATE_HASH)
        elif a.kind == "kernel-doc" and a.change in ("add", "update"):
            rel = a.target.removeprefix(".criterion/")
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src.kernel / rel, root / rel)
            touched.append(root / rel)
        elif a.kind == "invariants":
            name = Path(a.target).name
            source = src.kernel / name if name == "INVARIANTS.md" else src.root_invariants(dep)
            shutil.copyfile(source, root / name)
            touched.append(root / name)
    if any(a.kind == "module" for a in p.actions):
        target = root / "modules" / mod.id
        before = {f.relative_to(target).as_posix() for f in target.rglob("*") if f.is_file()}
        shutil.rmtree(target)
        shutil.copytree(src.module, target)
        after = {f.relative_to(target).as_posix() for f in target.rglob("*") if f.is_file()}
        touched += [
            target / f
            for f in sorted(before | after)
            if f not in after or f not in before or not _same(target / f, src.base_module / f)
        ]
    if mod is not None and any(a.kind == "record" for a in p.actions):
        from catalyst import modules

        if any(a.kind == "module" for a in p.actions) or modules.needs_record(root, mod.id):
            touched.append(modules.record(root, mod.id, *modules.source_of(src.module_arg), kernel=src.version))
        for other in dep.installed():  # one installed before the record existed: recorded as it is
            if other.id != mod.id and modules.needs_record(root, other.id):
                touched.append(modules.record(root, other.id, None, None))
    params = compose.deployed_params(root, dep.module.id if dep.module else "")
    if src.base_documents is not None and any(a.kind == "document" for a in p.actions):
        for r in compose.recompose(
            root, params, (src.base_documents, src.base_list(dep)), (src.kernel, dep.module_dirs())
        ):
            if r.changed:
                touched.append(root / r.path)
    record = root / compose.PARAMS_FILE
    params.kernel = src.version if src.base_documents is not None else src.composed
    if record.is_file():  # an older deployment without one reads its parameters back from its documents
        fresh = json.dumps(params.as_dict(), indent=2) + "\n"
        if record.read_text(encoding="utf-8").strip() != fresh.strip():
            record.write_text(fresh, encoding="utf-8")
            touched.append(record)
    for a in p.actions:
        if a.kind == "command" and a.change == "remove":
            target = dep.project_root / a.target
            target.unlink()
            touched.append(target)
            if not any(target.parent.iterdir()):
                target.parent.rmdir()
        elif a.kind == "agent-hook":
            settings = dep.project_root / a.target
            data, _ = _catalyst_hooks(settings)
            if data:
                settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            else:
                settings.unlink()
            touched.append(settings)
        elif a.kind == "definition":
            name = Path(a.target).stem
            for source in (src.kernel, root / "modules" / mod.id if mod else None):
                latest = _latest_definition(source / "definitions" / name) if source else None
                if latest is not None:
                    (root / "definitions" / f"{name}.md").write_text(
                        latest.read_text(encoding="utf-8"), encoding="utf-8"
                    )
                    touched.append(root / "definitions" / f"{name}.md")
                    break
            else:
                from catalyst import generate

                for etd in _generated_types(src):
                    if generate.type_slug(etd) == name:
                        (root / "definitions" / f"{name}.md").write_text(generate.definition(etd), encoding="utf-8")
                        touched.append(root / "definitions" / f"{name}.md")
        elif a.kind == "guide":
            from catalyst import guides

            name = Path(a.target).stem
            for manifest, module_dir in _guide_sources(dep, src):
                if name in manifest.guides:
                    touched += guides.deploy_missing(root, manifest, module_dir, dep.pointer, only=name)
                    break
        elif a.kind == "type-folder" and src.module is not None:
            from catalyst import init as init_mod

            manifest = _manifest(src)
            etd = next(e for e in _module_types(src) if f".criterion/{init_mod.type_rel(e)}" == a.target)
            init_mod.PARAMS = compose.deployed_params(root, mod.id) if mod else None
            init_mod.scaffold_type(root, src.module, manifest, etd, datetime.date.today().isoformat())
            touched += sorted(f for f in (root / init_mod.type_rel(etd)).rglob("*") if f.is_file())
        elif a.kind == "retired-type" and a.change == "remove":
            name = next(n for n, (folder, *_) in RETIRED_TYPES.items() if a.target == f".criterion/{folder}")
            where, definition = root / RETIRED_TYPES[name][0], root / "definitions" / f"{name}.md"
            gone = [f for f in where.rglob("*") if f.is_file()] if where.is_dir() else []
            gone += [definition] if definition.is_file() else []
            if where.is_dir():
                shutil.rmtree(where)
            definition.unlink(missing_ok=True)
            touched += gone
        elif a.kind == "project-file":
            pointer = dep.project_root / a.target
            project_file.write(pointer, project_file.read(pointer))
            touched.append(pointer)
        elif a.kind == "version":
            (root / "version.txt").write_text(src.version + "\n", encoding="utf-8")
            touched.append(root / "version.txt")
            pointer = project_file.find(dep.project_root)
            if pointer is not None and not dep.standalone:
                data = project_file.read(pointer)
                fresh = {**data, "kernel_version": src.version, "updated": datetime.date.today().isoformat()}
                # A release bump may already have set the version, on the day of the sync: the pointer is then
                # left as it is, never journaled unchanged (BUG-000069), which would stop the sync half-applied.
                if fresh != data:
                    project_file.write(pointer, fresh)
                    touched.append(pointer)
    if touched:
        artifact = f"kernel {src.version}" + (f", module {mod.id} {p.to_module}" if p.to_module else "")
        journal.append(
            dep,
            journal.AppendRequest(
                command="/sync-framework",
                action="sync",
                artifact=artifact,
                targets=[],
                intent=intent or [f"Sync to {artifact} (catalyst sync apply)"],
                files=[str(t) for t in dict.fromkeys(touched)],
                actor=actor,
                tier="chore",
                allow_unchanged=True,  # it may restore a file as the install journaled it (BUG-000107)
                extra={"verification": p.verification},
            ),
        )
    return p, touched


def refresh_runtime(dep: Deployment) -> str | None:
    """Bring the criterion's own runtime (`.venv`) to its vendored CLI, when
    it has one: the launcher and the hooks run that runtime, and one older
    than what a sync deployed misreads it. The version now installed, or
    None when nothing changed."""
    from catalyst import runtime as rt

    pyz = dep.root / "bin" / "catalyst.pyz"
    if not (dep.root / ".venv").is_dir() or not pyz.is_file():
        return None
    version = rt.pyz_version(pyz)
    _, changed = rt.install_into(dep.root, version, pyz)
    return version if changed else None


# --- text -----------------------------------------------------------------
def render(p: Plan, applied: bool = False) -> str:
    head = f"kernel {p.from_kernel} -> {p.to_kernel}"
    if p.to_module:
        head += f"; module {p.from_module} -> {p.to_module}"
    lines = [("Synced: " if applied else "Plan: ") + head]
    lines += [f"  {a.change:>8}  {a.kind:<10} {a.target}" + (f"  ({a.detail})" if a.detail else "") for a in p.actions]
    if not p.actions:
        lines.append("  nothing to change")
    if p.migrations:
        lines.append("Migrations — their judgment steps are the agent's, in this order:")
        lines += [f"  {m['owner']} {m['file']} ({m['from']} -> {m['to']})" for m in p.migrations]
    if p.actions and p.verification == WAIVED:
        lines.append("Four-eyes verification: not needed, only the CLI and the version change.")
    elif p.actions:
        lines.append("Four-eyes verification: needed, by two independent sub-agents.")
        if applied:
            lines.append(
                "  Once both approve, record it: catalyst journal append --command /sync-framework --action sync "
                f'--tier chore --artifact "{approval(p.to_kernel)}" --file .criterion/DEPLOYMENT.md --allow-unchanged '
                '--intent "<what each verifier checked>"'
            )
    return "\n".join(lines) + "\n"
