"""Guides: how to write one kind of file, shipped by a module (fw-STRUCTURE-000039).

A module declares each guide in its `module.yaml` under `guides:` — a
`version`, the `applies_to` globs of the files it governs, and optionally the
module's `command` that writes one — and ships every version as a template,
`guides/<name>/TEMPLATE-GUIDE-<NAME>-v<N>.md`, never edited once released.

Catalyst renders the declared version into the criterion's `guides/<name>.md`
when it is missing (`init`, `module install`, `sync apply`), filling the
placeholders from the deployment, and never overwrites it after that: only
`catalyst guide migrate` moves a deployed guide to another version (L6).
`catalyst guide for <path>` serves the guides whose globs match the path and
nothing for any other file. The kernel knows no particular guide (L9), and
nothing of a guide is written into the project (L5).
"""

from __future__ import annotations

import re
from pathlib import Path

#: The placeholders a template may use; any other `{{name}}` is refused.
PLACEHOLDERS = ("agent", "project", "guide", "version")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
#: The first line of a rendered guide: its module, name and template version.
MARKER_RE = re.compile(r"^<!-- catalyst guide (?P<name>\S+) v(?P<version>\d+) from (?P<module>\S+);")
#: How `{{agent}}` names each agent catalyst wires (`catalyst agent install`).
AGENT_NAMES = {
    "claude-code": "Claude Code",
    "copilot": "GitHub Copilot",
    "vscode": "VS Code's agent",
    "cursor": "Cursor",
    "codex": "Codex",
    "gemini": "Gemini CLI",
}
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")


class GuideError(Exception):
    """A guide that cannot be found, rendered or moved."""


# --- templates ------------------------------------------------------------------
def template_path(module_dir: Path, name: str, version: int) -> Path:
    """Where the module at `module_dir` keeps version `version` of guide `name`."""
    return module_dir / "guides" / name / f"TEMPLATE-GUIDE-{name.upper()}-v{version}.md"


def versions(module_dir: Path, name: str) -> dict[int, Path]:
    """Every template version of guide `name` the module at `module_dir` ships."""
    folder = module_dir / "guides" / name
    found: dict[int, Path] = {}
    for p in folder.glob(f"TEMPLATE-GUIDE-{name.upper()}-v*.md") if folder.is_dir() else []:
        if m := re.search(r"-v(\d+)\.md$", p.name):
            found[int(m.group(1))] = p
    return found


def problems(manifest, module_dir: Path) -> list[str]:
    """What is wrong with the guides the module at `module_dir` declares
    (empty: nothing): a bad name or version, no globs, a missing template, or
    a placeholder catalyst cannot fill, in any version it ships."""
    found: list[str] = []
    for name, guide in sorted(getattr(manifest, "guides", {}).items()):
        if not NAME_RE.match(name):
            found.append(f"guide `{name}`: a name is lower-case letters, digits and '-'")
            continue
        if guide.version < 1:
            found.append(f"guide `{name}`: `version` must be a whole number from 1")
        if not [g for g in guide.applies_to if g.strip()]:
            found.append(f"guide `{name}`: `applies_to` names no file glob")
        shipped = versions(module_dir, name)
        if guide.version >= 1 and guide.version not in shipped:
            found.append(f"guide `{name}`: no template {template_path(module_dir, name, guide.version).name}")
        for v, path in sorted(shipped.items()):
            unknown = sorted(set(PLACEHOLDER_RE.findall(path.read_text(encoding="utf-8"))) - set(PLACEHOLDERS))
            if unknown:
                found.append(
                    f"guide `{name}` v{v}: unknown placeholder(s) "
                    + ", ".join("{{" + u + "}}" for u in unknown)
                    + f" (known: {', '.join('{{' + p + '}}' for p in PLACEHOLDERS)})"
                )
    return found


def values(pointer: dict) -> dict[str, str]:
    """The placeholder values a deployment's project file gives."""
    agent = str(pointer.get("agent") or "")
    return {
        "agent": AGENT_NAMES.get(agent, "the agent"),
        "project": str(pointer.get("project_name") or "this project"),
    }


def render(template: str, module_id: str, name: str, version: int, given: dict[str, str]) -> str:
    """The guide `template` with its placeholders filled, under a marker
    line naming its guide, version and module."""
    filled = {**given, "guide": name, "version": str(version)}

    def one(m: re.Match) -> str:
        key = m.group(1)
        if key not in filled:
            raise GuideError(f"guide `{name}` v{version}: unknown placeholder {{{{{key}}}}}")
        return filled[key]

    marker = (
        f"<!-- catalyst guide {name} v{version} from {module_id}; rendered from its template and frozen: "
        f"`catalyst guide migrate {name} <version>` moves it, never an edit (L6) -->\n\n"
    )
    return marker + PLACEHOLDER_RE.sub(one, template)


def deployed_version(path: Path) -> int | None:
    """The template version a rendered guide was made from (None: not a guide)."""
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as fh:
        m = MARKER_RE.match(fh.readline())
    return int(m.group("version")) if m else None


def deploy_missing(root: Path, manifest, module_dir: Path, pointer: dict, only: str | None = None) -> list[Path]:
    """Render each guide the module declares (or only the guide `only`) into
    `root/guides/<name>.md` when it is missing; an existing one is never
    touched. The files written."""
    written: list[Path] = []
    for name, guide in sorted(getattr(manifest, "guides", {}).items()):
        if only is not None and name != only:
            continue
        target = root / "guides" / f"{name}.md"
        source = template_path(module_dir, name, guide.version)
        if target.exists() or not source.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            render(source.read_text(encoding="utf-8"), manifest.id, name, guide.version, values(pointer)),
            encoding="utf-8",
        )
        written.append(target)
    return written


# --- matching -------------------------------------------------------------------
def glob_regex(pattern: str) -> re.Pattern:
    """A compiled `applies_to` glob: `**/` is any number of directories
    (none included), `**` anything, `*` and `?` stay inside one path segment.
    A glob without a `/` matches a file of that name in any directory."""
    pattern = pattern.strip().lstrip("/")
    if "/" not in pattern:
        pattern = "**/" + pattern
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(globs: list[str], rel: str) -> bool:
    """Whether the project-relative POSIX path `rel` matches one of `globs`."""
    return any(glob_regex(g).match(rel) for g in globs if g.strip())


def project_relative(dep, path: str, cwd: Path | None = None) -> str:
    """`path` relative to the project's root, as POSIX: a relative path is
    taken from `cwd` (default: the current directory); a path outside the
    project is kept as given."""
    p = Path(path)
    absolute = p if p.is_absolute() else (cwd or Path.cwd()) / p
    try:
        return absolute.resolve().relative_to(Path(dep.project_root).resolve()).as_posix()
    except ValueError:
        return p.as_posix().lstrip("./") if not p.is_absolute() else p.as_posix()


# --- the deployment's guides ----------------------------------------------------
def entries(dep) -> list[dict]:
    """Every guide the installed modules declare: name, module, the version
    deployed (None: not rendered yet) and the module's declared one, the
    latest it ships, its globs, command and the deployed file."""
    out = []
    for manifest, module_dir in zip(dep.installed(), dep.module_dirs(), strict=True):
        for name, guide in sorted(manifest.guides.items()):
            target = dep.root / "guides" / f"{name}.md"
            shipped = versions(module_dir, name)
            out.append(
                {
                    "name": name,
                    "module": manifest.id,
                    "deployed": deployed_version(target),
                    "declared": guide.version,
                    "latest": max(shipped) if shipped else None,
                    "applies_to": list(guide.applies_to),
                    "command": guide.command,
                    "path": f"guides/{name}.md",
                }
            )
    return out


def find(dep, name: str) -> dict:
    """The entry of guide `name`, or a GuideError naming the known ones."""
    known = entries(dep)
    for e in known:
        if e["name"] == name:
            return e
    names = ", ".join(e["name"] for e in known) or "none"
    raise GuideError(f"no guide `{name}` in this deployment (guides: {names})")


def text(dep, name: str) -> str:
    """The deployed guide `name`, as rendered."""
    entry = find(dep, name)
    target = dep.root / entry["path"]
    if not target.is_file():
        raise GuideError(f"guide `{name}` is not rendered yet: `catalyst sync apply` renders it")
    return target.read_text(encoding="utf-8")


def for_path(dep, path: str, cwd: Path | None = None) -> tuple[str, list[dict]]:
    """The project-relative form of `path` and the deployed guides whose
    globs match it, each with its rendered text; none for any other file."""
    rel = project_relative(dep, path, cwd)
    found = []
    for e in entries(dep):
        target = dep.root / e["path"]
        if target.is_file() and matches(e["applies_to"], rel):
            found.append({**e, "text": target.read_text(encoding="utf-8")})
    return rel, found


def migrate(dep, name: str, version: int, signer: dict, intent: list[str]) -> tuple[int | None, int]:
    """Re-render `guides/<name>.md` from that exact template version of its
    module, journaled; refuses a version the module does not ship and the
    version already deployed. (from, to)."""
    from catalyst.admin import _journal

    entry = find(dep, name)
    module_dir = dep.root / "modules" / entry["module"]
    shipped = versions(module_dir, name)
    if version not in shipped:
        have = ", ".join(f"v{v}" for v in sorted(shipped)) or "none"
        raise GuideError(f"guide `{name}` has no v{version} in the module {entry['module']} (it ships {have})")
    target = dep.root / entry["path"]
    old = entry["deployed"]
    if old == version:
        raise GuideError(f"{entry['path']} is already v{version}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        render(shipped[version].read_text(encoding="utf-8"), entry["module"], name, version, values(dep.pointer)),
        encoding="utf-8",
    )
    _journal(
        dep,
        "catalyst guide migrate",
        "update",
        f"guide {name} v{old or 0} -> v{version}",
        intent or [f"Move the {name} guide to v{version}"],
        [target],
        signer,
    )
    return old, version


def brief(dep) -> str:
    """What a session is told about the deployment's guides: for each, the
    files it governs and the command that serves it ("" when there are none).
    The globs are named so an agent asks only before writing such a file,
    never before code."""
    rows = [e for e in entries(dep) if e["deployed"]]
    if not rows:
        return ""
    lines = [
        "Guides (fw-STRUCTURE-000039): before you write or edit a file one of these globs matches, run "
        "`catalyst guide for <path>` and follow what it prints while you write it; no other file has a guide."
    ]
    for e in rows:
        command = f"; `{e['command']}` writes one" if e["command"] else ""
        lines.append(f"- `{e['name']}` (v{e['deployed']}): " + ", ".join(f"`{g}`" for g in e["applies_to"]) + command)
    return "\n".join(lines)
