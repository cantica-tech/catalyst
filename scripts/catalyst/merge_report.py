"""What the merge table would have decided (`catalyst merge report`, REQ-000145, ADR-000053): each file two sides
changed at once, part by part, from the versions and roles the journal records (`merge_record`).

Nothing is stored: the verdict follows from the table in force now, so correcting the table corrects the whole report.
The rules, for one part both sides may have changed since the version they started from:

- A person's standing in a part is the strongest their recorded roles give: `decides`, `writes`, or none. A role that
  administers counts only where the line names it. On the shared side the strongest of all who changed it counts, on
  the incoming side whoever changed it last.
- A `Status` is its workflow's: the table says nothing of who may move it, and a person settles one both moved.
- One side changed it: it lands, or is a proposal when they have no standing.
- Both did, to one value: nothing to decide. A list: both sides' additions and removals.
- Otherwise the higher standing stands and the other is kept as a proposal; equal standing is a tie, a person's; with
  no standing on either side, both are proposals.
"""

from __future__ import annotations

import datetime
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from catalyst import journal, merge_record, merge_table, parts
from catalyst.corpus import norm_field
from catalyst.deployment import Deployment

SHARED, INCOMING = "shared", "incoming"
# the verdicts
LANDS, PROPOSAL, SAME, BOTH, ROLE, TIE, PROPOSALS, WORKFLOW, UNKNOWN = (
    "lands",
    "proposal",
    "same",
    "both",
    "role",
    "tie",
    "proposals",
    "workflow",
    "unknown",
)
STANDINGS = ("none", "writes", "decides")
OTHER = "other"  # what stands now is neither side's


@dataclass
class _Reader:
    """The journal and the versions it names, as the report asks for them: every blob read once."""

    dep: Deployment
    entries: list[tuple[str, dict, str]]
    unmerged: list[dict] = field(default_factory=list)  # entries only the shared copy has
    wrote: dict[tuple[str, str | None], list[tuple[int, dict]]] = field(default_factory=dict)
    met: int = 0  # the place in the journal of the merge being judged
    texts: dict[str, str | None] = field(default_factory=dict)
    split: dict[tuple[str, str], dict[str, tuple[str, str]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for at, entry in [*((-1, e) for e in self.unmerged), *enumerate(e for _, e, _ in self.entries)]:
            for f in entry.get("files") or []:
                if isinstance(f, dict) and f.get("before") != f.get("after"):
                    self.wrote.setdefault((str(f.get("path")), f.get("after")), []).append((at, entry))
        self.load({s for _, e, _ in self.entries for s in merge_record.shas(e)})

    def load(self, shas: set[str]) -> None:
        """Read blobs together; one that is gone, redacted or no text is None."""
        from catalyst.serve import read_blobs

        wanted = sorted(shas - set(self.texts))
        found = read_blobs(self.dep.root, wanted) if wanted else {}
        for sha in wanted:
            try:
                self.texts[sha] = found[sha].decode("utf-8").replace("\r\n", "\n")
            except (KeyError, UnicodeDecodeError):
                self.texts[sha] = None

    def text(self, sha: str | None) -> str | None:
        """A version's text: empty for a file that was not there, None when it cannot be read."""
        if sha is None:
            return ""
        self.load({sha})
        return self.texts[sha]

    def parts(self, kind: str, sha: str | None) -> dict[str, tuple[str, str]] | None:
        """A version's parts, by what their names are compared by: (name, text). Blank lines at a part's end are the
        gap to the next one, never a change. None when the version cannot be read."""
        text = self.text(sha)
        if text is None:
            return None
        key = (kind, sha or "")
        if key not in self.split:
            if not text:
                found = []
            elif kind in (merge_table.DOMAIN, merge_table.ACCESS):
                found = [parts.Part(parts.WHOLE, text)]
            else:
                found = parts.rules(text) if kind == merge_table.RULE else parts.entity(text)
            self.split[key] = {parts.key(p.name): (p.name, p.text.rstrip()) for p in found if p.text.strip()}
        return self.split[key]

    def value(self, kind: str, sha: str | None, part: str) -> str | None:
        """One part of a version, or None when it has none (or cannot be read). `file` is all of it."""
        if part == parts.WHOLE:
            return (self.text(sha) or "").rstrip() or None
        return ((self.parts(kind, sha) or {}).get(part) or ("", None))[1]

    def writers(self, path: str, kind: str, base: str | None, sha: str | None, part: str) -> list[dict | None]:
        """The entries that changed `part` between `base` and the version `sha`, the last one first. None stands for
        a version the journal does not say who wrote. A merge changed only what it holds of neither side."""
        out: list[dict | None] = []
        seen: set[str | None] = set()
        while sha != base and sha not in seen:
            seen.add(sha)
            here = self.value(kind, sha, part)
            entry = self._writer(path, sha)
            if entry is None:
                return [*out, None] if here != self.value(kind, base, part) else out
            held = (entry.get("versions") or {}).get(path)
            if held:
                side = next((s for s in (INCOMING, SHARED) if self.value(kind, held.get(s), part) == here), None)
                if side is None:
                    return [*out, entry]
                sha = held.get(side)
                continue
            before = next(f.get("before") for f in entry["files"] if f.get("path") == path)
            if self.value(kind, before, part) != here:
                out.append(entry)
            sha = before
        return out

    def _writer(self, path: str, sha: str | None) -> dict | None:
        """Who made a version (None: who removed the file): the last to do so before the two sides met. Whoever
        settles a conflict by taking the other side's version records that very content, and did not write it."""
        made = self.wrote.get((path, sha)) or []
        before = [entry for at, entry in made if at < self.met]
        return before[-1] if before else made[0][1] if made else None


def kind_of(dep: Deployment, rel: str) -> str | None:
    """What the merge table calls the criterion file `rel`: a type's prefix, `rule`, `domain` or `IAM`; None for a
    file it says nothing of: an index, the signers ledger, a template, a definition."""
    from catalyst import generated

    path = PurePosixPath(rel)
    if generated.merger(dep, rel) in (generated.merge_index, generated.merge_lines) or "templates" in path.parts:
        return None
    if path.parts[0] == merge_table.ACCESS:
        return merge_table.ACCESS
    if path.suffix != ".md":
        return None
    for prefix, etd in dep.etds.items():
        folder = dep.folder(etd)
        if (
            folder
            and path.name.startswith(f"{prefix}-")
            and path.is_relative_to(folder.relative_to(dep.root).as_posix())
        ):
            return prefix
    if path.parts[0] != "rules" or path.stem in (path.parent.name, "README"):
        return None
    return merge_table.DOMAIN if path.parts[1] == "domains" else merge_table.RULE


def _skipped(dep: Deployment, kind: str) -> set[str]:
    """The fields no person writes: catalyst derives them, from the title or from what cites the entity."""
    from catalyst.edit import NEVER_EDITED, _derived_fields

    if kind not in dep.etds:
        return set()
    return {
        parts.key(parts.FIELD + n)
        for n in (*NEVER_EDITED, *_derived_fields(dep, kind))
        if norm_field(n) != norm_field("Status")
    }


def _side(line: merge_table.Line, wrote: list[dict | None], strongest: bool) -> dict:
    """Who changed a part on one side, and their standing in it (None when a role that counts is not recorded)."""

    def standing(entry: dict | None) -> int | None:
        if entry is None or not isinstance(entry.get("role_ids"), list):
            return None
        held = set(entry["role_ids"])
        return 2 if held & set(line.decides) else 1 if held & set(line.writes) else 0

    counted = [standing(e) for e in (wrote if strongest else wrote[:1])]
    known = [s for s in counted if s is not None]
    # an unknown role could only raise it: with a decider among them, it changes nothing
    level = max(known) if known and (len(known) == len(counted) or max(known) == 2) else None
    by: dict[str, dict] = {}
    for e in wrote:
        name = str(e.get("actor")) if e else "not recorded"
        by.setdefault(name, {"name": name, "roles": (e or {}).get("role_ids"), "via": (e or {}).get("via")})
    return {"by": list(by.values()), "standing": None if level is None else STANDINGS[level]}


def _items(value: str | None) -> list[str]:
    """What a list field's row holds."""
    cell = (value or "").strip().removesuffix("|").rpartition("|")[2]
    items = (i.strip().strip("`") for i in cell.split(","))
    return [i for i in items if i and not i.startswith("*(")]


def verdict(line: merge_table.Line, sides: dict[str, dict | None], same: bool) -> tuple[str, str | None]:
    """(what the table would have done, the side that would stand when it is one) for a part; `sides` holds None for
    a side that did not change it."""
    changed = {name: side for name, side in sides.items() if side}
    if len(changed) == 2 and same:
        return SAME, None
    if line.how == merge_table.WORKFLOW:
        return WORKFLOW, None  # who may move it is the workflow's to say, whichever side did
    levels = {name: side["standing"] for name, side in changed.items()}
    if None in levels.values():
        return UNKNOWN, None
    rank = {name: STANDINGS.index(level) for name, level in levels.items()}
    if len(rank) == 1:
        ((name, level),) = rank.items()
        return (LANDS, name) if level else (PROPOSAL, None)
    if rank[SHARED] == rank[INCOMING]:
        if not rank[SHARED]:
            return PROPOSALS, None
        return (BOTH, None) if line.how == merge_table.LIST else (TIE, None)
    if line.how == merge_table.LIST and min(rank.values()):
        return BOTH, None
    return ROLE, SHARED if rank[SHARED] > rank[INCOMING] else INCOMING


def _file(reader: _Reader, lines: list[merge_table.Line], path: str, held: dict, now: tuple[bool, str | None]) -> dict:
    """One file both sides changed: each part either changed, and what the table says of it."""
    dep, rel = reader.dep, path.removeprefix(journal.WC)
    kind = kind_of(dep, rel)
    out: dict[str, Any] = {"path": path, "id": None, "type": kind, "readable": True, "parts": []}
    if kind is None:
        return out
    base, shared, incoming = (held.get(s) for s in merge_record.SIDES)
    found = [reader.parts(kind, sha) for sha in (base, shared, incoming)]
    if any(f is None for f in found):
        return {**out, "readable": False}
    if kind in dep.etds:
        ids = journal.ARTIFACT_ID_RE.search(reader.text(shared) or reader.text(incoming) or "")
        out["id"] = ids.group(0) if ids else None
    names: dict[str, str] = {}
    for f in found:
        names.update({k: name for k, (name, _) in (f or {}).items()})
    if parts.WHOLE in names or not shared or not incoming:
        names = {parts.WHOLE: parts.WHOLE}  # one version is no list of parts, or is gone: the file is one
    settled, stands_now = now
    for key, name in names.items():
        if key in _skipped(dep, kind):
            continue
        was, theirs, ours = (reader.value(kind, sha, key) for sha in (base, shared, incoming))
        if was == theirs == ours:
            continue
        line = merge_table.line_for(lines, kind, name)
        sides = {
            SHARED: _side(line, reader.writers(path, kind, base, shared, key), True) if theirs != was else None,
            INCOMING: _side(line, reader.writers(path, kind, base, incoming, key), False) if ours != was else None,
        }
        result, stands = verdict(line, sides, theirs == ours)
        after, differs = None, False
        if settled:
            value = reader.value(kind, stands_now, key)
            after = SHARED if value == theirs else INCOMING if value == ours else OTHER
            if result == ROLE:
                differs = after != stands
            elif result == BOTH:
                from catalyst.generated import merge_set

                differs = set(_items(value)) != set(merge_set(_items(was), _items(ours), _items(theirs)))
        out["parts"].append(
            {
                "part": name,
                **sides,
                "result": result,
                "stands": stands,
                "covered": line.part != merge_table.REST or line.type in (merge_table.RULE, merge_table.DOMAIN),
                "line": line.source,
                "how": line.how,
                "now": after,
                "differs": differs,
            }
        )
    return out


def _published(dep: Deployment) -> Callable[[str], str | None] | None:
    """The shared copy's blob of a criterion path, as this copy last saw it; None when nothing is shared."""
    from catalyst import criterion, store
    from catalyst.serve import ServeShare

    share = store.share_for(dep)
    if isinstance(share, ServeShare):
        files = share.base()["files"]
        return files.get
    if not criterion.remote_url(dep.root):
        return None
    ref = f"origin/{criterion.shared_branch(dep)}"
    return lambda rel: (
        criterion.run(dep.root, "rev-parse", "-q", "--verify", f"{ref}:{rel}", check=False).stdout.strip() or None
    )


def _unmerged(dep: Deployment, entries: list[tuple[str, dict, str]]) -> list[dict]:
    """The entries of the git shared branch, as last fetched, that this copy does not have: after a push that stopped,
    who wrote the other version is recorded only there. A server's copy is not kept here: none."""
    from catalyst import criterion, store
    from catalyst.serve import ServeError, read_blobs, shard_bytes

    if not any(e.get("stopped") for _, e, _ in entries) or store.share_for(dep).driver != "git":
        return []
    ref = f"origin/{criterion.shared_branch(dep)}"
    listed = criterion.run(dep.root, "ls-tree", "-r", "-z", ref, "--", journal.SHARDS, check=False).stdout
    shards = {row.partition("\t")[2]: row.split()[2] for row in listed.split("\0") if row}
    blobs = read_blobs(dep.root, sorted(set(shards.values())))
    here, out = {raw.strip() for _, _, raw in entries}, []
    for rel, sha in shards.items():
        try:
            lines = (shard_bytes(rel, blobs.get(sha)) or b"").decode("utf-8").splitlines()
            out += [json.loads(line) for line in lines if line.strip() and line.strip() not in here]
        except (ServeError, ValueError):
            continue  # a malformed shard is `journal verify`'s to report
    return [e for e in out if isinstance(e, dict)]


def _is_published(dep: Deployment, where: str, raw: str, blob_of: Callable[[str], str | None]) -> bool:
    """Whether the shared copy holds this journal line: what stopped was settled, or it could not have been shared."""
    from catalyst.serve import ServeError, read_blobs, shard_bytes

    shard = "development/" + where.rsplit(":", 1)[0].removesuffix(journal.ARCHIVE)
    for rel in (shard, shard + journal.ARCHIVE):
        sha = blob_of(rel)
        try:
            data = shard_bytes(rel, read_blobs(dep.root, [sha]).get(sha)) if sha else None
        except ServeError:
            data = None
        if data and raw.strip().encode("utf-8") in data:
            return True
    return False


def _outcome(
    dep: Deployment, where: str, entry: dict, raw: str, path: str, blob_of: Callable[[str], str | None] | None
) -> tuple[bool, str | None]:
    """(whether the file was settled, its version since): what a merge made or, once a stopped one is published,
    what the shared copy holds. A landing's stop is the server's own: settled when the shared copy moved on."""
    if not entry.get("stopped"):
        made = [f for f in entry.get("files") or [] if f.get("path") == path]
        return (True, made[0].get("after")) if made else (False, None)
    if blob_of is None:
        return False, None
    held, now = entry["versions"][path], blob_of(path.removeprefix(journal.WC))
    if entry.get("via") == "server":
        return now not in (held.get(SHARED), held.get(INCOMING)), now
    return _is_published(dep, where, raw, blob_of), now


def _met(entries: list[tuple[str, dict, str]]) -> Iterator[tuple[str, dict, str, list[str]]]:
    """The entries of merges, each with its files, a stop's only when it is the last word: the same person who tries
    again from the same version meets the same conflict, once."""
    met = [e for e in entries if isinstance(e[1].get("versions"), dict)]
    later: set[tuple] = set()
    out = []
    for where, entry, raw in reversed(met):
        keep = []
        for path, held in entry["versions"].items():
            key = (entry.get("actor"), entry.get("via") == "server", path, held.get("base"))
            if not entry.get("stopped") or key not in later:
                keep.append(path)
            later.add(key)
        if keep:
            out.append((where, entry, raw, keep))
    yield from reversed(out)


def build(dep: Deployment, since: str | None = None) -> dict:
    """What `catalyst merge report` prints (`spec/merge-report.schema.json`)."""
    start = journal.parse_time(since) if since else None
    entries = [(where, e, raw) for where, e, raw in journal.read(dep) if e]
    reader, lines, blob_of = _Reader(dep, entries, _unmerged(dep, entries)), merge_table.table(dep), _published(dep)
    meetings, other = [], 0
    places = {id(e): at for at, (_, e, _) in enumerate(entries)}
    for where, entry, raw, paths in _met(entries):
        time = journal._entry_time(entry)
        if start and (time or datetime.datetime.max.replace(tzinfo=datetime.UTC)) < start:
            continue
        reader.met = places[id(entry)]
        files, settled = [], []
        for path in paths:
            now = _outcome(dep, where, entry, raw, path, blob_of)
            found = _file(reader, lines, path, entry["versions"][path], now)
            answers = (entry.get("contested") or {}).get(path) or {}
            for part in found["parts"]:
                if part["part"] in answers:
                    part["asked"] = answers[part["part"]]
            if found["type"] is None:
                other += 1
            elif found["parts"] or not found["readable"]:
                files.append(found)
                settled.append(now[0])
        if files:
            meetings.append(
                {
                    "time": entry.get("timestamp"),
                    "actor": entry.get("actor"),
                    "command": entry.get("command"),
                    "stopped": bool(entry.get("stopped")),
                    "settled": all(settled),
                    "files": files,
                }
            )
    counts = Counter(p["result"] for m in meetings for f in m["files"] for p in f["parts"])
    return {
        "since": since,
        "on": merge_table.agreed(dep) is not None,
        "meetings": meetings,
        "files": sum(len(m["files"]) for m in meetings),
        "counts": {k: counts[k] for k in (LANDS, PROPOSAL, SAME, BOTH, ROLE, TIE, PROPOSALS, WORKFLOW, UNKNOWN)},
        "other_files": other,
    }


# --- as text -----------------------------------------------------------------------------------
def _who(side: dict) -> str:
    return (
        " and ".join(
            f"{p['name']} ({'roles not recorded' if p['roles'] is None else ', '.join(p['roles']) or 'no role'})"
            for p in side["by"]
        )
        or "nobody recorded"
    )


def _name(side: dict) -> str:
    return " and ".join(p["name"] for p in side["by"]) or "someone"


def _says(p: dict) -> str:
    """What the table would have done with a part, in words."""
    changed = [p[s] for s in (SHARED, INCOMING) if p[s]]
    if p["result"] == ROLE:
        loser = p[INCOMING if p["stands"] == SHARED else SHARED]
        return f"{_name(p[p['stands']])}'s would stand, {_name(loser)}'s kept as a proposal"
    return {
        LANDS: "would land",
        PROPOSAL: "would be a proposal: no role of theirs may write it",
        SAME: "both made the same change",
        BOTH: "a list: both sides' changes would apply",
        TIE: f"a tie ({changed[0]['standing']} on both sides): a person settles it",
        PROPOSALS: "both would be proposals: neither may write it",
        WORKFLOW: "both moved it: a person settles it" if len(changed) == 2 else "its workflow decides, not the table",
        UNKNOWN: "cannot tell: roles not recorded",
    }[p["result"]]


def _asked(meeting: dict, file: dict) -> list[str]:
    """What was answered for each part asked about: the shared version kept, or the case that holds both."""
    who = meeting["actor"] or "someone"
    return [
        f"{who} kept the shared version of {_label(p['part'])}"
        if p["asked"] == SHARED
        else f"{who} disputed {_label(p['part'])} ({p['asked']} holds both)"
        for p in file["parts"]
        if p.get("asked")
    ]


def _label(part: str) -> str:
    if part == parts.WHOLE:
        return "the whole file"
    for lead in (parts.FIELD, parts.SECTION, parts.RULE):
        part = part.removeprefix(lead)
    return part


def _listed(title: str, rows: list[str]) -> list[str]:
    return ["", title, *(f"  {r}" for r in rows)] if rows else []


def render(report: dict) -> str:
    """The report for a person: each file, then what helps correct the table."""
    out: list[str] = []
    ties, differs, uncovered = [], [], []
    for m in report["meetings"]:
        for f in m["files"]:
            name = f["id"] or f["path"].removeprefix(journal.WC)
            out.append(f"{name}  {str(m['time'])[:10]}")
            if not f["readable"]:
                out.append("  a version of it cannot be read here (redacted, or never shared)")
            for side, said in ((SHARED, "shared"), (INCOMING, "not shared yet")):
                who = dict.fromkeys(_who(p[side]) for p in f["parts"] if p[side])
                if who:
                    out.append(f"  {said}: {'; '.join(who)}")
            width = max((len(_label(p["part"])) for p in f["parts"]), default=0)
            for p in f["parts"]:
                both = p[SHARED] and p[INCOMING]
                changed = "both changed it" if both else f"only {_name(p[SHARED] or p[INCOMING])}"
                out.append(f"    {_label(p['part']).ljust(width)}  {changed}: {_says(p)}")
                at = f"{name}: {_label(p['part'])}"
                if p["result"] in (TIE, PROPOSALS) or (p["result"] == WORKFLOW and both):
                    ties.append(at)
                if p["differs"]:
                    kept = {SHARED: "the shared version", INCOMING: "the incoming one"}.get(p["now"], "another text")
                    differs.append(f"{at}: {_says(p)}; {kept} stands now")
                if not p["covered"]:
                    uncovered.append(f"{f['type']} {_label(p['part'])}")
            if m["stopped"]:
                end = "a person settled it" if m["settled"] else "not settled yet, as far as this copy shows"
                out.append(f"  What happened: it stopped on a conflict, {end}")
            else:
                out.append("  What happened: " + "; ".join(["merged", *_asked(m, f)]))
            out.append("")
    if not report["meetings"]:
        since = f" since {report['since']}" if report["since"] else ""
        out.append(
            f"No recorded merge of two people's work{since}. Merges from before the roles were recorded are not here."
        )
    else:
        said = {
            LANDS: "would land",
            BOTH: "combined as a list",
            ROLE: "decided by role",
            TIE: "tied",
            PROPOSAL: "would be proposals",
            PROPOSALS: "would be proposals on both sides",
            WORKFLOW: "left to the workflow",
            SAME: "the same change twice",
            UNKNOWN: "unknown",
        }
        told = ", ".join(f"{report['counts'][k]} {text}" for k, text in said.items() if report["counts"][k])
        out.append(f"{report['files']} file(s) met: {told or 'nothing to decide'}")
        out += _listed("What a person did differs from the table:", differs)
        out += _listed("Left to a person:", ties)
        rows = [f"{k} ({n})" if n > 1 else k for k, n in Counter(uncovered).most_common()]
        out += _listed("No line covers (an admin decides):", rows)
    if report["other_files"]:
        out.append(f"\n{report['other_files']} other file(s) met that the table does not cover (indexes, templates).")
    out.append(
        "\nThe table settles no merge: this is what it would have decided. "
        + (
            "It is on: who decides a part changes it, and anyone else's change to it waits as a proposal."
            if report["on"]
            else "It is off: `catalyst merge on` lets it say who changes a part."
        )
    )
    return "\n".join(out) + "\n"
