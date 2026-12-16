"""`catalyst brief <file>` (fw-STRUCTURE-000041, REQ-000142): what went wrong in a file before, for whoever is about
to change it.

A module says which of its types record a failure (`in_brief`) and which enum field ranks them (`brief_order`, its
first value the most serious): the kernel names none (L9). An entity belongs to the file when a journal entry that
changed the file targets it, names it, or targets an entity whose grounding is inherited from it; or when a commit
that changed the file names it. Targets alone miss most of them: work is often journaled against the rule it restores,
with the failure named only in the intent or the commit.

Only recorded facts are shown, and nothing at all for a file with none, so silence has one meaning. Whatever would
make it mean something else (no type declared, no such file, no readable history) is an error. Nothing is written.
"""

from __future__ import annotations

import re
from pathlib import Path

from catalyst import journal, proc
from catalyst.conditions import norm_field
from catalyst.corpus import Corpus, ref_values
from catalyst.deployment import Deployment

#: how many failures a brief shows unless asked for all
SHOWN = 3
#: how far a target's inherited grounding is followed (a guard against a cycle, not a limit anything reaches)
_DEPTH = 5


class BriefError(Exception):
    """Why a brief cannot be given, said to the person."""


def _file(dep: Deployment, path: str, cwd: Path | None = None) -> str:
    """`path` relative to the project's root, as POSIX; BriefError for a directory or a path outside the project."""
    if dep.standalone:
        raise BriefError("a criterion opened alone has no project files: run it in the project")
    given = Path(path)
    absolute = (given if given.is_absolute() else (cwd or Path.cwd()) / given).resolve()
    try:
        rel = absolute.relative_to(Path(dep.project_root).resolve()).as_posix()
    except ValueError:
        raise BriefError(f"{path} is not in the project ({dep.project_root})") from None
    if absolute.is_dir():
        raise BriefError(f"{path} is a directory: name one file")
    return rel


def _types(dep: Deployment, type_name: str | None, order: str | None) -> dict[str, str | None]:
    """The types to show, each with the field that ranks it: the declared ones, else the one named by hand."""
    if type_name is None:
        if order is not None:
            raise BriefError("--order ranks the type --type names: give both")
        declared = {prefix: etd.brief_order for prefix, etd in sorted(dep.etds.items()) if etd.in_brief}
        if not declared:
            raise BriefError(
                "no installed module says which of its types record a failure (`in_brief`): name one with --type <TYPE>"
            )
        return declared
    prefix = type_name.upper()
    etd = dep.etds.get(prefix)
    if etd is None:
        raise BriefError(f"no type `{type_name}` in this deployment (types: {', '.join(sorted(dep.etds))})")
    problem = order_problem(etd, order) if order is not None else None
    if problem:
        raise BriefError(f"{prefix}: {problem}")
    return {prefix: order if order is not None else etd.brief_order}


def order_problem(etd, name: str) -> str | None:
    """Why the field `name` cannot rank the entities of type `etd`, or None when it can."""
    fd = next((f for f in etd.fields if norm_field(f.name) == norm_field(name)), None)
    if fd is None:
        return f"`{name}` is not one of its fields"
    if fd.kind != "enum" or not fd.allowed_values:
        return f"`{name}` is a field of kind `{fd.kind}`, not an enum with values to rank by"
    return None


def _named(corpus: Corpus, types: dict[str, str | None]):
    """A function giving the entities of `types` a text names: by full ID, or by a short one only one entity has."""
    short: dict[str, str | None] = {}
    for prefix in types:
        for art in corpus.by_prefix.get(prefix, []):
            key = art.id.rsplit("-", 1)[0]
            short[key] = None if short.get(key, art.id) != art.id else art.id
    pattern = re.compile(
        rf"(?<![A-Za-z0-9-])((?:{'|'.join(map(re.escape, types))})-\d{{6}})(-[A-Za-z0-9]{{8}}(?![A-Za-z0-9]))?(?!\d)"
    )

    def find(text: str) -> set[str]:
        out = set()
        for m in pattern.finditer(text):
            # a signed ID this criterion does not hold is another project's, never its own by number
            found = m.group(0) if m.group(2) else short.get(m.group(1))
            if found in corpus.artifacts:
                out.add(found)
        return out

    return find


def _parents(dep: Deployment, corpus: Corpus, item_id: str) -> set[str]:
    """`item_id` and what its grounding is inherited from, transitively."""
    out, at = {item_id}, {item_id}
    for _ in range(_DEPTH):
        up: set[str] = set()
        for i in at:
            for art in corpus.artifacts.get(i, [])[:1]:
                etd = dep.etds.get(art.prefix)
                if etd is not None and etd.grounding == "inherited" and etd.grounding_field:
                    up |= set(ref_values(art.get(etd.grounding_field) or ""))
        at = up - out
        if not at:
            break
        out |= at
    return out


def _from_journal(dep: Deployment, corpus: Corpus, rel: str, find) -> tuple[dict[str, str], bool]:
    """Each entity the journal ties to the file, with the last entry's date; and whether the journal knows the file.
    A line that cannot be read is a BriefError: it may hold what the brief would leave out."""
    found: dict[str, str] = {}
    known = False
    for where, entry, _ in journal.read(dep):
        if entry is None:
            raise BriefError(f"the journal cannot be read at {where}: see `catalyst check`")
        if not any(
            # only a path that could be this file is worth reading as a legacy one
            str(f.get("path", "")).endswith(rel) and journal.normalise(dep, str(f["path"])) == rel
            for f in entry.get("files") or []
            if isinstance(f, dict)
        ):
            continue
        known = True
        targets = {p for t in entry.get("targets") or [] for p in _parents(dep, corpus, str(t))}
        intent = entry.get("intent") or []
        words = [intent] if isinstance(intent, str) else [str(i) for i in intent]
        day = str(entry.get("timestamp", ""))[:10]
        for i in find("\n".join([*targets, str(entry.get("artifact") or ""), *words])):
            found[i] = max(found.get(i, ""), day)
    return found, known


def _from_commits(dep: Deployment, rel: str, find) -> tuple[dict[str, str], bool]:
    """Each entity a commit that changed the file names, with the last commit's date; and whether git knows the file.
    A project outside git, or with no commit yet, has none; any other failure to read its history is a BriefError."""
    head = proc.git(dep.project_root, "rev-parse", "--verify", "-q", "HEAD")
    if head.returncode == 1 or "not a git repository" in head.stderr:
        return {}, False
    res = proc.git(dep.project_root, "log", "--follow", "--no-merges", "--format=%x01%cs%x02%B", "--", rel)
    if res.returncode:
        raise BriefError(f"git cannot read the history of {rel}: {res.stderr.strip()}")
    found: dict[str, str] = {}
    commits = res.stdout.split("\x01")[1:]
    for commit in commits:
        day, _, message = commit.partition("\x02")
        for i in find(message):
            found[i] = max(found.get(i, ""), day)
    return found, bool(commits)


def brief(
    dep: Deployment,
    corpus: Corpus,
    path: str,
    type_name: str | None = None,
    order: str | None = None,
    cwd: Path | None = None,
) -> dict:
    """The past failures of one file, the most serious first, then the most recent: every one, the display's cap left
    to `render`."""
    rel = _file(dep, path, cwd)
    types = _types(dep, type_name, order)
    find = _named(corpus, types)
    journaled, in_journal = _from_journal(dep, corpus, rel, find)
    committed, in_git = _from_commits(dep, rel, find)
    if not (in_journal or in_git or (dep.project_root / rel).is_file()):
        raise BriefError(f"no file {rel} in the project, now or in its history")
    rows = []
    for i in journaled.keys() | committed.keys():
        art = corpus.artifacts[i][0]
        by = types[art.prefix]
        value = (art.get(by) or "").strip("` *") if by else None
        fd = next((f for f in dep.etds[art.prefix].fields if by and norm_field(f.name) == norm_field(by)), None)
        values = fd.allowed_values if fd else []
        rank = values.index(value) if value in values else len(values)
        rows.append(
            (
                rank,
                {
                    "id": i,
                    "type": art.prefix,
                    "title": art.title,
                    "status": (art.get("Status") or "").strip("` *") or None,
                    "order": value or None,
                    "last": max(journaled.get(i, ""), committed.get(i, "")) or None,
                    "found_in": [w for w, where in (("journal", journaled), ("commit", committed)) if i in where],
                },
            )
        )
    rows.sort(key=lambda r: r[1]["id"])
    rows.sort(key=lambda r: r[1]["last"] or "", reverse=True)
    rows.sort(key=lambda r: r[0])
    return {"path": rel, "types": sorted(types), "failures": [r for _, r in rows]}


def render(found: dict, every: bool = False) -> str:
    """The brief as text: nothing when there is no failure, else at most `SHOWN` lines and how many more there are."""
    rows = found["failures"]
    if not rows:
        return ""
    shown = rows if every else rows[:SHOWN]
    lines = [f"{found['path']}: went wrong before"]
    for r in shown:
        facts = ", ".join(str(v) for v in (r["order"], r["status"], r["last"]) if v)
        lines.append(f"  {r['id']}  {r['title']}  ({facts})")
    if len(rows) > len(shown):
        lines.append(f"  {len(rows) - len(shown)} more: --all")
    return "\n".join(lines) + "\n"
