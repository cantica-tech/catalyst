"""Every catalyst command logged, in a log of its own for each part of catalyst (fw-STRUCTURE-000040, REQ-000140,
REQ-000141).

Each run of the `catalyst` command line, successful or not, appends one JSON object on one line to
`$CATALYST_HOME/projects/<part>/logs/commands.log`: when it started, how long it took, by which account, from which
directory, its arguments with every secret's value masked, its exit code and, when it failed, the error.

The part is the one that ran the command, learned from the caller, never from a list of modules (L9):
`catalyst-core` by default; the name a client of the command line gives in `CATALYST_LOG_PART` (`catalyst-ui`, a
service); `catalyst task` hands `catalyst-<module>` to the task it runs, so a module's work logs to that module.

A log is rotated by time or size, as `$CATALYST_HOME/settings.toml`'s `[rotation.logs]` says (`settings`): when a new
period has started since its first line, or it has reached `max_mib`, it is zipped to `commands-<first start>.log.zip`
beside it and a new log begins; only the newest `keep` archives are kept. Writing the log never fails a command: any
error doing so is swallowed. The logs are the machine's, in catalyst's home, never in a criterion or a project.

A part's logs written by catalyst 0.136.x sit in `$CATALYST_HOME/logs/<part>/`: the part's next run moves them to its new
folder (`adopt_legacy`), never overwriting an archive already there, appending a legacy `commands.log` to the new one
when both exist, and removes the old folder once it is empty.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ENV = "CATALYST_LOG_PART"
"""The environment variable a caller sets to name the part of catalyst it is (`catalyst-ui`, `ui`)."""

DEFAULT_PART = "catalyst-core"
"""The kernel's part: a run whose caller names none."""

FILENAME = "commands.log"
"""Each part's log file, inside `$CATALYST_HOME/projects/<part>/logs/`."""

ARCHIVE_GLOB = "commands-*.log.zip"
"""A part's rotated, zipped logs, beside its `commands.log`; their names sort oldest first."""

MASK = "***"
"""What a secret's value is written as."""

_PART_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_SECRET_WORDS = ("password", "passwd", "token", "secret", "api-key", "apikey", "credential")


def part_name(value: str | None) -> str | None:
    """`value` as a part: lower-case letters, digits and dashes, prefixed `catalyst-` when it is not; None otherwise."""
    if not value:
        return None
    value = value.strip()
    if not _PART_NAME.match(value):
        return None
    return value if value.startswith("catalyst-") else f"catalyst-{value}"


def current_part(environ: dict[str, str] | None = None) -> str:
    """The part this run logs to: the one `CATALYST_LOG_PART` names, else `catalyst-core`."""
    env = os.environ if environ is None else environ
    return part_name(env.get(ENV)) or DEFAULT_PART


def log_dir(part: str) -> Path:
    """`$CATALYST_HOME/projects/<part>/logs`: the folder of one part's log and its zipped archives."""
    import project_file

    return project_file.home() / "projects" / part / "logs"


def log_path(part: str) -> Path:
    """One part's log: `$CATALYST_HOME/projects/<part>/logs/commands.log`."""
    return log_dir(part) / FILENAME


def legacy_dir(part: str) -> Path:
    """Where catalyst 0.136.x kept a part's logs: `$CATALYST_HOME/logs/<part>`."""
    import project_file

    return project_file.home() / "logs" / part


def adopt_legacy(part: str) -> list[Path]:
    """Move `part`'s logs from its legacy folder into `log_dir(part)` and return the files moved or appended to.

    An archive whose name is already taken in the new folder stays where it is, so none is overwritten. A legacy
    `commands.log` beside a new one, written by a catalyst 0.136.x still running on the machine, is appended to the new
    log as one block, each line still carrying its `started` (BUG-000086). The legacy folder, then
    `$CATALYST_HOME/logs`, is removed once empty. Raises on an error the caller swallows.
    """
    old = legacy_dir(part)
    if not old.is_dir():
        return []
    new = log_dir(part)
    new.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for item in sorted(old.iterdir()):
        target = new / item.name
        if item.name == FILENAME and target.exists():
            if _append_legacy_log(item, target):
                moved.append(target)
            continue
        if target.exists():
            continue
        item.replace(target)
        moved.append(target)
    for folder in (old, old.parent):
        with contextlib.suppress(OSError):  # not empty, or removed by another run meanwhile
            folder.rmdir()
    return moved


def _append_legacy_log(legacy: Path, log: Path) -> bool:
    """Append `legacy`'s lines to `log` and remove it; False when another run claimed it first.

    The legacy log is claimed by an atomic rename, as rotation does, so of two runs adopting it at once only one
    appends its lines; the new log is only ever appended to, never rewritten, so no line written meanwhile is lost.
    """
    claimed = legacy.with_name(f"{legacy.name}.adopting.{os.getpid()}")
    try:
        legacy.replace(claimed)
    except FileNotFoundError:
        return False
    text = claimed.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        text += "\n"
    if text:
        with log.open("a", encoding="utf-8") as fh:
            fh.write(text)
    claimed.unlink()
    return True


def _is_secret(option: str) -> bool:
    """Whether a `--option`'s name says its value is a secret (`--password`, `--client-secret`, `--token`)."""
    name = option.lstrip("-").lower().replace("_", "-")
    return any(word in name for word in _SECRET_WORDS)


def masked(argv: list[str]) -> list[str]:
    """`argv` with the value of every secret-bearing option written as `***`, as `--opt value` or `--opt=value`."""
    out: list[str] = []
    hide_next = False
    for arg in argv:
        if hide_next:
            out.append(MASK)
            hide_next = False
            continue
        if arg.startswith("-") and arg != "--":
            option, eq, _value = arg.partition("=")
            if _is_secret(option):
                if eq:
                    out.append(f"{option}={MASK}")
                else:
                    out.append(arg)
                    hide_next = True
                continue
        out.append(arg)
    return out


def _subcommand(argv: list[str]) -> str | None:
    """The subcommand typed (`check`, `identity`): the first word that is not an option or an option's value."""
    takes_value = {"--project", "--working-copy"}
    skip = False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg in takes_value:
            skip = True
            continue
        if arg.startswith("-"):
            continue
        return arg
    return None


def _first_start(path: Path) -> datetime | None:
    """When the log's first run started (its first line's `started`), else when the file was last changed."""
    try:
        with path.open(encoding="utf-8") as fh:
            first = fh.readline()
        return datetime.fromisoformat(json.loads(first)["started"])
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return datetime.fromtimestamp(path.stat().st_mtime, UTC)
        except OSError:
            return None


def rotate(path: Path, now: datetime | None = None) -> Path | None:
    """Zip `path` and start a new log when its period has ended or it reached its size, by `[rotation.logs]`; keep
    the newest `keep` archives. Returns the archive written, or None when the log was not due (or another process
    rotated it first)."""
    from catalyst import rotation, settings

    conf = settings.load()["rotation"]["logs"]
    now = now or datetime.now(UTC)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return None
    started = _first_start(path)
    if not rotation.due(size, started, now, conf["period"], conf["max_mib"]):
        return None
    claimed = path.with_name(f"{path.name}.rotating.{os.getpid()}")
    try:
        path.replace(claimed)  # atomic: of two processes rotating at once, one gets the file
    except FileNotFoundError:
        return None
    stamp = (started or now).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = rotation.unique(path.with_name(f"commands-{stamp}.log.zip"))
    rotation.zip_file(claimed, archive, name=FILENAME)
    claimed.unlink()
    rotation.prune(sorted(path.parent.glob(ARCHIVE_GLOB)), conf["keep"])
    return archive


def entry(
    argv: list[str],
    started: datetime,
    ended: datetime,
    code: int,
    error: str | None = None,
    part: str | None = None,
) -> dict[str, Any]:
    """The JSON object one run is logged as."""
    from catalyst import version_string

    try:
        user = getpass.getuser()
    except Exception:  # no login name (a container without a passwd entry)
        user = None
    try:
        cwd = str(Path.cwd())
    except OSError:  # the directory was removed under the run
        cwd = None
    try:
        version = version_string()
    except Exception:
        version = None
    found: dict[str, Any] = {
        "started": started.isoformat(timespec="milliseconds"),
        "duration_ms": int((ended - started).total_seconds() * 1000),
        "part": part or current_part(),
        "user": user,
        "pid": os.getpid(),
        "version": version,
        "cwd": cwd,
        "command": _subcommand(argv),
        "argv": masked(argv),
        "exit": code,
    }
    if error:
        found["error"] = error
    return found


def record(
    argv: list[str],
    started: datetime,
    code: int,
    error: str | None = None,
    part: str | None = None,
) -> Path | None:
    """Append one run to its part's log and return the log's path; None when it could not be written.

    Never raises: a log that cannot be written leaves the command's outcome as it was.
    """
    try:
        line = entry(argv, started, datetime.now(UTC), code, error, part)
        path = log_path(line["part"])
        with contextlib.suppress(Exception):  # a legacy folder that cannot be moved leaves it where it was
            adopt_legacy(line["part"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(Exception):  # a rotation that fails leaves the log growing, never the line unwritten
            rotate(path)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        return path
    except Exception:
        return None


def exit_code(value: object) -> int:
    """The exit code a `SystemExit` carries: None is 0, an int is itself, anything else (a message) is 1."""
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    return 1
