"""Per-criterion runtime (roadmap R3.1a, ADR-010 §6).

One runtime per catalyst version, built once per machine in
`$CATALYST_HOME/runtimes/<version>/`: a virtual environment (uv's
`--relocatable` when uv is installed, else Python's own `venv`) whose
site-packages holds `catalyst.pyz`, its code unpacked and compiled in
`catalyst-app/`, and a `catalyst.pth` naming that directory, so `python -m
catalyst` runs it — nothing is installed, nothing is activated. The code is
unpacked because Python never keeps what it compiles from a zip: run from
`catalyst.pyz`, every command would compile all of catalyst again. The file
itself stays, for what copies or reads it (`bundle.running_pyz`).
Creating or loading a criterion copies that runtime into `<criterion>/.venv`;
several criteria pinned to different versions run side by side.

The launcher (`$CATALYST_HOME/bin/catalyst`, plus `catalyst.cmd` on Windows)
is a stdlib script any `python3` can run: it finds the project above the
current directory and runs its criterion's `.venv`, or a legacy deployment's
vendored `.criterion/bin/catalyst.pyz`. `sync`, and an agent run of
`/sync-framework`, run the newest runtime instead when the project's is older.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import project_file
from catalyst import bundle

MARKER = "catalyst-version"
MIN_PYTHON = (3, 13)


class RuntimeError_(Exception):
    pass


def runtimes() -> Path:
    return project_file.home() / "runtimes"


def venv_python(venv: Path) -> Path:
    win = venv / "Scripts" / "python.exe"
    return win if win.exists() or os.name == "nt" else venv / "bin" / "python"


def site_packages(venv: Path) -> Path:
    if (venv / "Lib" / "site-packages").is_dir():
        return venv / "Lib" / "site-packages"
    found = sorted(venv.glob("lib/python3*/site-packages"))
    if not found:
        raise RuntimeError_(f"{venv} has no site-packages")
    return found[-1]


def _create_venv(target: Path) -> None:
    uv = shutil.which("uv")
    if uv:
        res = subprocess.run(
            [uv, "venv", "--quiet", "--relocatable", "--python", f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}", str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if res.returncode == 0:
            return
        shutil.rmtree(target, ignore_errors=True)
    if sys.version_info < MIN_PYTHON:
        raise RuntimeError_(
            f"building a runtime needs uv, or Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ "
            f"(this is {sys.version.split()[0]})"
        )
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(target)], check=True, capture_output=True)


def _unpack(pyz: Path, venv: Path) -> None:
    """`pyz`'s code in `venv`'s site-packages, compiled, where `python -m catalyst` finds it. The bundled kernel stays in
    the file: commands read it from there."""
    site = site_packages(venv)
    app = site / bundle.APP
    with zipfile.ZipFile(pyz) as zf:
        zf.extractall(app, [n for n in zf.namelist() if n != "__main__.py" and not n.startswith(bundle.PREFIX)])
    # By the runtime's own Python, whose version the compiled files are for. `unchecked-hash`: they stay valid when the
    # runtime is copied, whatever happens to the files' dates. Should it fail, Python compiles each module at first use.
    subprocess.run(
        [str(venv_python(venv)), "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", str(app)],
        capture_output=True,
        check=False,
    )
    (site / "catalyst.pth").write_text(f"{bundle.APP}\n", encoding="utf-8")


def ensure_runtime(version: str, pyz: Path) -> Path:
    """The runtime for `version`, built from `pyz` when missing."""
    target = runtimes() / version
    if (target / MARKER).is_file() and venv_python(target).exists():
        return target
    staging = target.with_name(f".{version}.building")
    shutil.rmtree(staging, ignore_errors=True)
    staging.parent.mkdir(parents=True, exist_ok=True)
    _create_venv(staging)
    shutil.copyfile(pyz, site_packages(staging) / "catalyst.pyz")
    _unpack(pyz, staging)
    (staging / MARKER).write_text(version + "\n", encoding="utf-8")
    shutil.rmtree(target, ignore_errors=True)
    staging.rename(target)
    return target


def installed_version(venv: Path) -> str | None:
    marker = venv / MARKER
    return marker.read_text(encoding="utf-8").strip() if marker.is_file() else None


def install_into(criterion: Path, version: str, pyz: Path) -> tuple[Path, bool]:
    """Copy the runtime for `version` into `<criterion>/.venv` unless it is
    already there; keep `.venv` out of the criterion's git repository."""
    venv = criterion / ".venv"
    changed = False
    if installed_version(venv) != version or not venv_python(venv).exists():
        source = ensure_runtime(version, pyz)
        shutil.rmtree(venv, ignore_errors=True)
        shutil.copytree(source, venv, symlinks=True)
        changed = True
    ignore = criterion / ".gitignore"
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.is_file() else []
    if "/.venv" not in lines:
        ignore.write_text("\n".join([*lines, "/.venv"]) + "\n", encoding="utf-8")
    return venv, changed


# --- prune (REQ-000104) ---------------------------------------------------------
def _version_key(name: str, path: Path) -> tuple[list[int], float]:
    """The launcher's order: the highest X.Y.Z, then the latest built."""
    head = re.match(r"[\d.]*", name)
    return [int(n) for n in re.findall(r"\d+", head.group() if head else "")], path.stat().st_mtime


def _size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            with contextlib.suppress(OSError):  # a file gone meanwhile
                total += (Path(root) / f).lstat().st_size
    return total


def criteria_runtimes() -> dict[str, list[str]]:
    """Each runtime version a criterion of the home carries in its `.venv`,
    with those criteria (`projects/<name>` or `workspaces/<name>`)."""
    used: dict[str, list[str]] = {}
    for kind in ("projects", "workspaces"):
        for criterion in sorted((project_file.home() / kind).glob("*/criterion")):
            version = installed_version(criterion / ".venv")
            if version:
                used.setdefault(version, []).append(f"{kind}/{criterion.parent.name}")
    return used


def prune(running: str, apply: bool = False) -> dict:
    """The runtimes no criterion of the home uses, removed when `apply`.

    A runtime is a build cache (each criterion runs its own `.venv` copy), so
    one is kept only when a criterion's `.venv` carries its version, when it is
    the running catalyst's, or when it is the newest (the launcher's runtime
    outside any project). Half-built `.<version>.building` directories go too."""
    used = criteria_runtimes()
    built = [p for p in runtimes().glob("*") if p.is_dir() and not p.name.startswith(".")]
    newest = max(built, key=lambda p: _version_key(p.name, p)).name if built else None
    kept, removed = [], []
    for path in sorted(built, key=lambda p: _version_key(p.name, p)):
        reasons = [f"used by {', '.join(used[path.name])}"] if path.name in used else []
        reasons += ["running"] if path.name == running else []
        reasons += ["newest"] if path.name == newest else []
        if reasons:
            kept.append({"version": path.name, "why": "; ".join(reasons)})
        else:
            removed.append({"version": path.name, "path": str(path), "bytes": _size(path)})
    for path in sorted(runtimes().glob(".*.building")):
        removed.append({"version": path.name, "path": str(path), "bytes": _size(path)})
    if apply:
        for item in removed:
            shutil.rmtree(item["path"], ignore_errors=True)
    return {
        "home": str(project_file.home()),
        "applied": apply,
        "kept": kept,
        "removed": removed,
        "bytes": sum(item["bytes"] for item in removed),
    }


# --- launcher --------------------------------------------------------------
LAUNCHER = r'''#!/usr/bin/env python3
"""catalyst launcher (installed by `catalyst runtime install`): runs the
catalyst of the project you are in — its criterion's .venv, or a legacy
deployment's .criterion/bin/catalyst.pyz. An upgrade runs the newest runtime
when the project's is older. Stdlib only, any Python 3."""
import json, os, re, sys
from pathlib import Path

home = Path(os.environ.get("CATALYST_HOME") or Path.home() / ".catalyst").expanduser()


def project_name(directory):
    toml = directory / "catalyst.toml"
    if toml.is_file():
        m = re.search(r'^(?:project_name|name)\s*=\s*"((?:[^"\\]|\\.)*)"', toml.read_text(encoding="utf-8"), re.M)
        return (m.group(1) if m else None), True
    for pointer in sorted(directory.glob("*.catalyst")):
        if not pointer.is_file():
            continue  # $HOME/.catalyst, catalyst's own home, is a directory, never a pointer
        try:
            return json.loads(pointer.read_text(encoding="utf-8")).get("project_name"), True
        except (ValueError, OSError):
            pass
    return None, False


def python_of(venv):
    for p in (venv / "bin" / "python", venv / "Scripts" / "python.exe"):
        if p.exists():
            return p
    return None


def numbers(version):
    return [int(n) for n in re.findall(r"\d+", re.match(r"[\d.]*", version).group())]


def newest_runtime():
    # the highest X.Y.Z, then the latest built (a build's +g<sha> does not order)
    runtimes = sorted((home / "runtimes").glob("*/"), key=lambda p: (numbers(p.name), p.stat().st_mtime))
    return runtimes[-1] if runtimes else None


def upgrades(args):
    """Whether these arguments upgrade the project: `sync`, or an agent run of `/sync-framework`."""
    args = list(args)
    while args and args[0].startswith("--"):  # the options before the verb, each with its value
        option = args.pop(0)
        if option in ("--project", "--working-copy") and args:
            args.pop(0)
    return args[:1] == ["sync"] or (args[:2] == ["agent", "run"] and any(
        a.lstrip("/") == "sync-framework" for a in args[2:]))


def newer_python(criterion):
    """The newest runtime's Python when it is a later release than the criterion's, else None."""
    newest, deployed = newest_runtime(), criterion / "version.txt"
    if newest is None or not deployed.is_file():
        return None
    later = numbers(newest.name) > numbers(deployed.read_text(encoding="utf-8").strip())
    return python_of(newest) if later else None


def main():
    cwd, pwd = os.getcwd(), os.environ.get("PWD")
    # PWD keeps the path as the shell sees it (through symlinks), but only when it is this directory
    start = Path(pwd if pwd and os.path.realpath(pwd) == os.path.realpath(cwd) else cwd)
    # `mcp` serves every project on the machine (each tool call runs that project's own catalyst):
    # it always runs the newest runtime
    for d in (() if sys.argv[1:2] == ["mcp"] else (start, *start.parents)):
        name, found = project_name(d)
        if not found:
            continue
        criterion = home / "projects" / name / "criterion" if name else None
        py = python_of(criterion / ".venv") if criterion and criterion.is_dir() else None
        if py:
            if upgrades(sys.argv[1:]):  # an old catalyst may not know how to reach the release asked for
                py = newer_python(criterion) or py
            os.execv(str(py), [str(py), "-m", "catalyst", *sys.argv[1:]])
        legacy = d / ".criterion" / "bin" / "catalyst.pyz"
        if legacy.is_file():
            os.execv(sys.executable, [sys.executable, str(legacy), *sys.argv[1:]])
        sys.exit(f"catalyst: {d} has no reachable criterion (expected {criterion})")
    newest = newest_runtime()
    py = python_of(newest) if newest else None
    if py:                               # outside any project (e.g. `catalyst init`), or `mcp`: the newest runtime
        os.execv(str(py), [str(py), "-m", "catalyst", *sys.argv[1:]])
    sys.exit("catalyst: no project here and no runtime installed (`catalyst runtime install`)")


main()
'''

LAUNCHER_CMD = '@echo off\r\npy -3 "%~dp0catalyst" %*\r\n'


def install_launcher() -> Path:
    bin_dir = project_file.home() / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / "catalyst"
    launcher.write_text(LAUNCHER, encoding="utf-8")
    launcher.chmod(0o755)
    (bin_dir / "catalyst.cmd").write_text(LAUNCHER_CMD, encoding="utf-8")
    return launcher


def own_pyz(tmp: Path) -> Path:
    """The catalyst.pyz this process runs from, or one built from this checkout."""
    if running := bundle.running_pyz():
        return running
    import package_release

    return package_release.build_cli(Path(package_release.ROOT), tmp / "catalyst.pyz")


def pyz_version(pyz: Path) -> str:
    """The version a catalyst.pyz reports (`X.Y.Z[+g<sha>[.dirty]]`): the
    runtime's label, so a development build never shares a release's runtime."""
    res = subprocess.run(
        [sys.executable, str(pyz), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )
    if res.returncode != 0 or not res.stdout.startswith("catalyst "):
        raise RuntimeError_(f"{pyz} does not run: {res.stderr.strip()}")
    return res.stdout.split()[1]
