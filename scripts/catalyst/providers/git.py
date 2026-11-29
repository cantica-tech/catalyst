"""Plain git: a bare repository on disk or over SSH, no hosting service (design 35 §3, group `plain`).

It declares no host capability: every one is reported through `CapabilityError`. What catalyst supplies in
their place (its own review queue, a `pre-receive` hook, merges read from the branch history) is built on top
of it, never hidden inside it; today `catalyst serve`'s landing does it for the criterion (`serve_landing.GitForge`).
"""

from __future__ import annotations

from typing import ClassVar

from catalyst.providers import Provider


class PlainGit(Provider):
    """A remote reached with git alone."""

    name: ClassVar[str] = "git"
    group: ClassVar[str] = "plain"
    capabilities: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, url: str):
        #: The remote's URL, as git reaches it.
        self.url = url
