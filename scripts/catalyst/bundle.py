"""The kernel catalyst.pyz carries (REQ-000106).

`package_release.build_cli` bundles `framework/kernel` into the zipapp under
`catalyst_kernel/`, with a `manifest.json` naming its version, so `catalyst
init` runs from the installed launcher (whose runtime holds that pyz) with no
catalyst checkout and no `--kernel`. Run from source, the checkout's own
`framework/kernel` is the default instead.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

PREFIX = "catalyst_kernel/"
"""Where `catalyst.pyz` holds the kernel."""

APP = "catalyst-app"
"""The directory of a runtime's site-packages that holds the code of the `catalyst.pyz` beside it, unpacked
(`runtime.ensure_runtime`)."""


def running_pyz() -> Path | None:
    """The catalyst.pyz this process runs from: `python catalyst.pyz`, or a
    runtime's `python -m catalyst`, whose code was unpacked from the one beside
    it. A runtime built before 0.144.1 runs from inside the file."""
    here = Path(__file__).resolve()
    app = here.parents[1]
    beside = [app.with_name("catalyst.pyz")] if app.name == APP else []
    for candidate in (Path(sys.argv[0]), *beside, *here.parents):
        if candidate.suffix == ".pyz" and candidate.is_file():
            return candidate
    return None


def checkout_kernel() -> Path | None:
    """`framework/kernel` of the catalyst checkout this runs from, if any."""
    kernel = Path(__file__).resolve().parent.parent.parent / "framework" / "kernel"
    return kernel if (kernel / "rules-of-rules.template.md").is_file() else None


def extract_kernel(pyz: Path, dest: Path) -> Path | None:
    """The kernel bundled in `pyz`, extracted under `dest`; None if it holds none."""
    with zipfile.ZipFile(pyz) as zf:
        names = [n for n in zf.namelist() if n.startswith(PREFIX) and not n.endswith("/")]
        if f"{PREFIX}rules-of-rules.template.md" not in names:
            return None
        kernel = dest / "kernel"
        for name in names:
            target = kernel / name[len(PREFIX) :]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(name))
    return kernel


def default_kernel(tmp: Path) -> Path | None:
    """The kernel a command uses when `--kernel` is not given: this checkout's,
    else the one bundled in the running catalyst.pyz (extracted under `tmp`)."""
    kernel = checkout_kernel()
    if kernel is not None:
        return kernel
    pyz = running_pyz()
    return extract_kernel(pyz, tmp) if pyz is not None else None


def kernel_text(relative: str) -> str | None:
    """One file of the kernel this runs with (the checkout's, else the one bundled in the pyz), as text; None if
    it has none."""
    kernel = checkout_kernel()
    if kernel is not None:
        path = kernel / relative
        return path.read_text(encoding="utf-8") if path.is_file() else None
    pyz = running_pyz()
    if pyz is None:
        return None
    with zipfile.ZipFile(pyz) as zf:
        try:
            return zf.read(PREFIX + relative).decode("utf-8")
        except KeyError:
            return None
