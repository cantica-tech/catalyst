"""The project file: the one file catalyst keeps in a project (ADR-010).

`catalyst.toml` at the project root names the project and pins its versions;
it never holds a path. Deployments made before it carry `<name>.catalyst`
(JSON) instead, read for one minor (ADR-009). `catalyst.toml` has one section
per subject (`SECTIONS`, fw-STRUCTURE-000042). Both are read into the same
dictionary, whose keys are the legacy pointer's, so callers never care which
file a project has.

`catalyst.toml` was once flat: those same keys as `key = value` lines, with no
section. `read` refuses such a file (`OldLayoutError`), except inside
`old_layout_accepted`: only the commands that convert it, or that hand a project
to its own catalyst, use it. `write` never writes one.

Stdlib only. `tomllib` (Python 3.11+) is imported only when a TOML file is
read, so a legacy JSON pointer still works on an older Python.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import re
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

NAME = "catalyst.toml"

# Every key a project file may carry: (key, type, meaning, what checks it). `FORMAT.md` §1's table is generated
# from this (R4.4 phase 3), and `gen_docs.py --check` fails when the code reads a key this does not list.
KEYS: tuple[tuple[str, str, str, str], ...] = (
    (
        "project_name",
        "string",
        "The project's name: its criterion is `$CATALYST_HOME/projects/<project_name>/criterion`.",
        "—",
    ),
    (
        "format",
        "string",
        "The format version this deployment is written in: `1.0-rc` today, `1.0` read ahead of the release.",
        "`check`: warning if absent, error if not supported.",
    ),
    (
        "kernel_version",
        "string",
        "The kernel version the deployment is at.",
        "Structure: must equal the criterion's `version.txt` (`version drift`).",
    ),
    (
        "module",
        "string",
        "The first installed module's id; `modules/modules.json` records every one.",
        "A module that cannot be found leaves the checks kernel-only (the check's scope line says so).",
    ),
    (
        "agent",
        "string",
        "The project's default agent, e.g. `claude-code` (`unknown` if none was given). Each user's own choice wins: `catalyst open --agent <id>` records it in `$CATALYST_HOME/projects/<name>/agent`, never here.",
        "—",
    ),
    (
        "workspace",
        "string",
        "Optional: the VS Code workspace this project is a member of; it inherits that workspace criterion's rules, domains, roles template and, when it has none, its pointer to catalyst-users (R3.1b, design 29).",
        "—",
    ),
    (
        "role_check",
        "string",
        "Optional: `enforce` (the default) or `warn`. A writing verb refuses a signer whose grants from catalyst-users do not allow its command, or warns with `warn` (decision D5, design 29).",
        "—",
    ),
    (
        "embed_origins",
        "string",
        "Optional: the origins, comma-separated (`https://wiki.example.com, http://localhost:3000`), whose pages may read this criterion through `catalyst serve --local` (decision B8): their reads get CORS headers, each with its reader's token; nothing is written. Absent: no other origin.",
        "`serve` refuses an origin that is not `scheme://host[:port]`.",
    ),
    (
        "analysis_passes",
        "integer",
        "Optional: the default number of independent passes of an analysis, `2` (four-eyes, the default) or `1`; `catalyst analysis start --passes` overrides it for one analysis.",
        "`catalyst analysis start` refuses another value.",
    ),
    (
        "governance",
        "string",
        "Optional. `suspended`: the owner suspended enforcement — `catalyst hook stop` reports it and never blocks; `catalyst check` still reports everything.",
        "—",
    ),
    (
        "share",
        "string",
        "Optional: the criterion's sharing driver, `git`, `serve` or `local` (`catalyst share`). Absent: `git` when the criterion has a remote or `catalyst_repo_url` is set, else `local`.",
        "An unknown driver is refused by `catalyst share`.",
    ),
    (
        "share_url",
        "string",
        "With `share = \"serve\"`: the server's URL (`catalyst serve`). Each user's token for it is in `$CATALYST_HOME/credentials` (`catalyst share login`), never here.",
        "`catalyst share` refuses `serve` without it.",
    ),
    (
        "product_provider",
        "string",
        "Optional: the product repository's provider, `github`, `gitlab`, `forgejo` or `git` (design 35 §3, fw-STRUCTURE-000030), chosen at `catalyst init`. Absent: read from `origin`'s URL (a public host), else plain git. A self-hosted server is never guessed from its URL: it is named here.",
        "An unknown provider is refused where catalyst reaches the provider.",
    ),
    (
        "product_provider_api",
        "string",
        "Optional: a self-hosted product provider's REST root, e.g. `http://localhost:3000/api/v1` for the local Forgejo `catalyst setup` starts. Absent: the public host's.",
        "—",
    ),
    (
        "criterion_provider",
        "string",
        "Optional: the criterion repository's provider, as `product_provider`; the two may differ. Absent: read from `catalyst_repo_url`.",
        "An unknown provider is refused where catalyst reaches the provider.",
    ),
    (
        "criterion_provider_api",
        "string",
        "Optional: a self-hosted criterion provider's REST root, as `product_provider_api`.",
        "—",
    ),
    (
        "catalyst_repo_url",
        "string or null",
        "The criterion repository's URL, when shared through git (INV-18).",
        "—",
    ),
    ("criterion_branch", "string or null", "The shared branch; `null` means `criterion`.", "—"),
    ("created_by", "string or null", "The installing user's name (`ACCESS-CONTROL.md`). Informational.", "—"),
    ("created", "date", "When the project file was written.", "—"),
    ("updated", "date", "When it last changed.", "—"),
    (
        "journal_since",
        "string",
        'The baseline for changes made outside catalyst: the product commit after which every commit\'s changes must be in the journal (`catalyst init` writes `HEAD`); `""` checks the whole history.',
        "`check`: warning if absent (history not checked); unrecorded changes after it reported (§7).",
    ),
    (
        "strict_journal",
        "boolean",
        "Optional, default `false`: `true` makes unrecorded changes errors before format `1.0`.",
        "—",
    ),
)
# Where each key sits in the file: key -> (section, name). A key not listed stays at the top level.
SECTIONS: dict[str, tuple[str, str]] = {
    "project_name": ("project", "name"),
    "workspace": ("project", "workspace"),
    "created": ("project", "created"),
    "created_by": ("project", "created_by"),
    "updated": ("project", "updated"),
    "kernel_version": ("catalyst", "kernel"),
    "module": ("catalyst", "module"),
    "agent": ("catalyst", "agent"),
    "catalyst_repo_url": ("criterion", "url"),
    "criterion_branch": ("criterion", "branch"),
    "criterion_provider": ("criterion", "provider"),
    "criterion_provider_api": ("criterion", "provider_api"),
    "share": ("criterion", "share"),
    "share_url": ("criterion", "server"),
    "product_provider": ("product", "provider"),
    "product_provider_api": ("product", "provider_api"),
    "journal_since": ("journal", "since"),
    "strict_journal": ("journal", "strict"),
    "governance": ("policy", "enforcement"),
    "role_check": ("policy", "role_check"),
    "analysis_passes": ("policy", "analysis_passes"),
    "embed_origins": ("serve", "embed_origins"),
}
# The section every `catalyst.toml` has, unless it is in the old layout; `format` tells nothing.
LAYOUT_SECTION = "project"
# Keys that say what another key already tells: dropped whenever the file is written.
REMOVED_KEYS = ("repoed", "catalyst_repo")
# Keys only an older project file carries: read, never written.
LEGACY_KEYS: tuple[tuple[str, str], ...] = (
    (
        "repoed",
        "Whether the deployment is shared, before `share`, `catalyst_repo_url` and the criterion's git remote alone told it; ignored, and dropped when the file is next written.",
    ),
    (
        "catalyst_repo",
        "The criterion repository's name, which its URL holds; ignored, and dropped when the file is next written.",
    ),
    ("name", "`project_name` before it had that name."),
    ("framework_version", "`kernel_version` before 0.35.0."),
    ("agent-source", "A path to the criterion, written by kernels before 0.37.0; honoured when present."),
    (
        "identity",
        "`local` or `oidc` (0.105.x, design 28); migration 0.106.0 moves the pointer into `IAM/identity.json`.",
    ),
    ("identity_issuer", "The provider's issuer (0.105.x); migration 0.106.0 moves it into `IAM/identity.json`."),
    ("identity_client", "The provider's login client (0.105.x); migration 0.106.0 moves it into `IAM/identity.json`."),
)
LEGACY_SUFFIX = ".catalyst"
HEADER = (
    "# catalyst project file: names this project's criterion "
    "($HOME/.catalyst/projects/<name>/criterion). Never a path.\n"
)
# The header of a file in the old layout.
OLD_HEADER = HEADER.replace("<name>", "<project_name>", 1)


class OldLayoutError(Exception):
    """A `catalyst.toml` in the old, flat layout, which only its conversion reads (fw-STRUCTURE-000042)."""

    def __init__(self, path: Path) -> None:
        super().__init__(
            f"{path} is in the old layout, without sections, which this catalyst no longer reads: "
            "`catalyst migrate --apply` converts it"
        )


_ACCEPTED: ContextVar[bool] = ContextVar("old_layout_accepted", default=False)


@contextlib.contextmanager
def old_layout_accepted() -> Iterator[None]:
    """Within it (or a function it decorates), `read` also reads a `catalyst.toml` in the old layout."""
    token = _ACCEPTED.set(True)
    try:
        yield
    finally:
        _ACCEPTED.reset(token)


def find(directory: Path) -> Path | None:
    """The project file in `directory`: `catalyst.toml`, else a legacy
    `<name>.catalyst`."""
    toml = directory / NAME
    if toml.is_file():
        return toml
    legacy = sorted(p for p in directory.glob(f"*{LEGACY_SUFFIX}") if p.is_file())
    return legacy[0] if legacy else None


def legacy_parts(project_root: Path, criterion: Path) -> list[str]:
    """What of a deployment is still a 0.x model (R3.4): a `<name>.catalyst`
    pointer instead of `catalyst.toml`, a criterion inside the project instead
    of catalyst's home. Empty for a current deployment."""
    parts = []
    found = find(project_root)
    if found is not None and found.suffix == LEGACY_SUFFIX:
        parts.append(f"the legacy pointer {found.name}")
    try:
        homed = criterion.resolve().is_relative_to(home().resolve())
    except OSError:
        homed = False
    if not homed:
        parts.append(f"a criterion outside catalyst's home ({LEGACY_DIRNAME} in the project, or a path)")
    return parts


def is_project(directory: Path) -> bool:
    return find(directory) is not None


def find_up(start: Path) -> Path | None:
    """The nearest directory at or above `start` holding a project file."""
    for d in (start, *start.parents):
        if is_project(d):
            return d
    return None


def _old(raw: dict[str, Any]) -> bool:
    """Whether a parsed `catalyst.toml` is in the old layout, whole or in part: a key that belongs in a section is at
    the top level, or there is no `[project]` and a key only older catalysts wrote names the project."""
    if any(key in raw and not isinstance(raw[key], dict) for key in SECTIONS):
        return True
    return not isinstance(raw.get(LAYOUT_SECTION), dict) and isinstance(raw.get("name"), str)


def _flat(raw: dict[str, Any]) -> dict[str, Any]:
    """A parsed `catalyst.toml` under its flat keys. What no key names stays where it was: a table under its own name,
    an unknown entry of a known section in a table of that section's name."""
    data = dict(raw)
    if isinstance(raw.get(LAYOUT_SECTION), dict):
        rest = {name: dict(table) for name, table in raw.items() if isinstance(table, dict)}
        for key, (section, name) in SECTIONS.items():
            if name in rest.get(section, {}):
                data[key] = rest[section].pop(name)
        for section in {section for section, _ in SECTIONS.values()} & rest.keys():
            if rest[section]:
                data[section] = rest[section]
            else:
                del data[section]
    if isinstance(data.get("embed_origins"), list):
        data["embed_origins"] = ", ".join(str(origin) for origin in data["embed_origins"])
    return data


def _in_sections(data: dict[str, Any]) -> dict[str, Any]:
    """`_flat`'s inverse: flat keys back in their sections, everything else as it was."""
    top = {k: v for k, v in data.items() if k not in SECTIONS and not isinstance(v, dict)}
    sections: dict[str, dict[str, Any]] = {}
    for key, (section, name) in SECTIONS.items():
        value = data.get(key)
        if value is None:
            continue
        if key == "embed_origins":
            value = [origin.strip() for origin in str(value).split(",") if origin.strip()]
        sections.setdefault(section, {})[name] = value
    for name, table in data.items():
        if isinstance(table, dict):
            sections[name] = {**sections.get(name, {}), **table}
    return {**top, **sections}


def tomllib_loads(text: str) -> dict[str, Any]:
    """`text` as TOML; `tomllib` is imported only here (see the module's docstring)."""
    import tomllib

    return tomllib.loads(text)


def _parse_toml(path: Path) -> dict[str, Any]:
    """`path` as TOML, as written."""
    return tomllib_loads(path.read_text(encoding="utf-8"))


def read(path: Path) -> dict[str, Any]:
    """The project file's fields, under their flat keys; {} when it cannot be parsed. `OldLayoutError` when it is in
    the old layout, outside `old_layout_accepted`."""
    try:
        if path.name == NAME:
            raw = _parse_toml(path)
            if _old(raw) and not _ACCEPTED.get():
                raise OldLayoutError(path)
            return _flat(raw)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        return {}
    return data if isinstance(data, dict) else {}


def read_dir(directory: Path) -> dict[str, Any]:
    path = find(directory)
    return read(path) if path else {}


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _toml_value(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (datetime.date, datetime.time)):  # a datetime is a date
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):  # a table inside an array
        return "{" + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()) + "}"
    text = json.dumps(str(value), ensure_ascii=False)  # a TOML basic string,
    return text.replace("\x7f", "\\u007f")  # where DEL is escaped too


def _toml_lines(table: dict[str, Any], path: tuple[str, ...] = ()) -> list[str]:
    """`table`'s lines: its values, then each table it holds under its own header."""
    lines = [
        f"{_toml_key(k)} = {_toml_value(v)}\n" for k, v in table.items() if v is not None and not isinstance(v, dict)
    ]
    for name, inner in table.items():
        if not isinstance(inner, dict):
            continue
        at = (*path, name)
        if not inner or any(not isinstance(v, dict) for v in inner.values()):
            lines.append(f"\n[{'.'.join(_toml_key(part) for part in at)}]\n")
        lines += _toml_lines(inner, at)
    return lines


def dumps_toml(data: dict[str, Any]) -> str:
    """`data` as TOML under the project file's header: its values, then its tables."""
    return "".join([HEADER, *_toml_lines(data)])


def dumps_sections(data: dict[str, Any]) -> str:
    """`data` (flat keys) as `catalyst.toml`'s text."""
    return dumps_toml(_in_sections(data))


def is_flat(path: Path) -> bool:
    """Whether `path` is a `catalyst.toml` in the old, flat layout; False when it cannot be parsed."""
    try:
        return path.name == NAME and _old(_parse_toml(path))
    except (OSError, ValueError, ImportError):
        return False


def section_problems(path: Path, shared: bool) -> list[str]:
    """Why the flat `catalyst.toml` at `path` is not converted to sections as it is: what it says twice and
    differently, or would read differently afterwards. Each is a person's to settle, never guessed (FR-000614).
    `shared`: whether the criterion has a git remote."""
    raw = _parse_toml(path)
    data = _flat(raw)
    url = str(data.get("catalyst_repo_url") or "")
    out = []
    if data.get("repoed") is True and not (url or data.get("share_url") or shared):
        out.append(
            "`repoed = true` says the criterion is shared, but there is no `catalyst_repo_url`, no `share_url` and no "
            "git remote: name where it is shared, or remove `repoed`"
        )
    for key, (section, name) in SECTIONS.items():
        table = raw.get(section)
        if key in raw and isinstance(table, dict) and name in table and _flat({key: raw[key]})[key] != data[key]:
            out.append(f"`{key}` at the top and `{name}` in [{section}] differ: keep the right one")
    named = str(data.get("catalyst_repo") or "")
    held = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git")
    if named and held and named.rstrip("/").split("/")[-1].removesuffix(".git") != held:
        out.append(f"`catalyst_repo` names {named}, but `catalyst_repo_url` is {url}: keep the right one")
    kept = {k: v for k, v in data.items() if k not in REMOVED_KEYS}
    if isinstance(kept.get("embed_origins"), str):  # an array in the sectioned layout: only the spacing may change
        kept["embed_origins"] = ", ".join(o.strip() for o in kept["embed_origins"].split(",") if o.strip())
    after = _flat(tomllib_loads(dumps_sections(kept)))
    changed = sorted(k for k in kept.keys() | after.keys() if kept.get(k) != after.get(k))
    if changed:
        out.append(f"{', '.join(f'`{k}`' for k in changed)} would read differently in sections: rename or remove it")
    return out


def comments(path: Path) -> int:
    """How many comment lines `path` holds besides catalyst's own header: writing the file drops them."""
    own = {HEADER.strip(), OLD_HEADER.strip()}
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return sum(line.startswith("#") and line not in own for line in lines)


def write(path: Path, data: dict[str, Any]) -> None:
    """Write `data` (flat keys, as `read` returns them) in the file's own format: sections for `catalyst.toml`, JSON
    for a legacy pointer. `REMOVED_KEYS` are dropped; everything else in `data`, known or not, is kept."""
    data = {k: v for k, v in data.items() if k not in REMOVED_KEYS}
    if path.name != NAME:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return
    path.write_text(dumps_sections(data), encoding="utf-8")


# --- where the criterion is ------------------------------------------------
LEGACY_DIRNAME = ".criterion"


def home() -> Path:
    """catalyst's own space: `$CATALYST_HOME`, else `$HOME/.catalyst`."""
    import os

    override = os.environ.get("CATALYST_HOME")
    return Path(override).expanduser() if override else Path.home() / ".catalyst"


def project_name(data: dict[str, Any]) -> str | None:
    name = data.get("project_name") or data.get("name")
    return str(name) if name else None


def home_criterion(name: str) -> Path:
    return home() / "projects" / name / "criterion"


def user_agent_file(name: str) -> Path:
    """This user's agent for a project (`catalyst open --agent`): kept in
    catalyst's home, never in the tracked project file, so teammates using
    different agents never rewrite each other's catalyst.toml."""
    return home() / "projects" / name / "agent"


def agent_of(data: dict[str, Any]) -> str:
    """The agent catalyst dispatches to for this user: their own choice
    (`catalyst open --agent`), else the project file's `agent`, else
    claude-code."""
    name = project_name(data)
    if name:
        try:
            chosen = user_agent_file(name).read_text(encoding="utf-8").strip()
        except OSError:
            chosen = ""
        if chosen:
            return chosen
    agent = str(data.get("agent") or "")
    return agent if agent and agent != "unknown" else "claude-code"


def workspace_criterion(name: str) -> Path:
    """A VS Code workspace's meta criterion (ADR-010, roadmap R3.1b)."""
    return home() / "workspaces" / name / "criterion"


def workspace_of(data: dict[str, Any]) -> str | None:
    name = data.get("workspace")
    return str(name) if name else None


def is_workspace_criterion(root: Path) -> bool:
    """`root` is a workspace's meta criterion, `$CATALYST_HOME/workspaces/<name>/criterion`
    (R3.1b): it holds what the members share — rules, domains, IAM, a journal — and no
    deployment's entity definitions or workflows (BUG-000092)."""
    resolved = Path(root).resolve()
    return resolved.name == "criterion" and resolved.parent.parent == (home() / "workspaces").resolve()


WORKSPACE_RECORD = "workspace.json"
"""A member criterion's record of its workspace (BUG-000087): name, shared
URL and branch, rule prefixes and domain codes. It lets a bare checkout of
the criterion, in CI, find and fetch the workspace it inherits from."""

_WORKSPACE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


def workspace_record(criterion: Path) -> dict[str, Any] | None:
    """The workspace record a criterion holds, or None when it holds none or
    an unusable one. The name becomes a folder under catalyst's home, so it
    is a plain name: no separator, no leading dot or dash."""
    try:
        data = json.loads((criterion / WORKSPACE_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not _WORKSPACE_NAME.match(str(data.get("name") or "")):
        return None
    return data


def resolve(project_root: Path) -> Path | None:
    """The criterion of the project at `project_root`: its home store
    (`$CATALYST_HOME/projects/<name>/criterion`) when it exists; else, for a
    legacy deployment, `<project>/.criterion` (symlink, directory or
    submodule) or a pre-0.37.0 pointer's "agent-source"."""
    data = read_dir(project_root)
    name = project_name(data)
    if name:
        candidate = home_criterion(name)
        if candidate.is_dir():
            return candidate
    legacy = project_root / LEGACY_DIRNAME
    if legacy.is_dir():
        return legacy
    source = data.get("agent-source")
    if source:
        candidate = Path(str(source)).expanduser()
        if candidate.is_dir():
            return candidate
    return None
