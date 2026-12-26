"""What the journal records of concurrent work, for `catalyst merge report` to judge (REQ-000145, ADR-000053): the
three versions of each file both sides changed, on the merge's entry (`versions`), and one entry with no file for a
push, a pull or a landing that stopped on a conflict (`stopped`; action `conflict`, or the case a landing opened). No verdict is recorded: it follows
from the versions, the signers' roles and the merge table in force when the report is read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from catalyst import __version__, journal
from catalyst.deployment import Deployment

CONFLICT = "conflict"  # the action of the entry of a merge that stopped
INTENT = "Both sides changed these files: nothing was merged, a person settles them"
# what each side holds: the version both started from, the shared copy's, and the one not shared yet
SIDES = ("base", "shared", "incoming")
Found = Mapping[str, tuple[str | None, str | None, str | None]]


def versions(found: Found) -> dict[str, dict[str, str | None]]:
    """The `versions` of an entry, from each criterion path's (base, shared, incoming) blobs: the files both sides
    changed, and not to the same content. A journal shard is never one: it only grows."""
    return {
        journal.WC + path: dict(zip(SIDES, blobs, strict=True))
        for path, blobs in sorted(found.items())
        if not path.startswith((journal.SHARDS + "/", journal.LEGACY)) and len(set(blobs)) == len(SIDES)
    }


def shas(entry: dict) -> set[str]:
    """Every blob an entry's `versions` name: kept and shared like those of its files, so that the merge can be
    judged on any machine."""
    held = entry.get("versions")
    sides = [v for v in held.values() if isinstance(v, dict)] if isinstance(held, dict) else []
    return {str(v[side]) for v in sides for side in SIDES if v.get(side)}


def known(dep: Deployment, held: dict) -> bool:
    """Whether an entry records already that these very versions stopped a merge: trying again adds nothing."""
    return any(e and e.get("stopped") and e.get("versions") == held for _, e, _ in journal.read(dep))


def stopped(paths: Iterable[str], held: dict) -> dict:
    """The fields that say, on an entry, that a merge stopped on `paths`: they are what makes it one."""
    return {"stopped": [journal.WC + p for p in sorted(paths)], "versions": held}


def stop(dep: Deployment, signer: dict, command: str, artifact: str, on: list[str], found: Found) -> dict | None:
    """Journal that a push or a pull stopped on the files `on`, once per set of versions; None when that is
    recorded already, when nobody signs, or when no version is known."""
    held = versions(found)
    actor = signer.get("git_username") or signer.get("name")
    if not held or not actor:
        return None
    with journal.journal_lock(dep):
        if known(dep, held):
            return None
        made = {
            "timestamp": journal.now(),
            "actor": str(actor),
            "command": command,
            "action": CONFLICT,
            "artifact": artifact,
            "targets": [],
            "intent": [INTENT],
            "files": [],
            **stopped((p for p in on if p in found), held),
            "writer": f"catalyst/{__version__}",
        }
        journal.pin(dep.root, shas(made))
        journal.write(dep, made)
    return made
