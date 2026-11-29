"""A single-user criterion and its one person, the jōshi (fw-IDENTITY-000016, ADR-000050, REQ-000128).

A deployment is single-user when `IAM/identity.json` names the provider `jōshi`:

    {"provider": "jōshi", "mode": "duke" | "duchess" | "jōshi",
     "signer": {"iss", "sub", "userid", "username", "name"},
     "binding": {"os_user", "os_uid", "machine"},
     "since": "<UTC time the criterion became single-user>",
     "previous": {<the multi-user pointer it replaced, when there was one>}}

`duke` and `duchess` are titles for the same mode: each is a proxy for the role `jōshi`, with the same rights. The
jōshi is verified by the operating system, never by catalyst-users: the signer is the local account running catalyst,
only when it is the account and machine `binding` names (the OS username, its uid where the system has one, and a hash
of the machine's id, never the id itself). The jōshi holds every grant (`cmd:*`), the reconciliation level `full` and
the role `jōshi`. While the criterion is single-user only the jōshi signs (`problems`), and the jōshi's own approvals
and acceptances count, marked `single_user_assent` (law L4's single-user exception, `ASSENT`).

Moving between the modes: `single` (multi-user to single-user: the verified signer running it, an admin, becomes the
jōshi and keeps their userid), `multi` (single-user to catalyst-users: the jōshi, logged in to the provider, keeps
their userid through a ledger line that `succeeds` theirs) and `rebind` (the binding moves to this account and
machine). Each is journaled.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from catalyst.deployment import Deployment

PROVIDER = "jōshi"
SPELLINGS = ("jōshi", "joshi")  # how the provider may be written; the pointer always says `jōshi`
MODES = ("duke", "duchess", "jōshi")
ROLE = "jōshi"
GRANTS = ("cmd:*", "reconcile:full")
ISSUER = "urn:catalyst:jōshi"  # the issuer of a jōshi who never signed through a provider
ASSENT = "single_user_assent"  # the journal field of an approval or acceptance law L4 lets the jōshi give alone
SIGNER_KEYS = ("iss", "sub", "userid", "username")


class JoshiError(Exception):
    pass


# --- the mode and the pointer --------------------------------------------------------------
def mode_of(name: str | None) -> str:
    """The mode `name` names (`duke`, `duchess`, `jōshi`; `joshi` is `jōshi`): JoshiError for anything else."""
    wanted = (name or "jōshi").strip().lower()
    if wanted == "joshi":
        wanted = "jōshi"
    if wanted not in MODES:
        raise JoshiError(f"unknown single-user mode {name!r}: one of duke, duchess, jōshi")
    return wanted


def is_single(doc: dict[str, Any] | None) -> bool:
    """Whether the pointer `doc` makes the deployment single-user."""
    return isinstance(doc, dict) and str(doc.get("provider") or "").strip().lower() in SPELLINGS


def pointer_of(dep: Deployment) -> dict[str, Any] | None:
    from catalyst import provider

    return provider.pointer(dep)


def active(dep: Deployment) -> bool:
    """Whether `dep` is single-user now."""
    return is_single(pointer_of(dep))


def pointer_problems(doc: dict[str, Any]) -> list[str]:
    """What is wrong with a single-user pointer's shape (never whether this machine is the bound one: a CI runner
    checks the criterion on another machine)."""
    found = []
    if str(doc.get("provider")) != PROVIDER:
        found.append(f"the single-user provider is spelled `{PROVIDER}`, not {doc.get('provider')!r}")
    try:
        mode_of(doc.get("mode"))
    except JoshiError as exc:
        found.append(str(exc))
    signer = doc.get("signer")
    if not isinstance(signer, dict) or not all(signer.get(k) for k in SIGNER_KEYS):
        found.append(f"`signer` must name the jōshi's {', '.join(SIGNER_KEYS)}")
    binding = doc.get("binding")
    if not isinstance(binding, dict) or not binding.get("os_user") or not binding.get("machine"):
        found.append("`binding` must name the local account (`os_user`) and the machine it is tied to")
    if not doc.get("since"):
        found.append("`since` must say when the criterion became single-user")
    return found


# --- the local account and the machine -----------------------------------------------------
def local_account() -> dict[str, Any]:
    """The OS account running catalyst: its username, its uid where the system has one, and its full name."""
    try:
        import pwd

        entry = pwd.getpwuid(os.getuid())
        name = (entry.pw_gecos or "").split(",")[0].strip()
        return {"os_user": entry.pw_name, "os_uid": entry.pw_uid, "name": name or entry.pw_name}
    except (ImportError, KeyError, AttributeError):  # Windows has neither pwd nor uids
        user = getpass.getuser()
        return {"os_user": user, "os_uid": None, "name": user}


def machine_id() -> str:
    """This machine's own id: macOS's `IOPlatformUUID`, Linux's `/etc/machine-id`, Windows's `MachineGuid`."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, check=False
            ).stdout
        except OSError:
            out = ""
        found = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
        if found:
            return found.group(1)
    elif sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            )
            return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        except OSError:
            pass
    else:
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                text = Path(path).read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if text:
                return text
    raise JoshiError("this machine's id cannot be read: a single-user criterion is tied to a machine it can name")


def machine_hash(raw: str | None = None) -> str:
    """The machine as the pointer names it: a hash of its id, never the id."""
    return hashlib.sha256(f"catalyst jōshi machine\n{raw or machine_id()}".encode()).hexdigest()[:32]


def binding_now() -> dict[str, Any]:
    """The binding of the account and machine running catalyst now."""
    account = local_account()
    return {"os_user": account["os_user"], "os_uid": account["os_uid"], "machine": machine_hash()}


def mismatch(binding: dict[str, Any], now: dict[str, Any] | None = None) -> list[str]:
    """How the account and machine running catalyst differ from `binding`: empty when they are the bound ones."""
    now = now or binding_now()
    out = []
    if str(now.get("os_user")) != str(binding.get("os_user")):
        out.append(f"the account is {now.get('os_user')}, not {binding.get('os_user')}")
    elif binding.get("os_uid") is not None and now.get("os_uid") != binding.get("os_uid"):
        out.append(f"the account's uid is {now.get('os_uid')}, not {binding.get('os_uid')}")
    if str(now.get("machine")) != str(binding.get("machine")):
        out.append("this is another machine")
    return out


def describe(binding: dict[str, Any]) -> str:
    return f"{binding.get('os_user')} on machine {str(binding.get('machine'))[:12]}"


# --- the signer ------------------------------------------------------------------------------
def whoami(signer: dict[str, Any]):
    """The jōshi as catalyst-users' identity shape: the role `jōshi`, every grant."""
    from catalyst.identity.provider import Whoami

    return Whoami(
        str(signer["iss"]),
        str(signer["sub"]),
        str(signer["username"]),
        str(signer.get("name") or signer["username"]),
        roles=(ROLE,),
        grants=GRANTS,
    )


def verify(doc: dict[str, Any], as_user: str | None = None):
    """The jōshi, verified by the operating system now: refused on another account or machine, and for an `--as`
    naming anyone else."""
    found = pointer_problems(doc)
    if found:
        raise JoshiError(f"IAM/identity.json: {found[0]}")
    binding, signer = doc["binding"], doc["signer"]
    differs = mismatch(binding)
    if differs:
        raise JoshiError(
            f"this single-user criterion's jōshi is {describe(binding)}, and {'; '.join(differs)}: nothing is "
            "signed here (`catalyst identity rebind` moves the binding to this account and machine)"
        )
    if as_user:
        wanted = as_user.strip().lower()
        names = {str(signer.get(k, "")).lower() for k in ("username", "name", "userid", "sub")}
        names.add(str(binding.get("os_user", "")).lower())
        if wanted not in names:
            raise JoshiError(
                f"--as {as_user}: this criterion is single-user, and only its jōshi {signer['username']} signs"
            )
    return whoami(signer)


def new_signer(account: dict[str, Any] | None = None) -> dict[str, Any]:
    """A jōshi who never signed through a provider: a fresh subject under catalyst's own issuer (its userid is
    given when its ledger line is written)."""
    account = account or local_account()
    return {"iss": ISSUER, "sub": str(uuid.uuid4()), "username": account["os_user"], "name": account["name"]}


def pointer_for(mode: str, signer: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """The single-user pointer for `signer` (with its userid), bound to this account and machine."""
    doc: dict[str, Any] = {
        "provider": PROVIDER,
        "mode": mode_of(mode),
        "signer": {k: signer[k] for k in ("iss", "sub", "userid", "username", "name") if signer.get(k)},
        "binding": binding_now(),
        "since": _now(),
    }
    if previous:
        doc["previous"] = previous
    return doc


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_pointer(dep: Deployment, doc: dict[str, Any]) -> Path:
    from catalyst import provider

    path = dep.root / provider.POINTER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _journal(dep: Deployment, actor: str, artifact: str, intent: list[str], files: list[Path]) -> None:
    from catalyst import journal

    journal.append(
        dep,
        journal.AppendRequest(
            command="catalyst identity",
            action="update",
            artifact=artifact,
            targets=["fw-IDENTITY-000016-yCNjAMXO"],
            intent=intent,
            files=[str(f) for f in files],
            actor=actor,
            tier="chore",
        ),
    )


def _append_line(dep: Deployment, entry: dict[str, Any]) -> Path:
    from catalyst import provider

    path = dep.root / provider.SIGNERS
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    with path.open("a", encoding="utf-8") as fh:
        if text and not text.endswith("\n"):
            fh.write("\n")
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


def _fresh_line(dep: Deployment, signer: dict[str, Any]) -> dict[str, Any]:
    """A ledger line for a jōshi who never signed: a new userid, a username no one else holds."""
    from catalyst import provider
    from catalyst.corpus import local_users
    from catalyst.ids import generate_userid

    entries, people = provider.ledger(dep.root), local_users(dep.root)
    userid = generate_userid({str(u.get("userid")) for u in people} | {str(e["userid"]) for e in entries})
    taken = {str(e["username"]).lower() for e in entries} | {str(u.get("git_username", "")).lower() for u in people}
    username = signer["username"] if signer["username"].lower() not in taken else f"{signer['username']}-{userid}"
    return {
        "userid": userid,
        "iss": signer["iss"],
        "sub": signer["sub"],
        "username": username,
        "name": signer["name"],
        "first_signed": datetime.now(UTC).date().isoformat(),
    }


# --- moving between the modes ----------------------------------------------------------------
def single(dep: Deployment, mode: str, as_user: str | None = None, intent: list[str] | None = None) -> dict:
    """Make `dep` single-user (or change the title of a single-user one). From multi-user, the verified signer
    running it, who must hold `cmd:*` there, becomes the jōshi and keeps their userid; earlier signers stay in the
    ledger as history. From no pointer at all, the local account becomes the jōshi, with a new ledger line."""
    from catalyst import permissions, provider
    from catalyst.corpus import load_corpus
    from catalyst.ids import IdError, resolve_signer

    mode = mode_of(mode)
    doc = pointer_of(dep)
    if doc is not None and is_single(doc):
        verify(doc, as_user)
        if doc.get("mode") == mode:
            return {"pointer": doc, "changed": False, "jōshi": doc["signer"]}
        new = {**doc, "mode": mode}
        path = _write_pointer(dep, new)
        _journal(
            dep,
            doc["signer"]["username"],
            f"single-user mode {mode}",
            [
                *(intent or []),
                f"the jōshi is now called {mode} (was {doc.get('mode')}): the same role, the same rights",
            ],
            [path],
        )
        return {"pointer": new, "changed": True, "jōshi": new["signer"]}
    files: list[Path] = []
    if doc is None:
        line = _fresh_line(dep, new_signer())
        files.append(_append_line(dep, line))
        signer = line
    else:
        try:
            user = resolve_signer(dep, load_corpus(dep), as_user, "identity")
        except IdError as exc:
            raise JoshiError(str(exc)) from None
        if not permissions.is_admin(user):
            raise JoshiError(
                f"{user.get('git_username')} does not hold every grant here (`cmd:*`): only an admin makes the "
                "criterion single-user"
            )
        signer = {
            "iss": user["iss"],
            "sub": user["sub"],
            "userid": user["userid"],
            "username": user["git_username"],
            "name": user.get("name") or user["git_username"],
        }
    previous = {k: v for k, v in doc.items() if k != "previous"} if doc else None
    new = pointer_for(mode, signer, previous)
    files.insert(0, _write_pointer(dep, new))
    others = sorted({str(e["username"]) for e in provider.ledger(dep.root) if e["userid"] != signer["userid"]})
    said = f"; {', '.join(others)} stay in the ledger as history and sign no more" if others else ""
    _journal(
        dep,
        signer["username"],
        f"single-user mode {mode}",
        [
            *(intent or []),
            f"the criterion becomes single-user ({mode}): {signer['username']} (userid {signer['userid']}) is its "
            f"jōshi, tied to {describe(new['binding'])}{said}",
        ],
        files,
    )
    return {"pointer": new, "changed": True, "jōshi": signer, "history": others}


def multi(
    dep: Deployment,
    issuer: str | None = None,
    provider_name: str = "keycloak",
    client: str | None = None,
    catalyst_client: str | None = None,
    intent: list[str] | None = None,
    transport: Any = None,
) -> dict:
    """Move a single-user criterion to catalyst-users: the jōshi, verified here and logged in to the provider, keeps
    their userid. Their provider identity is either the ledger line the jōshi already is (a criterion that was
    multi-user before), or a new line with the jōshi's userid that `succeeds` the jōshi's line. Without `issuer`, the
    pointer the criterion had before it became single-user is restored."""
    from catalyst import provider
    from catalyst.identity.provider import pointer_problems as users_problems

    doc = pointer_of(dep)
    if doc is None or not is_single(doc):
        raise JoshiError("this criterion is already multi-user (`catalyst identity configure` changes its provider)")
    joshi = doc["signer"]
    verify(doc)
    if issuer:
        new: dict[str, Any] = {"provider": provider_name, "issuer": issuer.rstrip("/")}
        if client:
            new["client"] = client
        if catalyst_client:
            new["catalyst_client"] = catalyst_client
    elif doc.get("previous"):
        new = dict(doc["previous"])
    else:
        raise JoshiError("no multi-user pointer to restore: give the provider's issuer (`--issuer <url>`)")
    found = users_problems(provider.normalised(new)) if new.get("provider") != "static" else []
    if found:
        raise JoshiError(f"the multi-user pointer: {found[0]}")
    try:
        who = provider.verify(provider.normalised(new), transport=transport)
    except provider.ProviderError as exc:
        raise JoshiError(
            f"{exc}; log in to the provider first, as the jōshi's own account "
            f"(`catalyst identity login --issuer {provider.issuer_of(new)}`)"
        ) from None
    entries = provider.ledger(dep.root)
    theirs = provider.find(entries, who.issuer, who.subject)
    files: list[Path] = []
    if theirs is not None:
        if str(theirs["userid"]) != str(joshi["userid"]):
            raise JoshiError(
                f"{who.username} already signs here as userid {theirs['userid']}, not as the jōshi "
                f"({joshi['userid']}): log in to the provider as the jōshi's own account"
            )
    else:
        taken = {str(e["username"]).lower() for e in entries if str(e["userid"]) != str(joshi["userid"])}
        username = who.username if who.username.lower() not in taken else f"{who.username}-{joshi['userid']}"
        line = {
            "userid": str(joshi["userid"]),
            "iss": who.issuer,
            "sub": who.subject,
            "username": username,
            "name": who.name,
            "first_signed": datetime.now(UTC).date().isoformat(),
            "succeeds": {"iss": joshi["iss"], "sub": joshi["sub"]},
        }
        files.append(_append_line(dep, line))
    files.insert(0, _write_pointer(dep, new))
    _journal(
        dep,
        joshi["username"],
        "multi-user",
        [
            *(intent or []),
            f"the criterion becomes multi-user through {provider.issuer_of(new) or new.get('provider')}: the jōshi "
            f"{joshi['username']} signs as {who.username} there and keeps userid {joshi['userid']}",
        ],
        files,
    )
    return {"pointer": new, "jōshi": joshi, "as": who.username, "project": (dep.pointer or {}).get("project_name")}


def rebind(dep: Deployment, new_account: bool = False, intent: list[str] | None = None) -> dict:
    """Move the jōshi's binding to the account and machine running catalyst now, journaled with both. Another OS
    username needs `new_account`: the jōshi is tied to an account, and changing it is said outright."""
    doc = pointer_of(dep)
    if doc is None or not is_single(doc):
        raise JoshiError("this criterion is multi-user: there is no jōshi to rebind")
    found = pointer_problems(doc)
    if found:
        raise JoshiError(f"IAM/identity.json: {found[0]}")
    old, now = doc["binding"], binding_now()
    if not mismatch(old, now):
        return {"pointer": doc, "changed": False, "binding": old}
    if str(now["os_user"]) != str(old.get("os_user")) and not new_account:
        raise JoshiError(
            f"the jōshi is the account {old.get('os_user')}, and this is {now['os_user']}: pass --new-account to tie "
            "the criterion to this account instead"
        )
    new = {**doc, "binding": now}
    path = _write_pointer(dep, new)
    _journal(
        dep,
        doc["signer"]["username"],
        "single-user binding",
        [
            *(intent or []),
            f"the jōshi {doc['signer']['username']} moves from {describe(old)} to {describe(now)}",
        ],
        [path],
    )
    return {"pointer": new, "changed": True, "binding": now, "was": old}


# --- what `check` says ------------------------------------------------------------------------
def _when(stamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def problems(dep: Deployment) -> list[str]:
    """In a single-user criterion: the jōshi's userid missing from the ledger, and anyone else who signed after it
    became single-user — a journal entry, or a ledger line first signed after that day."""
    from catalyst import journal, provider

    doc = pointer_of(dep)
    if not is_single(doc) or pointer_problems(doc):
        return []
    joshi = doc["signer"]
    entries = provider.ledger(dep.root)
    mine = [e for e in entries if str(e["userid"]) == str(joshi["userid"])]
    out = []
    if not mine:
        out.append(f"the jōshi's userid {joshi['userid']} has no line in {provider.SIGNERS.as_posix()}")
    names = {str(joshi["username"]).lower()} | {str(e["username"]).lower() for e in mine}
    since = _when(doc["since"])
    if since is None:
        return [*out, f"`since` is not a time: {doc['since']!r}"]
    for where, entry, _ in journal.read(dep):
        if not entry or entry.get("via") == "server":
            continue
        at = _when(str(entry.get("timestamp") or ""))
        actor = str(entry.get("actor") or "")
        if at is not None and at >= since and actor.lower() not in names:  # `since` has 1 s resolution
            out.append(f"{where}: {actor} signed after the criterion became single-user (only the jōshi signs)")
    day = since.date().isoformat()
    for e in entries:
        if str(e["userid"]) != str(joshi["userid"]) and str(e.get("first_signed") or "") > day:
            out.append(
                f"{provider.SIGNERS.as_posix()}: {e['username']} joined the ledger after the criterion became "
                "single-user"
            )
    return out


def assent(dep: Deployment, signer: dict[str, Any]) -> bool:
    """Whether `signer` gives the single-user assent: `dep` is single-user and `signer` is its jōshi (law L4's
    single-user exception: their own approval or acceptance counts)."""
    doc = pointer_of(dep)
    if not is_single(doc):
        return False
    joshi = doc.get("signer") or {}
    return str(signer.get("userid") or "") == str(joshi.get("userid") or "-")
