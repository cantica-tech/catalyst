"""ID allocation (Rules-of-Rules.md §3, §6, §11, §20; INV-26).

- Entity IDs: `<PREFIX>-NNNNNN-<userid>`, NNNNNN global within the type,
  in creation order, never reused — the next number is one above the highest
  ever seen for the prefix, in files, index rows and table rows alike.
- Rule IDs: `<doc prefix>-<DOMAIN>-NNNNNN-<userid>`, NNNNNN unique within
  the DOMAIN.
- userids: 8 characters drawn uniformly from [A-Za-z0-9] with a CSPRNG,
  redrawn from scratch if there is no uppercase letter or on any collision.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import string
import sys
from pathlib import Path

from catalyst import journal, lock
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment

USERID_ALPHABET = string.ascii_letters + string.digits
USERID_LENGTH = 8


class IdError(Exception):
    pass


def generate_userid(existing: set[str], rng=secrets.choice) -> str:
    while True:
        candidate = "".join(rng(USERID_ALPHABET) for _ in range(USERID_LENGTH))
        if any(c.isupper() for c in candidate) and candidate not in existing:
            return candidate


def resolve_signer(
    dep: Deployment,
    corpus: Corpus,
    as_user: str | None = None,
    command: str | None = None,
    also: tuple[str, ...] = (),
) -> dict:
    """The person signing this operation (CODE-OF-CONDUCT.md §2): the
    identity catalyst-users says is logged in, verified now
    (fw-IDENTITY-000002); `--as` names only that identity (with the tests'
    static backend, it chooses among the declared people). With `command`,
    their grants must allow it (fw-IDENTITY-000008, `permissions`)."""
    from catalyst import provider

    try:
        user = provider.signer(dep, as_user)
    except provider.ProviderError as exc:
        raise IdError(str(exc)) from None
    return provider.enrolled(dep, granted(dep, user, command, also))


def writable(dep: Deployment) -> None:
    """Refuse any change to a deployment whose format this catalyst only reads."""
    from catalyst import unrecorded

    legacy = unrecorded.legacy_message(dep)
    if legacy and unrecorded.released(dep):
        raise IdError(f"read-only: {legacy}")


def granted(dep: Deployment, user: dict, command: str | None, also: tuple[str, ...] = ()) -> dict:
    """`user`, once one of its roles grants `command` (D5); refused otherwise."""
    if command:
        from catalyst import permissions

        writable(dep)
        why = permissions.refusal(dep, user, command, also)
        if why and permissions.mode(dep) == "warn":
            print(f'catalyst: warning: {why} (role_check = "warn")', file=sys.stderr)
        elif why:
            raise IdError(why)
    return user


def _signer_userid(user: dict) -> str:
    userid = user.get("userid")
    if not userid:
        raise IdError(f"user '{user.get('name')}' has no userid — register one first (INV-26)")
    return str(userid)


def highest_number(dep: Deployment, corpus: Corpus, prefix: str) -> int:
    pattern = re.compile(rf"\b{re.escape(prefix)}-(\d{{3,6}})\b")
    numbers = [0]
    etd = dep.etds.get(prefix)
    folder = dep.folder(etd) if etd else None
    if folder is not None:
        for f in folder.rglob("*.md"):
            numbers += [int(n) for n in pattern.findall(f.name)]
            if etd.naming == "free-form" or f.name == f"{folder.name}.md":
                numbers += [int(n) for n in pattern.findall(f.read_text(encoding="utf-8", errors="ignore"))]
    numbers += [int(m.group(1)) for i in corpus.artifacts if (m := pattern.match(i))]
    # the journal remembers every ID ever touched, even if its file is gone
    for text in journal.texts(dep):
        numbers += [int(n) for n in pattern.findall(text)]
    return max(numbers)


def next_entity_id(
    dep: Deployment, corpus: Corpus, prefix: str, signer: dict, reserve: bool = False, peek: bool = False
) -> str:
    """The next ID of an entity type. With `reserve`, the number is handed
    out once under the working copy's ID lock, so parallel callers (several
    sub-agents in one session) never get the same one. With `peek`, the ID a
    reserve would hand out now, numbers already reserved counted; nothing is
    written and no lock is taken (REQ-000111)."""
    if prefix not in dep.etds:
        known = ", ".join(sorted(dep.etds))
        raise IdError(f"unknown entity type '{prefix}' (known: {known})")
    userid = _signer_userid(signer)
    if peek:
        return f"{prefix}-{_peek(dep, prefix, highest_number(dep, corpus, prefix)):06d}-{userid}"
    if not reserve:
        return f"{prefix}-{highest_number(dep, corpus, prefix) + 1:06d}-{userid}"
    with id_lock(dep):
        number = _reserve(dep, prefix, highest_number(dep, corpus, prefix))
    return f"{prefix}-{number:06d}-{userid}"


def highest_rule_number(dep: Deployment, corpus: Corpus, domain: str) -> int:
    """The highest rule number ever used in `domain`, under any document
    prefix: defined, indexed, cited anywhere in a rule document (a retired
    or removed rule keeps its number) or remembered by the journal."""
    pattern = re.compile(rf"^[a-z]+-{re.escape(domain)}-(\d{{3,6}})")
    ever = set(corpus.rules) | corpus.indexed_rules  # defined or merely indexed
    numbers = [0] + [int(m.group(1)) for r in ever if (m := pattern.match(r))]
    cited = re.compile(rf"(?<![A-Za-z0-9-])[a-z]+-{re.escape(domain)}-(\d{{3,6}})(?![0-9])")
    rules_dir = dep.root / "rules"
    texts = (
        [f for f in rules_dir.rglob("*.md") if "templates" not in f.relative_to(rules_dir).parts]
        if rules_dir.is_dir()
        else []
    )
    for text in [f.read_text(encoding="utf-8", errors="ignore") for f in texts] + journal.texts(dep):
        numbers += [int(n) for n in cited.findall(text)]
    return max(numbers)


def next_rule_id(
    dep: Deployment,
    corpus: Corpus,
    doc_prefix: str,
    domain: str,
    signer: dict,
    reserve: bool = False,
    peek: bool = False,
) -> str:
    """The next rule ID in `domain` (numbers are unique within the DOMAIN,
    never reused). `reserve` and `peek` as for next_entity_id."""
    meta = {"META"} | {m.namespace for m in dep.installed() if m.namespace}
    if domain not in corpus.domains and domain not in meta:
        raise IdError(f"domain '{domain}' is not registered in rules/domains/domains.md")
    userid = _signer_userid(signer)
    if peek:
        return f"{doc_prefix}-{domain}-{_peek(dep, f'rule:{domain}', highest_rule_number(dep, corpus, domain)):06d}-{userid}"
    if not reserve:
        return f"{doc_prefix}-{domain}-{highest_rule_number(dep, corpus, domain) + 1:06d}-{userid}"
    with id_lock(dep):
        number = _reserve(dep, f"rule:{domain}", highest_rule_number(dep, corpus, domain))
    return f"{doc_prefix}-{domain}-{number:06d}-{userid}"


# --- allocation across processes ---------------------------------------------
# Reservations sit beside the criterion's locks (catalyst.lock): in the working
# copy's git directory, never committed, never pushed.
def state_dir(dep: Deployment) -> Path:
    return lock.state_dir(dep.root)


def id_lock(dep: Deployment, wait: float = lock.WAIT, stale: float = lock.STALE):
    return lock.held(dep.root, "ids", wait=wait, stale=stale, error=IdError)


def _reserved(dep: Deployment) -> dict:
    """What has been handed out, per key (ids.json); empty when unreadable."""
    try:
        reserved = json.loads((state_dir(dep) / "ids.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return reserved if isinstance(reserved, dict) else {}


def _peek(dep: Deployment, key: str, highest_seen: int) -> int:
    """The number `_reserve` would hand out for `key` now; records nothing."""
    return max(highest_seen, int(_reserved(dep).get(key, 0) or 0)) + 1


def _reserve(dep: Deployment, key: str, highest_seen: int) -> int:
    """One above everything seen or already handed out for `key`; records it.
    Call with the ID lock held."""
    store = state_dir(dep) / "ids.json"
    reserved = _reserved(dep)
    number = max(highest_seen, int(reserved.get(key, 0) or 0)) + 1
    reserved[key] = number
    tmp = store.with_name(f"ids.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(reserved, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(store)
    return number
