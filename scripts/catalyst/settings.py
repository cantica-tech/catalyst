"""This machine's catalyst settings: `$CATALYST_HOME/settings.toml` (fw-STRUCTURE-000040, REQ-000140).

One file for every way catalyst runs on the machine: the command line from a terminal or an agent, the VS Code
extension and the Electron app all read it, and the apps write it only through `catalyst settings set|reset`, so
every caller applies the same limits. A setting the file leaves out, or gives a value catalyst does not accept, reads
as its default.

The settings so far are rotation's:

    [rotation.logs]      # each part's command log, $CATALYST_HOME/projects/<part>/logs/commands.log
    period = "daily"     # daily | weekly | monthly | none: rotate when a new period starts
    max_mib = 10         # rotate at this size, in MiB; 0: no size limit
    keep = 30            # zipped archives kept per log, the oldest removed first; 0: keep all

    [rotation.journal]   # each journal shard, development/journal/<actor>@<machine>/<period>.jsonl
    period = "daily"
    max_mib = 10         # a shard past it is continued in a new part of the same period

A journal shard is never deleted: its archives are kept whatever `keep` says (INV-17, L7).
"""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

PERIODS = ("daily", "weekly", "monthly", "none")
"""The periods a rotation accepts; `none` rotates on size alone."""

DEFAULTS: dict[str, Any] = {
    "rotation": {
        "logs": {"period": "daily", "max_mib": 10, "keep": 30},
        "journal": {"period": "daily", "max_mib": 10},
    }
}
"""Every setting and its default: what a missing or unacceptable value reads as."""


class SettingsError(Exception):
    """A key catalyst does not know, or a value it does not accept for that key."""


def path() -> Path:
    """The settings file: `$CATALYST_HOME/settings.toml`."""
    import project_file

    return project_file.home() / "settings.toml"


def _keys(tree: dict[str, Any], prefix: str = "") -> list[str]:
    """Every leaf key of `tree`, dotted (`rotation.logs.period`)."""
    out: list[str] = []
    for name, value in tree.items():
        key = f"{prefix}{name}"
        out += _keys(value, key + ".") if isinstance(value, dict) else [key]
    return out


KEYS = tuple(_keys(DEFAULTS))
"""The dotted keys `set` and `reset` accept."""


def default(key: str) -> Any:
    """`key`'s default value (SettingsError for a key catalyst does not know)."""
    if key not in KEYS:
        raise SettingsError(f"no setting '{key}' (settings: {', '.join(KEYS)})")
    node: Any = DEFAULTS
    for part in key.split("."):
        node = node[part]
    return node


def parse(key: str, value: object) -> Any:
    """`value` as `key` takes it: a period one of `PERIODS`, a size or a count a whole number ≥ 0."""
    expected = default(key)
    if isinstance(expected, str):
        text = str(value).strip().lower()
        if text not in PERIODS:
            raise SettingsError(f"{key} is one of {', '.join(PERIODS)}, not '{value}'")
        return text
    if isinstance(value, bool):
        raise SettingsError(f"{key} is a whole number ≥ 0, not '{value}'")
    try:
        number = int(str(value).strip()) if not isinstance(value, int) else value
    except ValueError:
        raise SettingsError(f"{key} is a whole number ≥ 0, not '{value}'") from None
    if number < 0:
        raise SettingsError(f"{key} is a whole number ≥ 0, not '{value}'")
    return number


def _stored() -> dict[str, Any]:
    """The file's own values, as written (an unreadable or malformed file reads as empty)."""
    try:
        with path().open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _lookup(tree: dict[str, Any], key: str) -> Any:
    """`key`'s value in `tree`, or None when it is not there."""
    node: Any = tree
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def load() -> dict[str, Any]:
    """Every setting, the file's value where it is acceptable, else the default."""
    stored = _stored()
    out = copy.deepcopy(DEFAULTS)
    for key in KEYS:
        value = _lookup(stored, key)
        if value is None:
            continue
        try:
            parsed = parse(key, value)
        except SettingsError:
            continue
        node = out
        *parents, leaf = key.split(".")
        for part in parents:
            node = node[part]
        node[leaf] = parsed
    return out


def get(key: str) -> Any:
    """One setting's value (`rotation.logs.keep`)."""
    default(key)
    return _lookup(load(), key)


def _dump(stored: dict[str, Any]) -> str:
    """The settings file's text: a header, then one table per section, only the keys catalyst knows."""
    lines = [
        "# catalyst's settings for this machine (catalyst settings show|set|reset). Missing keys take their default.",
    ]
    sections: dict[str, list[str]] = {}
    for key in KEYS:
        value = _lookup(stored, key)
        if value is None:
            continue
        table, leaf = key.rsplit(".", 1)
        sections.setdefault(table, []).append(f'{leaf} = "{value}"' if isinstance(value, str) else f"{leaf} = {value}")
    for table, rows in sections.items():
        lines += ["", f"[{table}]", *rows]
    return "\n".join(lines) + "\n"


def _write(stored: dict[str, Any]) -> Path:
    """Write the settings atomically (a temporary file renamed over the old one)."""
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(_dump(stored), encoding="utf-8")
    temp.replace(target)
    return target


def _known(stored: dict[str, Any]) -> dict[str, Any]:
    """`stored` reduced to the keys catalyst knows with acceptable values: what a rewrite keeps."""
    out: dict[str, Any] = {}
    for key in KEYS:
        value = _lookup(stored, key)
        if value is None:
            continue
        try:
            _put(out, key, parse(key, value))
        except SettingsError:
            continue
    return out


def _put(tree: dict[str, Any], key: str, value: Any) -> None:
    """Set dotted `key` in `tree`, creating its tables."""
    *parents, leaf = key.split(".")
    for part in parents:
        tree = tree.setdefault(part, {})
    tree[leaf] = value


def set_value(key: str, value: object) -> Any:
    """Store `key` = `value` in the settings file and return the value as stored."""
    parsed = parse(key, value)
    stored = _known(_stored())
    _put(stored, key, parsed)
    _write(stored)
    return parsed


def reset(key: str) -> Any:
    """Remove `key` from the settings file, so it reads as its default again; returns that default."""
    value = default(key)
    stored = _known(_stored())
    *parents, leaf = key.split(".")
    node: Any = stored
    for part in parents:
        node = node.get(part, {}) if isinstance(node, dict) else {}
    if isinstance(node, dict):
        node.pop(leaf, None)
    _write(stored)
    return value


def show() -> dict[str, Any]:
    """What `catalyst settings show --json` prints: the file, every setting's value and every default."""
    return {"path": str(path()), "settings": load(), "defaults": copy.deepcopy(DEFAULTS)}
