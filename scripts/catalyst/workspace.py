"""VS Code workspace criterion (roadmap R3.1b, ADR-010).

A workspace is a `<name>.code-workspace` file; its members are its folders
holding a `catalyst.toml`. Its meta criterion,
`$CATALYST_HOME/workspaces/<name>/criterion`, holds what the members share —
rules and domains, users and roles — with its own journal and no process
module. Each member's `catalyst.toml` names it (`workspace = "<name>"`), and
loading a member also loads the workspace's rules, domains and users,
read-only (`corpus._inherit_workspace`).
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess
from pathlib import Path

import project_file
from catalyst import journal, proc
from catalyst.deployment import DeploymentNotFound, load, load_working_copy
from catalyst.ids import generate_userid


class WorkspaceError(Exception):
    pass


def _git(root: Path, *args: str) -> None:
    """git in the workspace criterion; a failure raises, as a step of
    creating it must not be skipped."""
    res = proc.git(root, *args)
    if res.returncode != 0:
        raise subprocess.CalledProcessError(res.returncode, ["git", *args], res.stdout, res.stderr)


def _strip_jsonc(text: str) -> str:
    """VS Code's workspace files are JSON with comments and trailing commas."""
    out, i, in_str = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\":
                out.append(text[i + 1 : i + 2])
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif text.startswith("//", i):
            i = text.find("\n", i)
            i = len(text) if i == -1 else i
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end == -1 else end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def read(workspace_file: Path) -> tuple[str, list[Path]]:
    """The workspace's name (the file's stem) and its folders, absolute."""
    if not workspace_file.name.endswith(".code-workspace"):
        raise WorkspaceError(f"{workspace_file} is not a .code-workspace file")
    try:
        data = json.loads(_strip_jsonc(workspace_file.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise WorkspaceError(f"cannot read {workspace_file}: {exc}") from exc
    name = workspace_file.name[: -len(".code-workspace")]
    base = workspace_file.resolve().parent
    folders = []
    for entry in data.get("folders", []) if isinstance(data, dict) else []:
        path = entry.get("path") if isinstance(entry, dict) else None
        if path:
            folders.append((base / path).resolve() if not Path(path).is_absolute() else Path(path))
    return name, folders


def members(workspace_file: Path) -> list[Path]:
    """The workspace's folders that are catalyst projects (`catalyst.toml`)."""
    return [f for f in read(workspace_file)[1] if (f / project_file.NAME).is_file()]


def _kernel_version(kernel: Path) -> str:
    """The version of the kernel the workspace is made with, as `init` reads
    it — a kernel release's manifest, or catalyst's checkout — else the
    running catalyst's release (never 0.0.0, BUG-000094)."""
    from catalyst import __version__

    if (kernel / "manifest.json").is_file():
        return str(json.loads((kernel / "manifest.json").read_text(encoding="utf-8"))["version"])
    if (kernel.parent.parent / "version.txt").is_file():
        return (kernel.parent.parent / "version.txt").read_text(encoding="utf-8").strip()
    return __version__.split("+", 1)[0]


def _skeleton(root: Path, kernel: Path, identity: dict, first: dict) -> list[Path]:
    """A kernel-only criterion: rules and domains, the pointer to catalyst-users, its first signer, the display
    templates, journal (design 29)."""
    written = []

    def write(rel: str, text: str) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)

    write("rules/rules.md", "# Rules index\n\nRules every member of this workspace shares.\n")
    write("rules/domains/domains.md", "# Domains index\n\n| Code | Document | Defined |\n|---|---|---|\n")
    # the rule and domain templates a workspace's rules are written with, catalogued (INV-8, INV-20; BUG-000092)
    from catalyst.compose import strip_notice

    stamp = datetime.date.today().isoformat()
    for rel, kind, source in (("rules", "RULE", "rule.template.md"), ("rules/domains", "DOMAIN", "domain.template.md")):
        src = kernel / "templates" / source
        if not src.is_file():
            continue
        lower = kind.lower()
        write(
            f"{rel}/templates/TEMPLATE-{kind}-v1.md",
            strip_notice(src.read_text(encoding="utf-8")).replace("{{RULES_DIR}}", "rules"),
        )
        write(
            f"{rel}/templates/templates-{lower}.md",
            f"# `{kind}` templates — catalog\n\n| Version | File | Timestamp | Notes |\n|---|---|---|---|\n"
            f"| v1 | `TEMPLATE-{kind}-v1.md` | {stamp} | Initial version. |\n",
        )
        write(
            f"{rel}/templates/README.md",
            f"# `{kind}` templates\n\nVersioned templates for this folder's entities, catalogued in "
            f"`templates-{lower}.md` (INV-20). A new version is a new file and a new catalog row.\n",
        )
    write("IAM/identity.json", json.dumps(identity, indent=2) + "\n")
    write("IAM/signers.jsonl", json.dumps(first, ensure_ascii=False) + "\n")
    for kind in ("users", "roles", "groups"):
        template = kernel / "templates" / f"{kind}.template.json"
        text = template.read_text(encoding="utf-8") if template.is_file() else json.dumps({kind: []}) + "\n"
        write(f"IAM/{kind}/templates/TEMPLATE-{kind.upper()}-v1.json", text)
    write("version.txt", _kernel_version(kernel) + "\n")
    write(
        "README.md",
        "# Workspace criterion\n\nShared by the workspace's member projects (their "
        "`catalyst.toml` names it): rules and domains, and the pointer to catalyst-users their people sign through. "
        "Read-only from a member.\n",
    )
    write(".gitignore", "/.venv\n")
    return written


def init(
    workspace_file: Path,
    kernel: Path,
    user_name: str,
    git_username: str | None = None,
    identity: dict | None = None,
) -> tuple[Path, list[str]]:
    name, _ = read(workspace_file)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise WorkspaceError(f"workspace name '{name}' must be letters, digits, '.', '_' or '-'")
    root = project_file.workspace_criterion(name)
    if root.exists() and any(root.iterdir()):
        raise WorkspaceError(f"a workspace criterion named '{name}' already exists ({root})")
    projects = members(workspace_file)
    from catalyst import provider
    from catalyst.init import InitError, InitRequest, static_identity

    try:
        doc = identity or static_identity(InitRequest(Path(), name, None, user_name, kernel, git_username=git_username))
        who = provider.verify(doc, git_username or user_name)
    except (InitError, provider.ProviderError) as exc:
        raise WorkspaceError(str(exc)) from None
    root.mkdir(parents=True, exist_ok=True)
    first = {
        "userid": generate_userid(set()),
        "iss": who.issuer,
        "sub": who.subject,
        "username": who.username,
        "name": who.name,
        "first_signed": datetime.date.today().isoformat(),
    }
    written = _skeleton(root, kernel, doc, first)
    _git(root, "init", "-q")
    steps = [f"created the workspace criterion {root}"]
    for project in projects:
        toml = project / project_file.NAME
        data = project_file.read(toml)
        if project_file.workspace_of(data) not in (None, name):
            steps.append(f"left {project.name}: it belongs to workspace '{data['workspace']}'")
            continue
        data["workspace"] = name
        data["updated"] = datetime.date.today().isoformat()
        project_file.write(toml, data)
        steps.append(f"{project.name}: catalyst.toml names workspace '{name}' (not committed)")
        # the member's own journal records its catalyst.toml, or its check fails on it (BUG-000066)
        try:
            journal.append(
                load(project),
                journal.AppendRequest(
                    command="catalyst workspace init",
                    action="update",
                    artifact=f"workspace {name}",
                    targets=[],
                    intent=[f"Join the workspace {name}: the member reads the rules its members share."],
                    files=[str(toml)],
                    actor=who.username,
                    allow_unchanged=True,
                    tier="chore",
                ),
            )
        except (DeploymentNotFound, journal.JournalError) as exc:
            steps.append(
                f"{project.name}: catalyst.toml not journaled ({exc}): from {project}, `catalyst journal append "
                f"--command 'catalyst workspace init' --action update --file catalyst.toml --tier chore`"
            )
    dep = load_working_copy(root)
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst workspace init",
            action="create",
            artifact=f"workspace {name}",
            targets=[],
            intent=[
                f"Create the meta criterion of the VS Code workspace {workspace_file.name}: the rules, domains, "
                f"pointer to catalyst-users its {len(projects)} member project(s) share."
            ],
            files=[str(p) for p in written],
            actor=who.username,
            allow_unchanged=True,
            tier="chore",
        ),
    )
    _git(root, "add", "-A")
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            f"user.name={user_name}",
            "-c",
            f"user.email={(git_username or 'catalyst')}@catalyst.invalid",
            "commit",
            "-q",
            "-m",
            f"catalyst workspace init: {name}",
        ],
        check=True,
        capture_output=True,
    )
    return root, steps


def status(workspace_file: Path) -> dict:
    name, folders = read(workspace_file)
    root = project_file.workspace_criterion(name)
    rows = []
    for folder in folders:
        data = project_file.read_dir(folder)
        rows.append(
            {
                "folder": str(folder),
                "project": project_file.project_name(data),
                "member": project_file.workspace_of(data) == name,
            }
        )
    return {"workspace": name, "criterion": str(root) if root.is_dir() else None, "folders": rows}


# --- the kernel version a workspace criterion records (BUG-000096) ----------


def installed_release() -> str:
    """The release of the catalyst running: the one that checks a workspace
    criterion, which vendors no CLI (BUG-000094)."""
    from catalyst import __version__

    return __version__.split("+", 1)[0]


def lag(root: Path) -> tuple[str, str] | None:
    """`(recorded, installed)` when the workspace criterion at `root` records
    a kernel older than the installed catalyst's release; None when it is
    current or ahead, or its `version.txt` is unreadable (the structure
    check's to report)."""
    from catalyst.versions import VersionError, parse

    installed = installed_release()
    try:
        recorded = (root / "version.txt").read_text(encoding="utf-8").strip()
        behind = parse(recorded) < parse(installed)
    except (OSError, VersionError):
        return None
    return (recorded, installed) if behind else None


def upgrade(workspace_file: Path, as_user: str | None) -> tuple[str, str]:
    """Bring the workspace criterion's `version.txt` to the installed
    catalyst's release, journaled and signed by the verified identity
    (fw-IDENTITY-000002); not committed — `criterion push` publishes it.
    `catalyst sync` refuses a workspace criterion (BUG-000094), so this is
    the file's only writer after `init` (BUG-000096). Returns `(from, to)`;
    equal when it was current already, and then nothing is written. A
    criterion recording a newer kernel than this catalyst is refused: it is
    catalyst that is behind, not the criterion."""
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer
    from catalyst.versions import VersionError, parse

    name, _ = read(workspace_file)
    root = project_file.workspace_criterion(name)
    if not (root / "version.txt").is_file():
        raise WorkspaceError(f"no workspace criterion '{name}' on this machine ({root}): catalyst workspace init")
    recorded = (root / "version.txt").read_text(encoding="utf-8").strip()
    target = installed_release()
    if recorded == target:
        return recorded, target
    try:
        ahead = parse(recorded) > parse(target)
    except VersionError:
        ahead = False  # an unreadable version is replaced
    if ahead:
        raise WorkspaceError(
            f"the workspace criterion '{name}' records kernel {recorded}, newer than this catalyst ({target}): "
            "upgrade catalyst (catalyst runtime install), not the criterion"
        )
    dep = load_working_copy(root)
    signer = resolve_signer(dep, load_corpus(dep), as_user, "sync-framework")
    (root / "version.txt").write_text(target + "\n", encoding="utf-8")
    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst workspace upgrade",
            action="update",
            artifact=f"workspace {name}",
            targets=[],
            intent=[
                f"Record kernel {target}, the installed catalyst's release that checks the workspace criterion, "
                f"in place of {recorded or 'nothing'} (BUG-000096)."
            ],
            files=[str(root / "version.txt")],
            actor=str(signer.get("git_username") or signer.get("name")),
            tier="chore",
        ),
    )
    return recorded, target


# --- a member's record of its workspace, and CI fetching it (BUG-000087) ----

TOKEN_ENV = "CATALYST_WORKSPACE_TOKEN"  # noqa: S105 — the variable's name, not a token
_SCP_URL = re.compile(r"^[A-Za-z0-9._-]+@([A-Za-z0-9.-]+):(.+)$")
_SSH_URL = re.compile(r"^ssh://[A-Za-z0-9._-]+@([A-Za-z0-9.-]+)(?::\d+)?/(.+)$")


def record_for(dep) -> dict | None:
    """What a member criterion records of its workspace: the name its
    catalyst.toml gives, the workspace criterion's shared URL and branch,
    and the rule prefixes and domain codes it defines (what a bare checkout
    reports unverified when it cannot fetch them). None when the deployment
    is no member, or its workspace criterion is not shared yet."""
    from catalyst.corpus import _domains, _rules

    name = project_file.workspace_of(dep.pointer or {})
    root = project_file.workspace_criterion(name) if name else None
    if root is None or not root.is_dir() or root == dep.root:
        return None
    url = proc.git(root, "remote", "get-url", "origin").stdout.strip()
    if not url:
        return None
    branch = proc.git(root, "symbolic-ref", "--short", "HEAD").stdout.strip() or None
    return {
        "name": name,
        "url": url,
        "branch": branch,
        "rule_prefixes": sorted({rid.split("-", 1)[0] for rid in _rules(root)[0]}),
        "domains": sorted(_domains(root)),
    }


def write_record(dep) -> bool:
    """Write or refresh the member's workspace record; True if it changed.
    A record already there stays when the workspace criterion is not on this
    machine: only a machine that can read it rewrites it."""
    new = record_for(dep)
    if new is None:
        return False
    target = dep.root / project_file.WORKSPACE_RECORD
    text = json.dumps(new, indent=2) + "\n"
    if target.is_file() and target.read_text(encoding="utf-8") == text:
        return False
    target.write_text(text, encoding="utf-8")
    return True


def https_url(url: str) -> str | None:
    """The HTTPS form of a repository URL (`git@host:path`,
    `ssh://git@host/path`, or already `https://`), or None."""
    if url.startswith("https://"):
        return url
    m = _SCP_URL.match(url) or _SSH_URL.match(url)
    return f"https://{m.group(1)}/{m.group(2).lstrip('/')}" if m else None


def fetch(criterion: Path, token: str | None = None) -> tuple[bool, str]:
    """Clone the workspace criterion that `criterion`'s record names into
    `$CATALYST_HOME/workspaces/<name>/criterion`, so that `check` there
    inherits its rules. (fetched, what happened). Not fetching is never an
    error: `check` then reports the workspace's references unverified.

    The record is read from `criterion` — in CI the base branch's checkout,
    never the change under review, so a pull request cannot send the token
    elsewhere. The token goes to github.com only, in an HTTP header passed
    through git's environment: never in a command line, a URL or .git/config."""
    import base64
    import os

    from catalyst.criterion import CriterionError, check_branch, check_url

    record = project_file.workspace_record(criterion)
    if record is None:
        return False, "no workspace record: this criterion inherits from no workspace"
    name = record["name"]
    dest = project_file.workspace_criterion(name)
    if dest.is_dir():
        return True, f"workspace {name}: its criterion is already at {dest}"
    try:
        url = check_url(https_url(str(record.get("url") or "")))
        branch = check_branch(record["branch"]) if record.get("branch") else None
    except CriterionError as exc:
        return False, f"workspace {name}: not fetched ({exc}); its references are reported unverified"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token and url.startswith("https://github.com/"):
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
            GIT_CONFIG_VALUE_0=f"Authorization: basic {basic}",
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        ["git", "clone", "--quiet", "--depth", "1", *(["--branch", branch] if branch else []), "--", url, str(dest)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if res.returncode != 0:
        why = "no read token (" + TOKEN_ENV + ")" if not token else (res.stderr.strip().splitlines() or ["?"])[-1]
        return False, f"workspace {name}: not fetched from {url}: {why}; its references are reported unverified"
    return True, f"workspace {name}: fetched {url} into {dest}"
