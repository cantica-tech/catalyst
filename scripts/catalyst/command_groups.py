"""Command groups: `catalyst <group> …`, run by the program an installed module declares (REQ-000152).

A module names its group and program in `module.yaml`:

```yaml
command_group:
  name: example            # catalyst example …
  program: program/example.pyz
  summary: what the group is for
```

The program is one self-contained Python file (`.py` or `.pyz`) the module ships, so it arrives with the module, in
the criterion. The kernel names no group (L9): it reads the installed modules at each run, and its own commands
always win.

This lets a module run code on a person's machine, and a colleague receives that code through a shared criterion
without installing anything. So a machine runs a program only once somebody there has trusted that exact file
(`catalyst module trust`): its SHA-256 is kept in `$CATALYST_HOME/trusted-programs.json`, never in the criterion, and
a changed program is a new one.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from catalyst.deployment import Deployment
    from module_loader import ModuleManifest

TRUSTED = "trusted-programs.json"
"""This machine's trusted programs, in `$CATALYST_HOME`."""

EXIT_ASK = 3
"""catalyst is asking: the program is not trusted here yet."""

SUFFIXES = (".py", ".pyz")
"""What a program may be: catalyst runs it with its own Python, the same on every system."""

KEYS = ("name", "program", "summary")
"""The keys of `command_group`; `name` and `program` are required."""

_NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")


class GroupError(Exception):
    """A module's program cannot be read or trusted."""


@dataclass(frozen=True)
class Group:
    """One module's command group, as installed."""

    name: str
    module: str  # the module's id
    version: str  # the module's version
    program: Path  # the program's file
    summary: str = ""

    def sha256(self) -> str:
        """The program's SHA-256: what a machine trusts."""
        try:
            return hashlib.sha256(self.program.read_bytes()).hexdigest()
        except OSError as exc:
            raise GroupError(f"the program of module {self.module} cannot be read: {exc}") from None


def module_problems(manifest: ModuleManifest, tree: Path) -> list[str]:
    """What is wrong with the group `manifest` declares, its program looked for in the module's `tree`."""
    from catalyst.modules import NOT_SHIPPED

    raw = manifest.command_group
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["`command_group` is an object with `name` and `program`"]
    out = [f"`command_group.{k}` is not a key it has ({', '.join(KEYS)})" for k in raw if k not in KEYS]
    if not isinstance(raw.get("name"), str) or not _NAME.match(raw["name"]):
        out.append("`command_group.name` is 2 to 31 lower-case letters, digits or dashes, starting with a letter")
    if "summary" in raw and not isinstance(raw["summary"], str):
        out.append("`command_group.summary` is text")
    program = raw.get("program")
    if not isinstance(program, str) or not program.endswith(SUFFIXES):
        return [*out, "`command_group.program` is a `.py` or `.pyz` file of the module"]
    parts = PurePosixPath(program).parts
    if "\\" in program or ":" in program or PurePosixPath(program).is_absolute() or ".." in parts:
        return [*out, "`command_group.program` is a path inside the module, with `/`"]
    if any(p.startswith(".") or p in NOT_SHIPPED for p in parts):
        out.append(f"`command_group.program` {program} is in a folder a release leaves out")
    file = tree / program
    if not file.is_file() or not file.resolve().is_relative_to(tree.resolve()):
        out.append(f"`command_group.program` {program} is not a file of the module")
    return out


def group_name(manifest: ModuleManifest) -> str | None:
    """The name of the group `manifest` declares; None without one."""
    raw = manifest.command_group
    name = raw.get("name") if isinstance(raw, dict) else None
    return name if isinstance(name, str) else None


def kernel_commands() -> set[str]:
    """The kernel's own top-level commands: no group may take one's name."""
    from catalyst.__main__ import build_parser, top_commands

    return set(top_commands(build_parser()))


def clash(manifest: ModuleManifest, installed: list[ModuleManifest]) -> str | None:
    """Whose name the module's group takes: the kernel's or an installed module's; None when it is free."""
    name = group_name(manifest)
    if name is None:
        return None
    if name in kernel_commands():
        return f"its command group `{name}` is also a command of the kernel"
    for m in installed:
        if m.id != manifest.id and group_name(m) == name:
            return f"its command group `{name}` is also a command group of the module {m.id}"
    return None


def problems(dep: Deployment) -> list[str]:
    """What is wrong with the installed modules' groups, for `catalyst check`."""
    out: list[str] = []
    modules = dep.installed()
    for i, m in enumerate(modules):
        out += [f"module {m.id}: {p}" for p in module_problems(m, dep.root / "modules" / m.id)]
        if found := clash(m, modules[:i]):
            out.append(f"module {m.id}: {found}")
    return out


def groups(dep: Deployment) -> dict[str, Group]:
    """The groups that can run here, by name: well formed, and taking no one's name."""
    out: dict[str, Group] = {}
    modules = dep.installed()
    for i, m in enumerate(modules):
        tree = dep.root / "modules" / m.id
        raw: Any = m.command_group
        if raw is None or module_problems(m, tree) or clash(m, modules[:i]):
            continue
        out[raw["name"]] = Group(raw["name"], m.id, m.version, tree / raw["program"], raw.get("summary", ""))
    return out


# --- trust ----------------------------------------------------------------------
def trusted_path() -> Path:
    """`$CATALYST_HOME/trusted-programs.json`."""
    import project_file

    return project_file.home() / TRUSTED


def _trusted() -> list[dict]:
    """The machine's trusted programs. A file that cannot be read trusts nothing."""
    try:
        data = json.loads(trusted_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = data.get("programs") if isinstance(data, dict) else None
    return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []


def is_trusted(group: Group, digest: str) -> bool:
    """Whether this machine trusts the file `digest` names, for this module's group."""
    return any(
        (e.get("sha256"), e.get("module"), e.get("group")) == (digest, group.module, group.name) for e in _trusted()
    )


def trust(group: Group, digest: str) -> Path:
    """Record that this machine trusts the file `digest` names as `group`'s program, and return the record's path."""
    if group.sha256() != digest:
        raise GroupError(f"the program of module {group.module} changed while it was being trusted: look at it again")
    path = trusted_path()
    entry = {
        "module": group.module,
        "version": group.version,
        "group": group.name,
        "sha256": digest,
        "trusted": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"programs": [*_trusted(), entry]}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def describe(group: Group, digest: str) -> str:
    """What a person is asked to trust."""
    return (
        f"catalyst {group.name} runs a program of the module {group.module} {group.version} on this machine, "
        "with your rights:\n"
        f"    file    {group.program}\n"
        f"    sha256  {digest}\n"
    )


def notes(dep: Deployment) -> list[str]:
    """One line for each group whose program this machine does not trust yet, said after an install or a sync."""
    out = []
    for g in groups(dep).values():
        if not is_trusted(g, g.sha256()):
            out.append(
                f"`catalyst {g.name}` runs a program of the module {g.module}, not trusted on this machine yet: "
                f"`catalyst module trust {g.module}` shows it."
            )
    return out


# --- run ------------------------------------------------------------------------
def cli() -> list[str]:
    """The command that runs this same catalyst, for a program to call it back."""
    if sys.argv and sys.argv[0].endswith(".pyz"):
        return [sys.executable, str(Path(sys.argv[0]).resolve())]
    return [sys.executable, "-m", "catalyst"]


def environment(dep: Deployment, group: Group) -> dict[str, str]:
    """The program's environment: this one, and where the project, its criterion and catalyst are."""
    from catalyst import command_log

    env = {
        **os.environ,
        "CATALYST_PROJECT": str(dep.project_root),
        "CATALYST_CRITERION": str(dep.root),
        "CATALYST_CLI": json.dumps(cli()),
        command_log.ENV: f"catalyst-{group.module}",
    }
    if not sys.argv[0].endswith(".pyz"):  # from a checkout, `-m catalyst` needs its scripts/ on the path
        here = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = os.pathsep.join([here, *filter(None, [os.environ.get("PYTHONPATH")])])
    return env


def run(dep: Deployment, group: Group, args: list[str]) -> int:
    """Run `group`'s program with `args` from the project's root and return its exit code; `EXIT_ASK`, running
    nothing, when this machine does not trust it."""
    digest = group.sha256()
    if not is_trusted(group, digest):
        sys.stderr.write(describe(group, digest))
        print(
            f"catalyst: not trusted on this machine: once the user agrees, `catalyst module trust {group.module} --yes`",
            file=sys.stderr,
        )
        return EXIT_ASK
    sys.stdout.flush()
    # -P: the program is the one file that was trusted, never a module lying beside it
    done = subprocess.run(
        [sys.executable, "-P", str(group.program), *args],
        cwd=dep.project_root,
        env=environment(dep, group),
        check=False,
    )
    return done.returncode if done.returncode >= 0 else 128 - done.returncode
