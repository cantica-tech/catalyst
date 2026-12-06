"""The machine's profile: `$CATALYST_HOME/profile.toml`, the defaults `catalyst init` reads (design 34 §3).

It holds machine settings, never a project's: today the repository provider `catalyst setup` asked for (design 35
§3, REQ-000125 Requirement 3), as the default each `init` proposes and the project then records in its own
`catalyst.toml`. A provider's token is never written here: it stays in the provider's own CLI or the OS keychain.

Keys (flat, as the project file):

- `repository`: `hosted` (the provider is read from each remote's URL), `local` (the Forgejo `catalyst setup`
  started on this machine) or `git` (plain git: a bare repository on disk or over SSH).
- `provider_api`: with `local`, the local server's REST root.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

NAME = "profile.toml"
#: What `catalyst setup` offers, in its order (design 35 §3).
REPOSITORIES = ("hosted", "local", "git")
HEADER = "# catalyst's machine profile: the defaults `catalyst init` proposes (`catalyst setup` writes it).\n"


class ProfileError(Exception):
    """The profile cannot be read, or holds a value catalyst does not know."""


def path() -> Path:
    """`$CATALYST_HOME/profile.toml`."""
    import project_file

    return project_file.home() / NAME


def read(at: Path | None = None) -> dict[str, Any]:
    """The profile's keys, {} when there is none. A file that is not TOML, or names an unknown repository, is
    refused: a default `init` would propose must never be guessed."""
    import tomllib

    file = at or path()
    if not file.is_file():
        return {}
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProfileError(f"{file}: {exc}") from exc
    repo = data.get("repository")
    if repo is not None and repo not in REPOSITORIES:
        raise ProfileError(f"{file}: repository {repo!r} is not one of {', '.join(REPOSITORIES)}")
    return data


def write(data: dict[str, Any], at: Path | None = None) -> Path:
    """Write the profile's keys (flat `key = value` lines), creating catalyst's home if needed."""
    import project_file

    file = at or path()
    file.parent.mkdir(parents=True, exist_ok=True)
    text = project_file.dumps_toml(data).replace(project_file.HEADER, HEADER, 1)
    file.write_text(text, encoding="utf-8")
    return file


def provider_for(data: dict[str, Any]) -> tuple[str | None, str | None]:
    """(provider kind, REST root) a profile's `repository` gives a new project: `local` is the Forgejo at
    `provider_api`, `git` plain git; `hosted` (or no profile) leaves the kind to the remote's URL (None)."""
    repo = data.get("repository")
    if repo == "local":
        return "forgejo", str(data.get("provider_api") or "") or None
    if repo == "git":
        return "git", None
    return None, None
