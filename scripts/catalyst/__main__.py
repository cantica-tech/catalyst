"""`catalyst` command line. Every subcommand works on the deployment found at
or above the current directory (or `--project`), prints human-readable
output, or JSON with `--json`, and exits non-zero on failure."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import project_file
from catalyst import proc, version_string
from catalyst.analysis import AnalysisError
from catalyst.criterion import CriterionError
from catalyst.deployment import DeploymentNotFound, OldLayout, WorkingCopyMissing, load, logical_cwd
from catalyst.ids import IdError
from catalyst.journal import JournalError, check_tier as journal_check_tier
from catalyst.store import ShareError

# Exit codes (CLI.md "Exit codes", fw-STRUCTURE-000025): 0 success, 1 failure, then these.
EXIT_USAGE = 2  # a usage error: argparse's, or an argument a command refuses itself (and a blocking `hook stop`)
EXIT_NO_DEPLOYMENT = 4  # no deployment at or above the directory, its criterion unreachable, or no working copy


def open_deployment(args):
    if getattr(args, "working_copy", None):
        from catalyst.deployment import load_working_copy

        return load_working_copy(args.working_copy)
    return load(args.project)


def cmd_validate(args) -> int:
    from catalyst.corpus import load_corpus
    from catalyst.validate import ERROR, validate

    dep = open_deployment(args)
    findings = validate(dep, load_corpus(dep))
    errors = [f for f in findings if f.level == ERROR]
    failing = findings if args.strict else errors
    if args.json:
        json.dump({"ok": not failing, "findings": [f.as_dict() for f in findings]}, sys.stdout, indent=2)
        print()
    else:
        for f in findings:
            print(f)
        warnings = len(findings) - len(errors)
        verdict = "FAILED" if failing else "passed"
        print(
            f"catalyst validate {verdict}: {len(errors)} error(s), {warnings} warning(s)"
            + (" (strict)" if args.strict else "")
        )
    return 1 if failing else 0


def cmd_id(args) -> int:
    from catalyst.corpus import load_corpus
    from catalyst.ids import next_entity_id, next_rule_id, resolve_signer

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    signer = resolve_signer(dep, corpus, args.as_user, _verb_command(dep, "id"))
    # reserved under the ID lock: parallel callers never get the same ID; --peek reserves nothing (REQ-000111)
    peek = bool(getattr(args, "peek", False))
    if args.id_command == "next":
        if args.count < 1:
            print("catalyst: --count must be at least 1", file=sys.stderr)
            return EXIT_USAGE
        if peek and args.count != 1:
            print("catalyst: --peek shows one ID (--count reserves a batch)", file=sys.stderr)
            return EXIT_USAGE
        # consecutive IDs, each reserved: a batch of rows, never guessed
        found = [
            next_entity_id(dep, corpus, args.prefix, signer, reserve=not peek, peek=peek) for _ in range(args.count)
        ]
    else:
        found = [next_rule_id(dep, corpus, args.doc_prefix, args.domain, signer, reserve=not peek, peek=peek)]
    if args.json:
        print(json.dumps({"ids": found, "reserved": not peek}, indent=2))
    else:
        for item in found:
            print(f"{item}  (not reserved)" if peek else item)
    return 0


def cmd_userid(args) -> int:
    from catalyst.corpus import load_corpus
    from catalyst.ids import generate_userid

    dep = open_deployment(args)
    existing = {str(u["userid"]) for u in load_corpus(dep).users if u.get("userid")}
    print(generate_userid(existing))
    return 0


def cmd_identity(args) -> int:
    """`catalyst identity` (design 29): the deployment's pointer to catalyst-users, and this person's login."""
    from catalyst import journal, provider

    sub = args.identity_command
    if sub == "start":
        return _identity_start(args)
    if sub == "stop":
        return _identity_stop(args)
    if sub == "status":  # every start of catalyst-users is logged, one made by hand too (fw-IDENTITY-000018)
        from catalyst import services

        services.record_observed()
    if sub in ("login", "logout", "whoami", "status") and getattr(args, "issuer", None):  # e.g. ahead of `init`
        doc = {"provider": "keycloak", "issuer": args.issuer.rstrip("/")}
        if args.client:
            doc["client"] = args.client
        return _identity_session(args, sub, doc, None)
    dep = open_deployment(args)
    if sub in ("single", "multi", "rebind"):
        return _identity_mode(args, sub, dep)
    from catalyst import joshi

    if joshi.active(dep) and sub in ("configure", "link"):
        print(
            "catalyst: this criterion is single-user (fw-IDENTITY-000016): `catalyst identity multi --issuer <url>` "
            "moves it to catalyst-users",
            file=sys.stderr,
        )
        return 1
    if sub == "link":
        try:
            entry = provider.link(dep, args.user, args.as_user)
        except provider.ProviderError as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        print(f"{entry['username']} signs with userid {entry['userid']}")
        return 0
    if sub == "configure":
        from catalyst.identity.provider import pointer_problems

        doc = {"provider": args.provider, "issuer": (args.issuer or "").rstrip("/")}
        if args.client:
            doc["client"] = args.client
        if args.catalyst_client:
            doc["catalyst_client"] = args.catalyst_client
        doc = {k: v for k, v in doc.items() if v}
        found = [p for p in pointer_problems(doc) if args.provider != "static"]
        if found:
            raise SystemExit(f"catalyst: {found[0]}")
        try:  # signed by the identity the new pointer authenticates (the first time) or the current one
            path = dep.root / provider.POINTER
            existed = path.is_file()
            old = path.read_text(encoding="utf-8") if existed else None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            try:
                from catalyst.corpus import load_corpus
                from catalyst.ids import resolve_signer

                if args.link:  # before the first signature, which would draw a new userid (migration 0.106.0)
                    try:
                        provider.link(dep, args.link, args.as_user)
                    except provider.ProviderError as exc:
                        raise IdError(str(exc)) from None
                signer = resolve_signer(dep, load_corpus(dep), args.as_user, "identity")
            except IdError:
                if old is None:
                    path.unlink()
                else:
                    path.write_text(old, encoding="utf-8")
                raise
        except IdError as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        journal.append(
            dep,
            journal.AppendRequest(
                command="catalyst identity",
                action="update" if existed else "create",
                artifact="identity pointer",
                targets=[],
                intent=args.intent
                or [f"People are reached through catalyst-users ({args.provider}, {doc.get('issuer', '')})"],
                files=[str(path)],
                actor=str(signer.get("git_username") or signer.get("name")),
                tier="chore",
            ),
        )
        print(f"identity: {args.provider}" + (f" ({doc['issuer']})" if doc.get("issuer") else ""))
        return 0
    doc = provider.pointer(dep)
    if doc is None:
        print(
            f"catalyst: {provider.POINTER.as_posix()} is missing: `catalyst identity configure --issuer <url>`",
            file=sys.stderr,
        )
        return 1
    if joshi.is_single(doc):
        return _joshi_session(args, sub, doc, dep)
    return _identity_session(args, sub, doc, dep)


def _identity_mode(args, sub: str, dep) -> int:
    """`identity single|multi|rebind` (fw-IDENTITY-000016): move the criterion between single-user and multi-user,
    or move the jōshi's binding to this account and machine; each journaled."""
    from catalyst import joshi

    try:
        if sub == "single":
            done = joshi.single(dep, args.mode, args.as_user, args.intent)
            j = done["jōshi"]
            if not done["changed"]:
                print(f"already single-user ({done['pointer']['mode']}): the jōshi is {j['username']}")
                return 0
            print(
                f"single-user ({done['pointer']['mode']}): {j['username']} (userid {j['userid']}) is the jōshi, tied "
                f"to {joshi.describe(done['pointer']['binding'])}"
            )
            if done.get("history"):
                print(f"kept as history, signing no more: {', '.join(done['history'])}")
            return 0
        if sub == "multi":
            done = joshi.multi(dep, args.issuer, args.provider, args.client, args.catalyst_client, args.intent)
            print(
                f"multi-user: the jōshi {done['jōshi']['username']} signs as {done['as']} and keeps userid "
                f"{done['jōshi']['userid']}"
            )
            print(
                "Next, in catalyst-users: make them this criterion's admin "
                f"(`catalyst-users criteria add {done['project']} --admin {done['as']}`) and provision the roles "
                "(`catalyst role document`); grants now come from the provider."
            )
            return 0
        done = joshi.rebind(dep, args.new_account, args.intent)
        if not done["changed"]:
            print(f"the jōshi is already bound here: {joshi.describe(done['binding'])}")
            return 0
        print(f"the jōshi moved from {joshi.describe(done['was'])} to {joshi.describe(done['binding'])}")
        return 0
    except joshi.JoshiError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1


def _joshi_session(args, sub: str, doc: dict, dep) -> int:
    """login, logout, status and whoami in a single-user criterion: there is no login; the jōshi is the local
    account and machine the pointer binds (fw-IDENTITY-000016)."""
    from catalyst import joshi, provider

    binding = doc.get("binding") or {}
    if sub in ("login", "logout"):
        print(
            f"this criterion is single-user ({doc.get('mode')}): there is no login; its jōshi is "
            f"{joshi.describe(binding)}, verified by the operating system"
        )
        return 1 if sub == "login" else 0
    try:
        differs = joshi.mismatch(binding)
    except joshi.JoshiError as exc:
        differs = [str(exc)]
    if sub == "status":
        out = {
            "provider": joshi.PROVIDER,
            "mode": doc.get("mode"),
            "jōshi": (doc.get("signer") or {}).get("username"),
            "bound_to": joshi.describe(binding),
            "here": not differs,
            "since": doc.get("since"),
        }
        if differs:
            out["differs"] = differs
        if args.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            said = "this account and machine" if not differs else f"not here: {'; '.join(differs)}"
            print(
                f"single-user ({out['mode']}); jōshi: {out['jōshi']}; bound to {out['bound_to']} ({said}); "
                f"since {out['since']}"
            )
        return 0
    try:
        user = provider.signer(dep, getattr(args, "as_user", None))
    except provider.ProviderError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    out = {
        "username": user["git_username"],
        "name": user["name"],
        "userid": user.get("userid") or None,
        "mode": doc.get("mode"),
        "roles": list(user.get("roles") or []),
        "grants": list(user.get("grants") or []),
        "reconciliation": user.get("reconciliation") or "none",
        "administers": list(user.get("administers") or []),
        "bound_to": joshi.describe(binding),
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        for key, value in out.items():
            print(f"{key}: {', '.join(value) if isinstance(value, list) else value}")
    return 0


def _login_credentials(args) -> tuple[str, str]:
    """`identity login --password`'s username and password (catalyst-users' id-AUTH-000007): the password from
    `--password-command` (its first line), else one line of standard input when it is not a terminal, else asked
    without echo; never an argument, never shown."""
    import getpass

    from catalyst.identity.errors import CatalystUsersError
    from catalyst.identity.provider import secret_from_command

    username = (args.username or "").strip()
    if not username:
        if not sys.stdin.isatty():
            raise CatalystUsersError("login --password needs --username when standard input is not a terminal")
        username = input("Username: ").strip()
    if args.password_command:
        password = secret_from_command(args.password_command, "the password command")
    elif not sys.stdin.isatty():
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password: ")
    if not username or not password:
        raise CatalystUsersError("login --password needs a username and a password")
    return username, password


def _verified_status(doc: dict, state: str) -> dict[str, str]:
    """`identity status`'s network check (BUG-000059 follow-up): when tokens are stored, ask the provider who the
    stored login belongs to, through the person's own session only. Never the system account: a lapsed session
    must read as `no`, not as a verified system account. Unreachable provider -> `unreachable`, so the offline
    `session` stands."""
    from catalyst import provider
    from catalyst.identity.errors import (
        CatalystUsersError,
        NotLoggedInError,
        OIDCError,
        ProviderUnavailableError,
    )

    if state == provider.NONE:
        return {"verified": "not_checked"}
    try:
        who = provider.facade(doc).whoami()
    except ProviderUnavailableError:
        return {"verified": "unreachable"}
    except (NotLoggedInError, OIDCError):
        return {"verified": "no"}
    except (CatalystUsersError, provider.ProviderError):
        return {"verified": "unreachable"}  # the backend could not be built or the answer was not understood
    return {"verified": "yes", "username": who.username}


def _identity_start(args) -> int:
    """`catalyst identity start` (fw-IDENTITY-000018): start catalyst-users from its checkout and log the run, or,
    with --last, print the latest logged run, a start or a stop."""
    from catalyst import services

    if args.last:
        services.record_observed()
        last = services.last_run()
        if last is None:
            print(f"catalyst: no catalyst-users start is logged in {services.log_path()}", file=sys.stderr)
            return 1
        command = " ".join(last["command"]) if last.get("command") else "(started outside catalyst: not seen)"
        print(f"{last.get('at')}  {last.get('how')}  in {last.get('cwd')}: {command}")
        return 0
    issuer = args.issuer
    if not issuer:  # the deployment's provider when run inside one, else what catalyst-users' compose serves
        try:
            from catalyst import provider

            doc = provider.pointer(open_deployment(args)) or {}
            issuer = provider.issuer_of(doc) if doc.get("provider") == "keycloak" else None
        except (Exception, SystemExit):
            issuer = None
    try:
        entry = services.start(args.dir, issuer or services.DEFAULT_ISSUER, args.wait)
    except services.ServiceError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    command = " ".join(entry["command"])
    if entry["exit"] is None:  # Docker does not answer: the command was not run
        print(f"catalyst: {entry['error']}", file=sys.stderr)
        print(f"logged in {services.log_path()}", file=sys.stderr)
        return 1
    if entry["exit"] != 0:
        print(
            f"catalyst: `{command}` in {entry['cwd']} failed ({entry['exit']}): {entry.get('error', '')}",
            file=sys.stderr,
        )
        print(f"logged in {services.log_path()}", file=sys.stderr)
        return 1
    if entry["ready"] is False:
        print(
            f"catalyst: catalyst-users started but {issuer or services.DEFAULT_ISSUER} did not answer within "
            f"{args.wait:g}s; logged in {services.log_path()}",
            file=sys.stderr,
        )
        return 1
    state = "ready" if entry["ready"] else "started (not waited for)"
    print(f"catalyst-users {state}: `{command}` in {entry['cwd']}; logged in {services.log_path()}")
    return 0


def _identity_stop(args) -> int:
    """`catalyst identity stop` (fw-IDENTITY-000018, REQ-000137): stop catalyst-users in its checkout (`--dir`, else
    the last logged run's) with `docker compose stop`, and log the run. Exit 0 once stopped, 1 otherwise."""
    from catalyst import services

    try:
        entry = services.stop(args.dir)
    except services.ServiceError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    command = " ".join(entry["command"])
    if entry["exit"] != 0:
        print(
            f"catalyst: `{command}` in {entry['cwd']} failed ({entry['exit']}): {entry.get('error', '')}",
            file=sys.stderr,
        )
        print(f"logged in {services.log_path()}", file=sys.stderr)
        return 1
    print(f"catalyst-users stopped: `{command}` in {entry['cwd']}; logged in {services.log_path()}")
    return 0


def _identity_session(args, sub: str, doc: dict, dep) -> int:
    """login, logout, status and whoami against `doc`; with `dep`, whoami is the deployment's signer."""
    from catalyst import provider
    from catalyst.identity.errors import CatalystUsersError

    doc = provider.normalised(doc)

    try:
        backend = provider.facade(doc)
    except provider.ProviderError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    try:
        if sub == "login":

            def show(code) -> None:
                print(f"Open {code.verification_uri_complete or code.verification_uri}")
                print(f"and confirm the code {code.user_code}. Waiting…", flush=True)

            if getattr(args, "password", False):  # read before the snapshot goes: a refused input changes nothing
                username, password = _login_credentials(args)
                provider.discard_snapshot(doc)  # a new login: whoever it is, their snapshot is new (fw-IDENTITY-000009)
                backend.login_password(username, password)
            else:
                provider.discard_snapshot(doc)
                backend.login(show)
            sub = "whoami"
        if sub == "logout":
            warning = backend.logout()
            provider.discard_snapshot(doc)
            if warning:
                print(f"catalyst: warning: {warning}", file=sys.stderr)
            print(f"logged out of {provider.issuer_of(doc)}")
            return 0
        if sub == "status":
            state = provider.session_state(doc)
            out = {
                "provider": str(doc.get("provider")),
                "issuer": provider.issuer_of(doc),
                "logged_in": provider.logged_in(doc),
                "session": state,  # from the stored tokens' expiry, no network (BUG-000059); `verified` after it
            }
            out.update(_verified_status(doc, state))
            if args.json:
                print(json.dumps(out))
            else:
                said = {
                    provider.ACTIVE: "active",
                    provider.REFRESHABLE: "access token expired, refreshed on next use",
                    provider.EXPIRED: "logged in, session expired — run catalyst identity login",
                    provider.NONE: "not logged in",
                }
                shown = {
                    "yes": f"verified as {out['username']}" if "username" in out else "verified",
                    "no": "provider refused the stored login — run catalyst identity login",
                    "unreachable": "provider unreachable, not verified",
                    "not_checked": "not checked",
                }
                print(
                    "; ".join(
                        f"{k}: {said.get(v, v) if k == 'session' else shown.get(v, v) if k == 'verified' else v}"
                        for k, v in out.items()
                        if k != "username"
                    )
                )
            return 0
    except CatalystUsersError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    try:
        if dep is not None:
            user = provider.signer(dep, getattr(args, "as_user", None))  # verified now; the snapshot rewritten
        else:
            who = provider.verify(doc)
            user: dict[str, Any] = {
                "git_username": who.username,
                "name": who.name,
                "iss": who.issuer,
                "sub": who.subject,
            }
            user.update({"groups": who.groups, "roles": who.roles, "grants": who.grants})
            user["reconciliation"] = who.reconciliation
            user["administers"] = list(who.administers)
    except provider.ProviderError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    out = {
        "username": user["git_username"],
        "name": user["name"],
        "issuer": user["iss"],
        "subject": user["sub"],
        "userid": user.get("userid") or None,
        "groups": list(user.get("groups") or []),
        "roles": list(user.get("roles") or []),
        "grants": list(user.get("grants") or []),
        "reconciliation": user.get("reconciliation") or "none",
        "administers": list(user.get("administers") or []),
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"{out['username']} ({out['name']}) at {out['issuer']}")
        print(f"  userid          {out['userid'] or '(none yet: given at your first signature)'}")
        print(f"  groups          {', '.join(out['groups']) or '-'}")
        print(f"  roles           {', '.join(out['roles']) or '-'}")
        print(f"  grants          {', '.join(out['grants']) or '-'}")
        print(f"  reconciliation  {out['reconciliation']}")
        print(f"  administers     {', '.join(out['administers']) or '-'}")
    return 0


def _note_kinds(notes) -> str:
    """What journal verify's notes are, by kind: merged concurrent edits, redactions."""
    names = {"concurrent-edit": "merged concurrent edit(s)", "redacted": "redaction(s)"}
    counts: dict[str, int] = {}
    for n in notes:
        counts[n.code] = counts.get(n.code, 0) + 1
    return ", ".join(f"{k} {names.get(code, code)}" for code, k in counts.items())


def cmd_journal(args) -> int:
    from catalyst import journal as j

    dep = open_deployment(args)
    if args.journal_command == "redact":
        from catalyst import tiers
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        try:
            signer = resolve_signer(dep, load_corpus(dep), args.as_user, "journal")
            chore = args.tier or next((t.id for t in tiers.tiers_for(dep) if not t.needs_artifact), None)
            entry = j.redact(
                dep, args.blobs, args.intent or [], str(signer.get("git_username") or signer.get("name")), chore
            )
        except (j.JournalError, IdError) as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(entry, indent=2))
            return 0
        print(f"redacted {len(entry['redacted'])} blob(s) of {', '.join(entry['paths'])}; journaled")
        print(f"unpinned in: {', '.join(entry['unpinned_in']) or 'nothing (not pinned)'}")
        print(
            "Not done, and not catalyst's to do: a commit that holds the file still holds the blob, here and on "
            "every clone. Rotate the secret; purging history (`git filter-repo`) is the owner's call. The pins "
            "change on the shared copy at the next publish."
        )
        return 0
    if args.journal_command == "append":
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), args.as_user, args.cmd)
        _warn_thin(args.intent or [])
        if not j.command_known(dep, args.cmd):
            # R4.8: a warning while 0.x, the entry still written
            print(
                f"catalyst: warning: {args.cmd!r} is not a command of this deployment (CODE-OF-CONDUCT.md §4, its "
                "aliases, `catalyst <verb>` or a tier): name the command the change was made for",
                file=sys.stderr,
            )
        entry = j.append(
            dep,
            j.AppendRequest(
                command=args.cmd,
                action=args.action,
                artifact=args.artifact,
                targets=args.target or [],
                intent=args.intent or [],
                files=args.file or [],
                actor=str(signer.get("git_username") or signer.get("name")),
                allow_unchanged=args.allow_unchanged,
                tier=args.tier,
            ),
        )
        print(
            json.dumps(entry, ensure_ascii=False)
            if args.json
            else f"journaled {len(entry['files'])} file(s) at {entry['timestamp']}"
        )
        return 0
    if args.journal_command == "adopt":
        from catalyst import unrecorded

        try:
            entries = unrecorded.adopt(
                dep,
                args.revs,
                args.intent or [],
                tier=args.tier,
                targets=args.target or [],
                artifact=args.artifact,
                as_user=args.as_user,
            )
        except (ValueError, IdError) as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        for e in entries:
            print(
                json.dumps(e, ensure_ascii=False)
                if args.json
                else f"adopted {e['commit'][:10]} ({e['actor']}): {len(e['files'])} file(s)"
            )
        if not entries:
            print("nothing to adopt: every change in those commits is already in the journal")
        return 0
    if args.journal_command == "verify":
        issues = j.verify(dep)
        notes = [i for i in issues if i.level == "note"]
        issues = [i for i in issues if i.level != "note"]
        errors = [i for i in issues if i.level == "error"]
        failing = issues if args.strict else errors
        if args.json:
            json.dump({"ok": not failing, "issues": [vars(i) for i in issues]}, sys.stdout, indent=2)
            print()
        else:
            hidden = [i for i in issues if i.legacy and i.level != "error" and not args.legacy]
            for i in issues:
                if i not in hidden:
                    print(i)
            if hidden:
                print(f"({len(hidden)} warning(s) on entries written before the catalyst CLI; --legacy lists them)")
            print(
                f"catalyst journal verify {'FAILED' if failing else 'passed'}: "
                f"{len(errors)} error(s), {len(issues) - len(errors)} warning(s)"
                + (f", {len(notes)} note(s) ({_note_kinds(notes)})" if notes else "")
            )
        return 1 if failing else 0
    if args.journal_command == "restore":
        import tempfile

        # outside the project by default, never over the working tree
        out = args.out or Path(tempfile.gettempdir()) / f"journal-restore-{re.sub(r'[^0-9A-Za-z]', '', args.timestamp)}"
        restored, missing = j.restore(dep, args.timestamp, out)
        print(f"restored {len(restored)} file(s) as of {args.timestamp} into {out}")
        for path in missing:
            print(f"  missing blob: {path}")
        return 1 if missing else 0
    counts = j.pin_all(dep)
    for repo, n in counts.items():
        print(f"{repo}: pinned {n} new blob(s) under {j.PIN_REF}")
    if args.share:
        from catalyst.criterion import CriterionError, share_pins

        repos = [dep.root] + ([] if dep.standalone else [dep.project_root])
        for repo in repos:
            if proc.git(repo, "remote", "get-url", "origin").returncode != 0:
                continue
            try:
                print(f"{repo.name}: {share_pins(repo)} blob(s) pinned on the remote")
            except CriterionError as exc:
                print(f"catalyst: {exc}", file=sys.stderr)
                return 1
    return 0


def cmd_index(args) -> int:
    import difflib

    from catalyst.corpus import load_corpus
    from catalyst.indexes import regenerate

    dep = open_deployment(args)
    changes = regenerate(dep, load_corpus(dep), write=not args.check)
    for c in changes:
        rel = f".criterion/{c.path.relative_to(dep.root)}"
        if args.check:
            print(f"out of date: {rel}")
            if args.diff:
                sys.stdout.writelines(
                    difflib.unified_diff(c.old.splitlines(True), c.new.splitlines(True), rel, rel + " (regenerated)")
                )
        else:
            print(f"regenerated: {rel}")
    if not changes:
        print("all indexes are up to date")
    return 1 if (args.check and changes) else 0


def cmd_check(args) -> int:
    from catalyst.check import run

    try:
        dep = open_deployment(args)
    except WorkingCopyMissing as exc:
        print(f"catalyst check FAILED: {exc}")
        return 1
    except DeploymentNotFound as exc:
        print(f"catalyst check skipped: {exc}")  # not a catalyst project at all
        return 0
    report = run(dep)
    failing = report.failing(args.strict)
    if args.json:
        from catalyst.check import as_json

        json.dump(as_json(report, dep, failing), sys.stdout, indent=2)
        print()
    else:
        if report.errors or report.warnings:
            print(report.text())
        print(
            f"catalyst check {'FAILED' if failing else 'passed'} ({report.scope}): "
            f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)"
        )
    return 1 if failing else 0


def _render_views(views: list) -> str:
    from catalyst import views as v

    return "\n".join(v.render_view(one) for one in views)


def cmd_view(args) -> int:
    """Read-only views (R2 W1): list, journal show, view, backlog."""
    from catalyst import views as v
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    data: Any  # each view's own shape, printed by its own renderer
    try:
        if args.view == "journal" and getattr(args, "content", False):
            from catalyst import history

            if not args.artifact:
                raise v.ViewError("--content shows one entity's history: name it with --artifact <id>")
            data, text = history.history(dep, load_corpus(dep), args.artifact), history.render
        elif args.view == "journal":
            data = v.journal_entries(dep, args.since, args.artifact, args.actor, args.rule)
            text = v.render_journal
        else:
            corpus = load_corpus(dep)
            if args.view == "list":
                data = v.list_items(dep, corpus, args.type, v.parse_filters(args.filter), args.template_type)
                text = v.render_list
            elif args.view == "view" and len(args.ids) == 1:
                data, text = v.view(dep, corpus, args.ids[0]), v.render_view
            elif args.view == "view":  # several IDs, one process: a JSON array, or each view in turn
                data = [v.view(dep, corpus, i) for i in args.ids]
                text = _render_views
            elif args.view == "graph":
                data, text = v.graph(dep, corpus), v.render_graph
            else:
                data, text = v.backlog(dep, corpus), v.render_backlog
    except (v.ViewError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        json.dump(data, sys.stdout, indent=2, ensure_ascii=False, default=str)
        print()
    else:
        sys.stdout.write(text(data))
    return 0


def cmd_repair(args) -> int:
    """`catalyst repair derived` (module v3 M2): rewrite every derived field
    from its sources, journaled."""
    from catalyst import derived, tiers
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    try:
        signer = resolve_signer(dep, corpus, args.as_user, _verb_command(dep, "repair"))
        chore = next((t.id for t in tiers.tiers_for(dep) if not t.needs_artifact), None)
        changed = derived.repair(dep, corpus, signer, args.tier or chore)
    except (IdError, JournalError, ValueError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                [{"id": d.art.id, "field": d.field, "added": d.missing, "removed": d.extra} for d in changed], indent=2
            )
        )
    elif not changed:
        print("every derived field agrees with its sources")
    else:
        for d in changed:
            print(f"{d.art.id} `{d.field}`: added {', '.join(d.missing) or '—'}; removed {', '.join(d.extra) or '—'}")
        print(f"{len(changed)} derived field(s) rewritten, journaled")
    return 0


def cmd_approve(args) -> int:
    """`catalyst approve <ID> --gate <gate>` (decision G, design 25 A2): one
    approval of the entity's current version, journaled."""
    from catalyst import gates
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer
    from catalyst.views import ViewError

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    try:
        signer = resolve_signer(dep, corpus, args.as_user, _verb_command(dep, "approve"))
        entry = gates.approve(dep, corpus, args.id, args.gate, signer, args.intent or [], args.tier)
        left = gates.left_after(dep, load_corpus(dep), entry)
    except (IdError, JournalError, gates.GateError, ViewError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**entry, "missing": left["missing"]}, indent=2))
    else:
        print(
            f"{entry['artifact']} approved under gate {args.gate} by {entry['actor']}, journaled; "
            + (f"{left['missing']} approval(s) still missing" if left["missing"] else "the gate is passed")
        )
    return 0


def cmd_landing(args) -> int:
    """`catalyst landing init|show` (design 33, fw-STRUCTURE-000023): the criterion's landing policy."""
    from catalyst import landing
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    dep = open_deployment(args)
    try:
        if args.landing_command == "init":
            signer = resolve_signer(dep, load_corpus(dep), args.as_user, _verb_command(dep, "landing"))
            path = landing.init(dep, args.policy, signer, force=args.force, intent=args.intent)
            out = {"policy": args.policy, "file": str(path)}
            print(json.dumps(out) if args.json else f"landing policy {args.policy}: {path}, journaled")
            return 0
        data, source = landing.effective(dep)
    except (IdError, JournalError, landing.LandingError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"source": source, "policy": data}, indent=2, ensure_ascii=False))
        return 0
    print(f"{data.get('policy')}: from {source}")
    for line in landing.describe(data):
        print(f"  {line}")
    return 0


def _print_merge_lines(dep, lines: list[dict]) -> None:
    """The lines of the merge table as a text table."""
    from catalyst import merge_table

    rows = [("TYPE", "PART", "DECIDES", "WRITES", "COMBINES AS", "FROM")]
    for line in lines:
        part = "every other part" if line["part"] == merge_table.REST else line["part"].removeprefix("field:")
        if line["type"] not in dep.etds:
            part = "all of it"
        decides = ", ".join(line["decides"]) or "its workflow"
        rows.append((line["type"], part, decides, ", ".join(line["writes"]) or "-", line["how"], line["source"]))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())


def _merge_switch(args, dep) -> int:
    """`catalyst merge on|off`: an admin agrees to the table as it is now, or turns it off. Without `--yes` it shows
    what would decide and changes nothing (exit 3)."""
    import contextlib
    import io
    from dataclasses import asdict

    from catalyst import merge_table, permissions
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    on = args.merge_command == "on"
    try:
        signer = resolve_signer(dep, load_corpus(dep), args.as_user, None)
        if not permissions.is_admin(signer):
            raise merge_table.MergeTableError(
                f"{signer.get('name')} may not turn the merge table {args.merge_command}: an admin does"
            )
        if on and (found := merge_table.problems(dep)):
            raise merge_table.MergeTableError("the merge table has errors: " + "; ".join(found))
        known = merge_table.agreed(dep)
        late, left = merge_table.waiting(dep), merge_table.gone(dep)
        if (known is None) if not on else (known is not None and not late and not left):
            said = f"the merge table is {args.merge_command} already: nothing to change"
            print(json.dumps({"on": on, "changed": False}) if args.json else said)
            return 0
        lines = [x for x in merge_table.table(dep) if merge_table.decidable(x)] if known is None else late
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown):
            if on:
                _print_merge_lines(dep, [asdict(x) for x in lines])
                for x in left:
                    print(f"no longer covered: {x.type} {x.part}")
                print("\nEach role named under DECIDES decides that part, in this criterion, from now on.")
            else:
                print("No role decides a part by the merge table any more; its lines stay declared.")
        ask = f"Turn the merge table {args.merge_command}?"
        if not _assented(args, shown.getvalue().rstrip(), ask, f"turning the merge table {args.merge_command}"):
            return 3
        if on:
            merge_table.turn_on(dep, signer, args.intent)
        else:
            merge_table.turn_off(dep, signer, args.intent)
    except merge_table.MergeTableError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    count = len(merge_table.in_force(dep))
    done = {"on": on, "changed": True, "lines": count}
    said = f"the merge table is {args.merge_command}: {count} line(s) decide, journaled"
    print(json.dumps(done) if args.json else said)
    return 0


def cmd_merge(args) -> int:
    """`catalyst merge table [<TYPE>]` and `merge report` (ADR-000053, REQ-000145): who decides each part of an
    entity, and what that would have decided so far. Read-only. `merge on` and `merge off` (REQ-000149): an admin
    turns the table on or off."""
    from catalyst import merge_table

    dep = open_deployment(args)
    if args.merge_command in ("on", "off"):
        return _merge_switch(args, dep)
    if args.merge_command == "report":
        from catalyst import journal, merge_report

        try:
            report = merge_report.build(dep, args.since)
        except journal.JournalError as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else merge_report.render(report).rstrip())
        return 0
    try:
        found = merge_table.show(dep, args.type)
    except merge_table.MergeTableError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return 0
    _print_merge_lines(dep, found["lines"])
    late = merge_table.waiting(dep)
    if not found["on"]:
        print("\nThe table is off: it decides nothing until an admin turns it on (`catalyst merge on`).")
    else:
        print(f"\nThe table is on: {len(merge_table.in_force(dep))} line(s) an admin agreed to.")
    if late:
        print(f"Waiting for an admin's yes (`catalyst merge on`): {', '.join(f'{x.type} {x.part}' for x in late)}")
    if found["undeclared"]:
        print(f"Decided by an admin whole, no line declared: {', '.join(found['undeclared'])}")
    if found["cannot_edit"]:
        alone = (
            "These roles change only the parts above that name them"
            if found["on"]
            else "Cannot edit with this role alone"
        )
        print(f"{alone} (no /create): {', '.join(found['cannot_edit'])}")
    for p in found["problems"]:
        print(f"problem: {p}")
    return 0


def cmd_approvals(args) -> int:
    """`catalyst approvals <ID>`: each gate covering the entity, what counts and what is missing."""
    from catalyst import gates
    from catalyst.corpus import load_corpus
    from catalyst.views import ViewError

    dep = open_deployment(args)
    try:
        data = gates.report(dep, load_corpus(dep), args.id)
    except (gates.GateError, ViewError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if not data["gates"]:
        print(f"{data['id']}: no gate covers it")
    for g in data["gates"]:
        what = (
            f"rules of {g['covers']['rules']['domain']}"
            if "rules" in g["covers"]
            else (f"{g['covers']['type']} entering {g['covers']['to']}")
        )
        said = ", ".join(g["counted"]) or "none"
        print(
            f"{data['id']} gate {g['gate']} ({what}): {len(g['counted'])}/{g['approvals']} from {g['role']} "
            f"({said})" + (f"; {g['missing']} missing" if g["missing"] else "; passed")
        )
    return 0


def _warn_thin(intent: list[str]) -> None:
    """R4.8: an intent that cannot tell why is warned about while 0.x; the change is still made."""
    from catalyst.journal import intent_thin

    if intent_thin(intent):
        print(
            f"catalyst: warning: the intent {' '.join(intent)!r} says too little to tell why: say what the change "
            "is for in a sentence (the journal is read without this session)",
            file=sys.stderr,
        )


def _verb_command(dep, verb: str) -> str:
    """The command whose grant `verb` needs (`permissions.verb_command`)."""
    from catalyst import permissions

    return permissions.verb_command(dep, verb)


def _edit_command(dep, args) -> tuple[str, tuple[str, ...]]:
    """The command a writing verb's change is for, and the aliases that also grant it (D5)."""
    if args.edit == "new":
        from catalyst.edit import EditError, etd_named

        try:
            etd = etd_named(dep, args.type)
        except EditError:
            return "create", ()
        names = {etd.id_prefix.lower(), etd.name.lower().replace(" ", "-")}
        aliases = tuple(sorted(f"create-{n}" for n in names))
        if etd.created_by:  # created only by its module's command (fw-STRUCTURE-000026): that command's grant counts
            if etd.created_by_exclusive:  # and only it: no general create, no alias (REQ-000119)
                return etd.created_by.lstrip("/"), ()
            return etd.created_by.lstrip("/"), ("create", *aliases)
        return "create", aliases
    if args.edit in ("rename", "edit", "link", "unlink"):
        return _verb_command(dep, args.edit), ()
    return {"status": "status", "restore": "journal-restore"}.get(args.edit, "create"), ()


def _pairs(specs: list[str] | None, option: str) -> dict[str, str]:
    """`NAME=VALUE` options, as a dict; one without `=` is refused."""
    from catalyst.edit import EditError

    out: dict[str, str] = {}
    for spec in specs or []:
        key, sep, value = spec.partition("=")
        if not sep:
            raise EditError(f"{option} '{spec}' is not NAME=VALUE")
        out[key.strip()] = value.strip()
    return out


def cmd_edit(args) -> int:
    """Writing verbs (R2 W2): new, edit, rename, restore, status set, link, unlink."""
    from catalyst import edit, merge_table
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer, writable

    dep = open_deployment(args)
    _warn_thin(getattr(args, "intent", None) or [])
    corpus = load_corpus(dep)
    try:
        if getattr(args, "tier", None) is not None:
            journal_check_tier(dep, args.tier)  # before anything is written (rr-META-006)
        if args.edit in ("edit", "link", "unlink", "rename") and merge_table.in_force(dep):
            writable(dep)
            signer = resolve_signer(dep, corpus, args.as_user)  # `edit` asks the table first, then for the grant
        else:
            signer = resolve_signer(dep, corpus, args.as_user, *_edit_command(dep, args))
        if args.edit == "new":
            values = {}
            for spec in args.field or []:
                key, sep, value = spec.partition("=")
                if not sep:
                    raise edit.EditError(f"--field '{spec}' is not NAME=VALUE")
                values[key.strip()] = value.strip()
            res = edit.new(
                dep,
                corpus,
                args.type,
                args.title,
                values,
                signer,
                args.intent or [],
                command=args.cmd or "catalyst new",
                tier=args.tier,
            )
        elif args.edit == "rename":
            res = edit.rename(
                dep,
                corpus,
                args.id,
                args.title,
                signer,
                args.intent or [],
                command=args.cmd or "catalyst rename",
                tier=args.tier,
            )
        elif args.edit == "restore":
            res = edit.restore(
                dep,
                corpus,
                args.id,
                args.to,
                signer,
                args.intent or [],
                command=args.cmd or "catalyst restore",
                tier=args.tier,
            )
        elif args.edit == "status":
            res = edit.set_status(
                dep,
                corpus,
                args.id,
                args.status,
                signer,
                args.intent or [],
                force=args.force,
                through=args.through,
                command=args.cmd or "/status",
                tier=args.tier,
            )
        elif args.edit == "edit":
            fields, sections = _pairs(args.field, "--field"), _pairs(args.section, "--section")
            for heading, path in _pairs(args.section_file, "--section-file").items():
                sections[heading] = Path(path).read_text(encoding="utf-8")
            res = edit.edit(
                dep,
                corpus,
                args.id,
                fields,
                sections,
                signer,
                args.intent or [],
                command=args.cmd or "catalyst edit",
                tier=args.tier,
            )
        else:
            verb = edit.unlink if args.edit == "unlink" else edit.link
            res = verb(
                dep,
                corpus,
                args.id,
                args.field_name,
                args.ids,
                signer,
                args.intent or [],
                command=args.cmd or f"catalyst {args.edit}",
                tier=args.tier,
            )
    except (edit.EditError, IdError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    proposal = getattr(res, "proposal", None)
    by, waits = getattr(res, "decided_as", None) or [], getattr(res, "waits_for", None) or {}
    if args.json:
        done = {"id": res.id, **({"proposal": proposal} if proposal else {"file": str(res.file)})}
        done |= {"touched": [str(p) for p in res.touched]}
        print(json.dumps(done | ({"decided_as": by} if by else {}) | ({"waits_for": waits} if waits else {})))
    elif proposal and waits:
        print(f"{res.id}: the change is a proposal, {proposal}, waiting for its decision")
        for part, roles in waits.items():
            print(f"  {part}: decided by {' or '.join(roles)}")
    elif proposal:
        print(f"{res.id} is linked: the edit is a proposal, {proposal}, waiting for its decision")
    else:
        print(f"{res.id}  {res.file}" + (f"  (decided as {', '.join(by)})" if by else ""))
        for p in res.touched[1:]:
            print(f"  also updated {p}")
    return 0


def cmd_people(args) -> int:
    """`user …` / `role …`: people and roles are catalyst-users' (design 29), changed there; this only says so.
    `role document` prints the roles to provision there (fw-IDENTITY-000014)."""
    if args.people == "role" and args.rest[:1] == ["document"]:
        return cmd_role_document(args)
    print(
        "catalyst: people and roles are catalyst-users' (design 29): add, disable or change people, and what each "
        "role grants, there (`catalyst-users users …`, `catalyst-users roles provision` with what `catalyst role "
        "document` prints); fw-IDENTITY-000007",
        file=sys.stderr,
    )
    return 1


def cmd_role_document(args) -> int:
    """`role document`: the kernel's roles template with the installed modules' commands, for `catalyst-users roles
    provision` (fw-IDENTITY-000014). Reads only."""
    from catalyst import bundle, permissions

    dep = open_deployment(args)
    text = bundle.kernel_text("templates/roles.template.json")
    if text is None:
        print(
            "catalyst: this runtime carries no kernel roles template (templates/roles.template.json)", file=sys.stderr
        )
        return 1
    document, skipped = permissions.roles_document(dep, json.loads(text)["roles"])
    for line in skipped:
        print(f"catalyst: warning: {line}", file=sys.stderr)
    print(json.dumps(document, indent=2, ensure_ascii=False))
    return 0


def cmd_admin(args) -> int:
    """Administration verbs (R2 W3): freeze/unfreeze, definitions."""
    from catalyst import admin
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    dep = open_deployment(args)
    intent = args.intent or []
    try:
        command = {"freeze": "freeze", "unfreeze": "freeze", "definition": "migrate-definition"}.get(args.admin, "")
        signer = resolve_signer(dep, load_corpus(dep), args.as_user, command)
        if args.admin in ("freeze", "unfreeze"):
            out = {
                "frozen" if args.admin == "freeze" else "unfrozen": admin.freeze(
                    dep, args.item, signer, intent, unfreeze=args.admin == "unfreeze"
                )
            }
        else:
            import tempfile

            from catalyst.bundle import default_kernel

            with tempfile.TemporaryDirectory(prefix="catalyst-kernel-") as tmp:
                # no --kernel: this checkout's, else the one this catalyst.pyz carries, as `init` finds it; the
                # kernel's own types (ledger, user, role) are there, as the migration notes expect (BUG-000074)
                kernel = args.kernel or default_kernel(Path(tmp))
                if kernel is None:
                    raise admin.AdminError("no kernel here to read definitions from: pass --kernel <kernel>")
                entity, old = admin.migrate_definition(dep, args.entity, args.version, kernel, signer, intent)
            out = {"definition": entity, "from": old, "to": args.version}
    except (admin.AdminError, IdError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(out, ensure_ascii=False)
        if args.json
        else "; ".join(f"{k}: {v}" for k, v in out.items() if k != "notes")
    )
    return 0


@project_file.old_layout_accepted()  # a sync converts it
def cmd_sync(args) -> int:
    """`sync plan|apply` (R2 W4): the mechanical half of /sync-framework."""

    dep = open_deployment(args)
    return _sync(args, dep, args.module, args.sync_command == "plan")


def _sync(args, dep, module_spec: str | None, plan_only: bool) -> int:
    """Plan or apply a sync; `module_spec` is a directory, a release zip or
    a git URL[@ref], fetched for the time of the sync."""
    import tempfile

    from catalyst import distribution, modules, sync

    if project_file.is_workspace_criterion(dep.root):
        print(f"catalyst: {sync.WORKSPACE_REFUSAL}", file=sys.stderr)
        return EXIT_USAGE
    with tempfile.TemporaryDirectory(prefix="catalyst-fetch-") as tmp:
        try:
            kernel = args.kernel
            # a version, not a path: fetched from the distribution, the deployed version's zip beside it as the sync's
            # base (REQ-000139); without that zip the sync has no base, as with a lone release zip
            if distribution.is_version(str(kernel)) and not kernel.exists():
                kernel = distribution.kernel_zip(str(kernel))
                deployed = (dep.root / "version.txt").read_text(encoding="utf-8").strip()
                # and the one its governing documents were composed from, when an earlier sync left them behind
                behind = sync.composed(dep)
                bases = ([deployed] if args.base_kernel is None else []) + ([behind] if behind != deployed else [])
                for base in bases:
                    if not distribution.is_version(base) or base == str(args.kernel):
                        continue
                    try:
                        distribution.kernel_zip(base)
                    except distribution.DistributionError as exc:
                        print(f"catalyst: no base for the sync: {exc}", file=sys.stderr)
            release = distribution.module_spec(module_spec) if module_spec else None
            if release is not None:
                module_spec = str(distribution.module_zip(*release))
            module = modules.fetch(module_spec, Path(tmp))[0] if module_spec else None
            src = sync.Sources(dep, kernel, module, args.base_kernel, args.cli)
        except (sync.SyncError, modules.ModuleError, distribution.DistributionError) as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        return _sync_run(args, dep, src, plan_only)


def _sync_run(args, dep, src, plan_only: bool) -> int:
    from catalyst import sync
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    try:
        commands = sync.commands_dir(dep, args.commands_dir)
        if plan_only:
            p = sync.plan(dep, src, commands)
            print(json.dumps(p.as_dict(), indent=2) if args.json else sync.render(p), end="" if not args.json else "\n")
            return 0
        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "sync-framework")
        p, touched = sync.apply(
            dep, src, commands, str(signer.get("git_username") or signer.get("name")), args.intent or []
        )
    except (sync.SyncError, IdError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    finally:
        src.close()
    from catalyst import runtime as rt

    try:
        runtime, runtime_note = sync.refresh_runtime(dep), None
    except (rt.RuntimeError_, OSError, subprocess.CalledProcessError) as exc:
        runtime, runtime_note = None, f"the criterion's runtime was not refreshed ({exc}): run `catalyst open`"
    if args.json:
        print(json.dumps({**p.as_dict(), "touched": [str(t) for t in touched], "runtime": runtime}, indent=2))
    else:
        sys.stdout.write(sync.render(p, applied=True))
        if runtime:
            print(f"    update  runtime    .criterion/.venv  (catalyst {runtime})")
        _group_notes(dep)
        print(
            "Next: the migrations' judgment steps above, a DEPLOYMENT.md history line (journaled), then `catalyst check`."
        )
    if runtime_note:
        print(f"catalyst: {runtime_note}", file=sys.stderr)
    return 0


def _group_notes(dep) -> None:
    """Say which installed modules' programs this machine does not trust yet (REQ-000152)."""
    from catalyst import command_groups
    from catalyst.deployment import load, load_working_copy

    # the modules as they are now: `dep` was read before the change
    now = load_working_copy(dep.root) if dep.standalone else load(dep.project_root)
    for line in command_groups.notes(now):
        print(line)


def _module_trust(args, dep) -> int:
    """`catalyst module trust <id>` (REQ-000152): show the program a module's command group runs, and with `--yes`
    let this machine run that exact file."""
    from catalyst import command_groups

    group = next((g for g in command_groups.groups(dep).values() if g.module == args.id), None)
    if group is None:
        print(f"catalyst: no installed module '{args.id}' with a command group that can run", file=sys.stderr)
        return 1
    try:
        digest = group.sha256()
        if command_groups.is_trusted(group, digest):
            print(f"already trusted on this machine: the program of `catalyst {group.name}` ({digest})")
            return 0
        sys.stdout.write(command_groups.describe(group, digest))
        if not args.yes:
            print(f"Not trusted yet: once the user agrees, `catalyst module trust {args.id} --yes`.")
            return command_groups.EXIT_ASK
        command_groups.trust(group, digest)
    except command_groups.GroupError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(f"trusted on this machine: `catalyst {group.name}` runs it. A changed program is asked about again.")
    return 0


def cmd_module_audit(args) -> int:
    """`module audit <path>`: a module's role-ownership audit (fw-IDENTITY-000020). Reads only."""
    from catalyst import module_audit
    from module_loader import REPO_ROOT

    kernel = args.kernel or (REPO_ROOT / "framework" / "kernel")
    found = module_audit.audit(args.path.resolve(), kernel if kernel.is_dir() else None)
    if args.json:
        print(json.dumps({"module": found.module, "errors": found.errors, "warnings": found.warnings}, indent=2))
    else:
        for e in found.errors:
            print(f"error: {e}")
        for w in found.warnings if args.warnings else []:
            print(f"warning: {w}")
        state = "FAILED" if found.errors else "passed"
        print(
            f"module {found.module}: role-ownership audit {state} ({len(found.errors)} error(s), "
            f"{len(found.warnings)} warning(s){'' if args.warnings else '; --warnings lists them'})"
        )
    return 1 if found.errors else 0


def cmd_module(args) -> int:
    """`module list|verify` (roadmap R4.9, N1): the criterion's record of its
    modules, and each module's tree against it."""
    dep = open_deployment(args)
    if args.module_command in ("install", "upgrade"):
        import tempfile

        from catalyst.bundle import default_kernel

        with tempfile.TemporaryDirectory() as tmp:
            # no --kernel: this checkout's, else the one this catalyst.pyz carries (REQ-000106)
            args.kernel = args.kernel or default_kernel(Path(tmp))
            if args.kernel is None or (
                not (args.kernel / "rules-of-rules.template.md").is_file() and args.kernel.suffix != ".zip"
            ):
                print("catalyst: pass --kernel <framework/kernel of a catalyst checkout or release>", file=sys.stderr)
                return EXIT_USAGE
            return _module_command(args, dep)
    return _module_command(args, dep)


def _module_command(args, dep) -> int:
    from catalyst import modules

    if args.module_command == "install":
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        try:
            signer = resolve_signer(dep, load_corpus(dep), args.as_user, "sync-framework")
            done = modules.install(
                dep, args.kernel, args.source, str(signer.get("git_username") or signer.get("name")), args.intent or []
            )
        except (modules.ModuleError, IdError, JournalError) as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(done, indent=2))
        else:
            where = f" from {done['source']}" if done["source"] else ""
            print(f"installed module {done['id']} {done['version']}{where} ({done['files']} file(s), journaled)")
            _group_notes(dep)
            print("Next: a DEPLOYMENT.md history line (journaled), then `catalyst check`.")
        return 0
    if args.module_command == "trust":
        return _module_trust(args, dep)
    if args.module_command == "available":
        try:
            found = modules.available(dep.root, args.id)
        except modules.ModuleError as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(found, indent=2))
            return 0
        print(f"{found['id']} {found['installed']} from {found['source']}")
        for r in found["releases"]:
            mark = "  installed" if r["installed"] else ("  newer" if r["newer"] else "")
            print(f"    {r['tag']}{mark}")
        if not found["releases"]:
            print("    no release tag")
        return 0
    if args.module_command == "upgrade":
        installed = [m.id for m in dep.installed()]
        if args.id not in installed:
            print(
                f"catalyst: no module '{args.id}' here"
                + (f" (installed: {', '.join(installed)})" if installed else ": `catalyst module install` adds one"),
                file=sys.stderr,
            )
            return 1
        source = args.source
        if not source:
            recorded = next((e.get("source") for e in modules.read_record(dep.root) if e["id"] == args.id), None)
            if not recorded or not modules.is_url(recorded):
                print(
                    f"catalyst: pass the release to upgrade {args.id} to (a directory, a release zip or a git "
                    "URL[@ref]): its record names no repository to fetch from",
                    file=sys.stderr,
                )
                return 1
            source = recorded
        args.base_kernel = args.base_kernel or args.kernel  # the kernel stays: only the module moves
        return _sync(args, dep, source, args.plan)
    try:
        findings = modules.verify(dep.root, getattr(args, "id", None))
    except modules.ModuleError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    bad = [f for f in findings if f.state in ("changed", "missing")]
    if args.json:
        print(json.dumps([f.as_dict() for f in findings], indent=2))
    elif not findings:
        print("no module installed")
    elif args.module_command == "list":
        for f in findings:
            where = f.source or ("not recorded: the next `catalyst sync apply` records it" if not f.sha256 else "?")
            print(f"{f.id} {f.version or '?'}  {where}" + (f" @ {f.commit[:12]}" if f.commit else ""))
            if f.sha256:
                print(f"    sha256 {f.sha256}")
    else:
        said = {
            "ok": "matches its record",
            "changed": "differs from its record: a file under its folder changed outside `catalyst sync`",
            "unrecorded": "not recorded (installed before the record existed): the next `catalyst sync apply` records it",
            "missing": "recorded, but its folder is gone",
        }
        for f in findings:
            print(f"{f.id} {f.version or '?'}: {said[f.state]}")
    return 1 if args.module_command == "verify" and bad else 0


def cmd_monitor(args) -> int:
    """`catalyst monitor` (fw-STRUCTURE-000035): onboard the source's new commits with their signals; a Criterion
    Admin's, an Admin's or a single-user criterion's jōshi's only."""
    from catalyst import journal, signals
    from catalyst.corpus import load_corpus
    from catalyst.ids import IdError

    dep = open_deployment(args)
    try:
        done = signals.monitor(dep, load_corpus(dep), args.branch, args.as_user, fetch=not args.no_fetch)
    except (journal.JournalError, IdError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        rows = [
            {"commit": d.sha, "subject": d.subject, "entries": d.entries, "signals": [s.as_dict() for s in d.signals]}
            for d in done
        ]
        print(json.dumps(rows, ensure_ascii=False), flush=True)
    else:
        if not done:
            print("nothing to onboard: the journal records every source commit after the baseline")
        for d in done:
            # a commit journaled before it was made is not onboarded: only its warnings and breaks are (BUG-000070)
            what = "recorded the signals of" if d.recorded_only else "onboarded"
            print(f"{what} {d.sha[:10]} {d.subject[:60]}")
            for sig in d.signals:
                print(f"  {sig.trailer()}")
    onboarded = [d for d in done if not d.recorded_only]
    if not (args.review and onboarded):
        return 0
    reviewed = 0  # the agent reviews each onboarded commit's meaning (REQ-000129 phase 2), recording its findings
    for d in onboarded:
        review = argparse.Namespace(
            project=args.project,
            working_copy=None,
            agent=None,
            command="review-changes",
            arguments=[d.sha],
            json=args.json,
        )
        if cmd_agent_run(review) == 0:
            reviewed += 1
        else:
            print(f"catalyst: the review of {d.sha[:10]} did not finish (`catalyst agent runs`)", file=sys.stderr)
    if not args.json:
        print(f"reviewed {reviewed} of {len(onboarded)} commit(s) with the agent (`catalyst signal list`)")
    return 0


def cmd_review(args) -> int:
    """`catalyst review <commit>` (REQ-000129 phase 2): what an agent reviews a source commit with — its changes,
    diff and signals, and the rules its files serve — read-only."""
    from catalyst import signals
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    try:
        found = signals.review_request(dep, load_corpus(dep), args.commit)
    except ValueError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(found, ensure_ascii=False))
        return 0
    print(f"{found['commit'][:10]} {found['subject']} ({found['author']})")
    for c in found["changes"]:
        print(f"  {c['status']} {c['path']}")
    for s in found["signals"]:
        print(f"  carries: {signals.Signal(s['kind'], s['text'], s['subject']).trailer()}")
    print("rules its files serve: " + (", ".join(r["id"] for r in found["rules"]) or "none known"))
    if found["domains"]:
        print("domains to read: " + ", ".join(found["domains"]))
    return 0


def cmd_signal(args) -> int:
    """`catalyst signal list|settle` (fw-STRUCTURE-000036): the warnings and breaks the monitor recorded, and settling
    them."""
    from catalyst import journal, signals
    from catalyst.corpus import load_corpus
    from catalyst.ids import IdError

    dep = open_deployment(args)
    if args.signal_command == "add":
        try:
            entry = signals.add(dep, load_corpus(dep), args.commit, args.kind, args.text, args.subject, args.as_user)
        except (journal.JournalError, IdError) as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        print(f"recorded for {entry['commit'][:10]}: {signals.Signal(args.kind, args.text, args.subject).trailer()}")
        return 0
    if args.signal_command == "list":
        found = signals.waiting(dep) if not args.all else signals.recorded(dep)
        if args.json:
            print(json.dumps([{"commit": w.commit, "index": w.index, **w.signal.as_dict()} for w in found]))
            return 0
        if not found:
            print("no warning or break waits")
        for w in found:
            print(f"{w.commit[:10]}  {w.signal.trailer()}")
        return 0
    try:
        entry = signals.settle(dep, load_corpus(dep), args.commit, args.how, args.intent or [], args.by, args.as_user)
    except (journal.JournalError, IdError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(f"settled ({args.how}): {len(entry['settles'])} signal(s) of commit {args.commit}")
    return 0


def cmd_inbox(args) -> int:
    """`inbox` (roadmap R5.7): what waits for a person, read-only."""
    from catalyst import inbox
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    from catalyst import provider

    doc = provider.pointer(dep)
    snapshot = provider.read_snapshot(doc) if doc else None  # the reader's grants, read with no network
    reader = None
    if snapshot and "role_ids" in snapshot:
        user = {"provider_roles": snapshot["role_ids"], "administers": snapshot.get("administers")}
        held = provider.held_role_ids(user, (dep.pointer or {}).get("project_name"))
        reader = {"held": held, "names": [n for n in (snapshot.get("username"), snapshot.get("name")) if n]}
    found = inbox.inbox(dep, load_corpus(dep), snapshot.get("grants") if snapshot else None, reader)
    print(json.dumps(found, indent=2) if args.json else inbox.render(found), end="\n" if args.json else "")
    return 0


def cmd_brief(args) -> int:
    """`brief <file>` (fw-STRUCTURE-000041): what went wrong in a file before, read-only; nothing when nothing did."""
    from catalyst import brief
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    try:
        found = brief.brief(dep, load_corpus(dep), args.path, args.type, args.order)
    except brief.BriefError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2) if args.json else brief.render(found, args.all), end="\n" if args.json else "")
    return 0


def cmd_impact(args) -> int:
    """`impact <id>` (roadmap R5.6): what an entity rests on and what rests
    on it, read-only."""
    from catalyst import impact, views
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    direction = "up" if args.up else "down" if args.down else "both"
    try:
        found = impact.impact(dep, load_corpus(dep), args.id, direction, args.depth)
    except views.ViewError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2) if args.json else impact.render(found), end="\n" if args.json else "")
    return 0


def cmd_settings(args) -> int:
    """`settings show|set|reset`: this machine's catalyst settings, `$CATALYST_HOME/settings.toml` (fw-STRUCTURE-000040).

    Needs no deployment. The VS Code extension and the Electron app read and write the settings through it, so the
    command line, agents and both apps apply the same values."""
    from catalyst import settings

    try:
        if args.settings_command == "set":
            value = settings.set_value(args.key, args.value)
        elif args.settings_command == "reset":
            value = settings.reset(args.key)
        else:
            value = None
    except settings.SettingsError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as exc:
        print(f"catalyst: cannot write {settings.path()}: {exc}", file=sys.stderr)
        return 1
    if args.settings_command in ("set", "reset"):
        if args.json:
            print(json.dumps({"key": args.key, "value": value, "path": str(settings.path())}))
        else:
            print(f"{args.key} = {value}  ({settings.path()})")
        return 0
    shown = settings.show()
    if args.json:
        print(json.dumps(shown, indent=2))
        return 0
    print(f"# {shown['path']}")
    for key in settings.KEYS:
        value, default = settings.get(key), settings.default(key)
        print(f"{key} = {value}" + ("" if value == default else f"  (default {default})"))
    return 0


def cmd_where(args) -> int:
    """Where the project's criterion is (roadmap R3.1): the project file, its
    name, and the criterion it resolves to — the home store, or legacy."""
    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:  # no deployment: 4, as `open` and every command that needs one
        print(f"catalyst: no catalyst.toml (or legacy *.catalyst pointer) at or above {start}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    data = project_file.read_dir(project)
    name = project_file.project_name(data)
    criterion = project_file.resolve(project)
    home = project_file.home_criterion(name) if name else None
    kind = "home" if criterion is not None and criterion == home else "legacy" if criterion is not None else "missing"
    out = {
        "project": str(project),
        "file": project_file.find(project).name,
        "name": name,
        "criterion": str(criterion) if criterion else None,
        "kind": kind,
        "expected": str(home) if home else None,
        "workspace": project_file.workspace_of(data),
    }
    if out["workspace"]:
        out["workspace_criterion"] = str(project_file.workspace_criterion(out["workspace"]))
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"project    {out['project']} ({out['file']}, name {name})")
        print(
            f"criterion  {out['criterion'] or 'not found'} ({kind})"
            + (f" — expected {out['expected']}" if kind != "home" and out["expected"] else "")
        )
        if out["workspace"]:
            print(f"workspace  {out['workspace']} ({out['workspace_criterion']})")
    return 0 if criterion is not None else 1


def cmd_reconcile(args) -> int:
    """`reconcile <RECON-id> <verb>` (rr-META-016, INV-21): the role-gated
    decision on a reconciliation case."""
    from catalyst import edit, merge_table, proposals
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer, writable

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    try:
        content = _read_from(args.from_file) if args.from_file else None
        needed: str | None = edit.reconcile_command(corpus, args.case, args.verb)
        case = corpus.artifacts.get(args.case)
        if case and proposals.is_proposal(case[0]) and merge_table.in_force(dep):
            writable(dep)
            needed = None  # `reconcile` asks the table first, then for the grant
        res = edit.reconcile(
            dep,
            corpus,
            args.case,
            args.verb,
            resolve_signer(dep, corpus, args.as_user, needed),
            args.text or "",
            args.intent or [],
            content,
        )
    except (edit.EditError, OSError, IdError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    status = (load_corpus(dep).artifacts[res.id][0].get("Status") or "").strip()
    print(f"{res.id}: {args.verb} -> {status}")
    return 0


def _read_from(path: str) -> str:
    """A proposal's content: a file, or standard input for `-`."""
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def cmd_propose(args) -> int:
    """`catalyst propose <ID> --from <file>` (design 26): a change offered for
    review, as a reconciliation case carrying the proposed content."""
    from catalyst import edit, proposals
    from catalyst.corpus import load_corpus
    from catalyst.edit import EditError
    from catalyst.ids import resolve_signer

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    try:
        # the reconciliation level allows it (`proposals.propose`), not the grant to decide a case
        signer = resolve_signer(dep, corpus, args.as_user, edit.PROPOSE)
        res = proposals.propose(
            dep, corpus, args.id, _read_from(args.from_file), signer, args.title, args.intent or [], args.tier
        )
        corpus = load_corpus(dep)
        case = corpus.artifacts[res.id][0]
        found = proposals.info(dep, corpus, case)
        if decided := proposals.decided_by(dep, corpus, case):
            found["decided_by"] = decided
    except (proposals.ProposalError, EditError, IdError, JournalError, OSError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        print(
            f"{res.id}: proposes a change to {found['entity']} ({found['path']}), journaled; decided with "
            f"`catalyst reconcile {res.id} accept|accept-with-edits|reject|propose|close`"
        )
        for part, roles in (found.get("decided_by") or {}).items():
            print(f"  {part}: decided by {' or '.join(roles)}")
    return 0


def cmd_try(args) -> int:
    """`catalyst try <verb …>` (design 27): the change made on a scratch copy,
    and what it would do; nothing in the criterion changes."""
    from catalyst import trial

    dep = open_deployment(args)
    change = list(args.change)
    if args.proposal:
        change = ["reconcile", args.proposal, "accept", *(["--as", args.as_user] if args.as_user else []), *change]
    try:
        report = trial.attempt(dep, change, keep=args.keep)
    except trial.TryError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if args.json else trial.render(report), end="" if not args.json else "\n")
    return 0 if report["ok"] else 1


def cmd_why(args) -> int:
    """`why <law|INV-n|meta-rule|ID>` (R4.1): a law with the invariants it
    absorbs, an invariant with its law and what enforces it, a meta-rule's
    section, or an artifact or rule (`view`)."""
    from catalyst.laws import why

    dep = open_deployment(args)
    found = why(dep.root, args.item)
    if found is not None:
        print(found)
        return 0
    from catalyst import views as v
    from catalyst.corpus import load_corpus

    try:
        sys.stdout.write(v.render_view(v.view(dep, load_corpus(dep), args.item)))
    except v.ViewError:
        print(f"catalyst: '{args.item}' is not a law, an invariant, a meta-rule or an ID here", file=sys.stderr)
        return 1
    return 0


def cmd_open(args) -> int:
    """`open` (R3.5): make the project ready on this machine and report it."""
    from catalyst.open import open_project

    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:
        print(f"catalyst: no catalyst.toml (or legacy *.catalyst pointer) at or above {start}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    o = open_project(project, act=True, fetch=args.fetch, agent=args.agent)
    print(json.dumps(o.as_dict(), indent=2) if args.json else o.render())
    return 0 if o.ready else 1


@project_file.old_layout_accepted()  # it hands each project to that project's own catalyst, whatever its version
def cmd_mcp(args) -> int:
    """`mcp`: the stdio MCP server agents register at user level (R3.1c)."""
    from catalyst import mcp

    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    return mcp.run(start)


def cmd_agent(args) -> int:
    """`agent install|uninstall|status`: catalyst in an agent, at user level (R3.1c)."""
    from catalyst import agents

    try:
        if args.agent_command == "status":
            rows = agents.status()
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    parts = ", ".join(
                        f"{k} {'yes' if v else 'unknown' if v is None else 'no'}" for k, v in row["parts"].items()
                    )
                    runs = "runs" if row["runnable"] else "-"  # `catalyst agent run` can drive it here (REQ-000138)
                    print(f"{row['agent']:<12} {'installed' if row['installed'] else '-':<10} {runs:<5} {parts}")
            return 0
        print("\n".join(agents.run(args.agent, install=args.agent_command == "install")))
        return 0
    except agents.AgentError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1


def cmd_agent_run(args) -> int:
    """`agent run <command> [args]` (R5.5): `_agent_run`. An upgrade also reads a
    `catalyst.toml` in the old layout: it is what converts it, and the launcher
    starts it with a newer catalyst than the project's own (BUG-000109)."""
    from catalyst import run as runs

    upgrade = args.command.lstrip("/") == runs.UPGRADE_COMMAND
    with project_file.old_layout_accepted() if upgrade else contextlib.nullcontext():
        return _agent_run(args)


def _agent_run(args) -> int:
    """The command's procedure sent to the project's agent from the project's
    root; its events streamed, then what it cost. Exit 0 when the agent says it succeeded (and, for an upgrade,
    the deployment shows it: `sync.unfinished`), 1 when not or when it
    could not start (no adapter, its CLI not on PATH), 2 for a command §4
    does not have (a usage error)."""
    from catalyst import run as runs
    from catalyst.spec import SpecError, load_section4, procedure

    dep = open_deployment(args)
    agent = args.agent or project_file.agent_of(project_file.read_dir(dep.project_root))
    rest = list(args.arguments)
    if "--json" in rest:  # given after the arguments: still catalyst's own flag
        rest.remove("--json")
        args.json = True
    arguments = " ".join(rest)
    try:
        section4 = load_section4(dep)
    except SpecError as exc:  # the deployment: a failure
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    try:  # before the adapter: a command §4 does not have is usage, whatever this machine has installed
        prompt = procedure(section4, args.command, arguments, dep.project_root, dep.etds)
    except SpecError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        adapter = runs.adapter_for(agent, command=args.command, criterion=dep.root)
    except runs.RunError as exc:  # this machine: no adapter, or the agent's CLI not on PATH
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1

    def show(event: dict) -> None:
        if args.json:
            print(json.dumps(event, ensure_ascii=False), flush=True)
        elif (line := runs.render(event)) is not None:
            print(line, flush=True)

    unfinished: Callable[[], str | None] | None = None
    if args.command.lstrip("/") == runs.UPGRADE_COMMAND:
        from catalyst import sync

        before = (dep.root / "version.txt").read_text(encoding="utf-8").strip()

        def left_undone() -> str | None:
            return sync.unfinished(dep, runs.upgrade_target(arguments), before)

        unfinished = left_undone

    end = runs.run(adapter, agent, args.command, arguments, prompt, dep.project_root, show, unfinished=unfinished)
    runs.record(dep.project_root, git_actor(dep.project_root), agent, args.command, arguments, end)
    return 0 if end["ok"] else 1


def git_actor(project: Path) -> str:
    """Who runs: the project's `git config user.name`, else the system user."""
    import getpass

    name = proc.git(str(project), "config", "user.name").stdout.strip()
    return name or getpass.getuser()


def cmd_agent_runs(args) -> int:
    """`agent runs [--limit N] [--json]`: this user's logged runs for the
    project, with what each cost (`agent run` writes them)."""
    from catalyst import run as runs

    dep = open_deployment(args)
    items = runs.runs(dep.project_root, args.limit)
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return 0
    total = 0.0
    for r in items:
        cost = r.get("cost_usd")
        total += cost if isinstance(cost, (int, float)) else 0.0
        u = r.get("usage") or {}
        print(
            f"{r.get('timestamp')}  {'ok    ' if r.get('ok') else 'FAILED'}  /{r.get('command')} {r.get('arguments') or ''}".rstrip()
            + f"  ({u.get('input', 0)} in, {u.get('output', 0)} out"
            + (f", ${cost:.4f})" if isinstance(cost, (int, float)) else ")")
        )
    print(f"catalyst: {len(items)} run(s), ${total:.4f} in all")
    return 0


AGENT_BINARIES = {"claude-code": "claude"}  # an agent id whose CLI binary has another name
AGENT_COMMAND_PREFIXES = {"claude-code": "/catalyst:"}  # how an agent names a command in a prompt (else `/`)


def cmd_task(args) -> int:
    """`task <name> [-- args]`: run one of the criterion's Taskfile.common.yml
    tasks from the project's root. catalyst never touches the project's own
    Taskfile; its tasks are reached through this verb (or `task -t`)."""
    import shutil

    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:
        print(f"catalyst: no catalyst.toml (or legacy *.catalyst pointer) at or above {start}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    criterion = project_file.resolve(project)
    if criterion is None:
        print(f"catalyst: {project}'s criterion is not reachable (`catalyst open`)", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    taskfile = criterion / "Taskfile.common.yml"
    if not taskfile.is_file():
        print(f"catalyst: no criterion Taskfile.common.yml for {start}", file=sys.stderr)
        return 1
    binary = shutil.which("task")
    if binary is None:
        print("catalyst: Task (https://taskfile.dev) is not on PATH", file=sys.stderr)
        return 1
    agent = project_file.agent_of(project_file.read_dir(project))
    agent_cmd = os.environ.get("AGENT_CMD") or f"{AGENT_BINARIES.get(agent, agent)} -p"
    # Claude Code serves the commands as the `catalyst mcp` server's prompts, `/catalyst:<name>` (BUG-000047)
    prefix = os.environ.get("CMD_PREFIX") or AGENT_COMMAND_PREFIXES.get(agent, "/")
    rest = args.task_args[1:] if args.task_args[:1] == ["--"] else args.task_args
    command = [binary, "-t", str(taskfile)]
    if args.name:
        command += [args.name, f"AGENT_CMD={agent_cmd}", f"CMD_PREFIX={prefix}", *(["--", *rest] if rest else [])]
    else:
        command += ["--list"]
    return subprocess.run(command, cwd=project, check=False, env=_task_env(project_file.read_dir(project))).returncode


def _task_env(data: dict) -> dict[str, str]:
    """The environment `catalyst task` runs its task in: this one, with `CATALYST_LOG_PART` naming the project's
    module (`catalyst-<module>`) unless the caller set it, so the catalyst commands the task runs log to that module's
    part (fw-STRUCTURE-000040)."""
    from catalyst import command_log

    env = dict(os.environ)
    module = command_log.part_name(str(data.get("module") or ""))
    if module and not command_log.part_name(env.get(command_log.ENV)):
        env[command_log.ENV] = module
    return env


def cmd_runtime(args) -> int:
    """`runtime install|status|prune` (R3.1a, REQ-000104): the per-version
    runtime, the launcher, and the project's criterion .venv."""
    import tempfile

    from catalyst import runtime as rt, version_string

    version = version_string()
    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    old = None  # a project in the old layout: the machine's runtime is still managed, that project's is left alone
    try:
        criterion = project_file.resolve(project) if project else None
        name = project_file.project_name(project_file.read_dir(project)) if project else None
    except project_file.OldLayoutError as exc:
        criterion, name, old = None, None, str(exc)
    home_store = criterion is not None and name is not None and criterion == project_file.home_criterion(name)
    if args.runtime_command == "prune":  # REQ-000104: runtimes are a build cache; criteria run their .venv
        out = rt.prune(version, apply=args.yes)
        if args.json:
            print(json.dumps(out, indent=2))
            return 0
        for item in out["kept"]:
            print(f"keep    {item['version']}  ({item['why']})")
        for item in out["removed"]:
            print(f"{'removed' if args.yes else 'remove '} {item['version']}  ({item['bytes'] / 1e6:.1f} MB)")
        n, mb = len(out["removed"]), out["bytes"] / 1e6
        if not n:
            print("nothing to prune: every runtime is in use")
        elif args.yes:
            print(f"{n} runtime(s) removed, {mb:.1f} MB freed")
        else:
            print(f"{n} runtime(s), {mb:.1f} MB, would be removed: re-run with --yes to remove them")
        return 0
    if args.runtime_command == "status":
        out = {
            "version": version,
            "home": str(project_file.home()),
            "runtimes": sorted(p.name for p in rt.runtimes().glob("*") if (p / rt.MARKER).is_file()),
            "launcher": str(project_file.home() / "bin" / "catalyst"),
            "launcher_installed": (project_file.home() / "bin" / "catalyst").is_file(),
            "criterion": str(criterion) if criterion else None,
            "criterion_runtime": rt.installed_version(criterion / ".venv") if criterion else None,
        }
        print(json.dumps(out, indent=2) if args.json else "\n".join(f"{k:<20}{v}" for k, v in out.items()))
        return 0
    try:
        with tempfile.TemporaryDirectory() as tmp:
            pyz = rt.own_pyz(Path(tmp))
            version = rt.pyz_version(pyz)  # a build from source is not its release
            runtime_dir = rt.ensure_runtime(version, pyz)
            launcher = rt.install_launcher()
            lines = [f"runtime {version}: {runtime_dir}", f"launcher: {launcher} (put {launcher.parent} on PATH)"]
            if home_store:
                venv, changed = rt.install_into(criterion, version, pyz)
                lines.append(f"criterion runtime: {venv} ({'installed' if changed else 'already ' + version})")
            elif old is not None:
                lines.append(f"criterion runtime: not installed, {old}")
            elif criterion is not None:
                lines.append(
                    "legacy deployment (.criterion in the project): no .venv; `catalyst migrate --apply` first"
                )
    except (rt.RuntimeError_, OSError, subprocess.CalledProcessError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def cmd_move(args) -> int:
    """`move --to-home | --name <new>` (R2 W5): legacy deployment to the home
    store, or rename a project."""
    from catalyst import move

    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:
        print(f"catalyst: no catalyst.toml (or legacy *.catalyst pointer) at or above {start}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    try:
        if args.name:
            _, steps = move.rename(project, args.name, actor=args.as_user)
        else:
            _, steps = move.to_home(project, runtime=not args.no_runtime, actor=args.as_user)
    except (move.MoveError, JournalError, OSError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    for step in steps:
        print(f"- {step}")
    return 0


@project_file.old_layout_accepted()  # a migration converts it
def cmd_migrate(args) -> int:
    """`migrate [--apply]` (R3.4, G-43): what this deployment is behind on —
    a legacy layout, the templates its migrations add, the steps left to a
    person — and, with --apply, the mechanical part, journaled."""
    import tempfile

    from catalyst import migrate
    from catalyst.bundle import default_kernel

    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:
        print(f"catalyst: no catalyst.toml (or legacy *.catalyst pointer) at or above {start}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    if sum(bool(x) for x in (args.decline, args.apply, args.keep)) > 1:
        print("catalyst: --decline, --keep and --apply are separate runs", file=sys.stderr)
        return 1
    if args.sections and not args.apply:
        print("catalyst: --sections goes with --apply", file=sys.stderr)
        return 1
    # no --kernel: this checkout's, else the one this catalyst.pyz carries, as `init` finds it (BUG-000074)
    bundled = tempfile.TemporaryDirectory(prefix="catalyst-kernel-")
    kernel = args.kernel or default_kernel(Path(bundled.name))

    def signer_name() -> str:
        """Who signs the migration's journal entries: the verified identity's
        username, `--as` naming only that identity (fw-IDENTITY-000002), as
        for every writing verb — never `--as` as typed (BUG-000095). A legacy
        layout with no criterion to resolve one against keeps `--as`."""
        if project_file.resolve(project) is None:
            return args.as_user or ""
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        dep = open_deployment(args)
        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "sync-framework")
        return str(signer.get("git_username") or signer.get("name"))

    try:
        with migrate.with_kernel(kernel) as kdir:
            if args.decline:
                done = migrate.decline(project, kdir, signer_name(), args.intent or [], set(args.decline))
                p = migrate.plan(project, kdir, args.since)
            elif args.keep:
                done = migrate.keep(project, signer_name(), args.intent or [], set(args.keep))
                p = migrate.plan(project, kdir, args.since)
            elif not args.apply:
                p = migrate.plan(project, kdir, args.since)
                done: list[str] = []
            else:
                actor = signer_name()
                p, done = migrate.apply(
                    project,
                    kdir,
                    actor or "",
                    args.intent or [],
                    runtime=not args.no_runtime,
                    templates=set(args.template or []),
                    since=args.since,
                )
    except (migrate.MigrateError, IdError, JournalError, OSError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    finally:
        bundled.cleanup()
    if args.json:
        print(json.dumps({**p.as_dict(), "applied": args.apply, "done": done}, indent=2))
        return 0
    if kernel is None:
        print("note: no --kernel, so the kernel's templates and migrations are not compared")
    if not p.steps:
        for d in done:
            print(f"  done  {d}")
        print(f"nothing to migrate: {p.project} is up to date with kernel {p.kernel or '?'}")
        return 0
    for s in p.steps:
        if s.taken:
            continue
        mark = "auto" if s.auto else "you "
        # a judgment step catalyst cannot check stays listed once done; a checkable one drops then (BUG-000075)
        unchecked = s.kind == "judgment" and not s.checkable
        print(
            f"  {mark}  {s.kind:<9} {s.detail}"
            + (f"  ({s.source})" if s.source else "")
            + ("  [not checkable: stays listed until the next sync]" if unchecked else "")
        )
    for d in done:
        print(f"  done  {d}")
    left = [s for s in p.steps if not s.auto and not s.taken]
    if not args.apply and any(s.auto for s in p.steps):
        print(
            "Next: `catalyst migrate --apply` takes the auto steps, journaled"
            + ("; the others are yours." if left else ".")
        )
    elif left:
        print(
            f"Left to a person: {len(left)} step(s) above"
            + (f"; judgment from the migrations since kernel {p.since}." if p.since else ".")
        )
    return 0


def cmd_workspace(args) -> int:
    """`workspace init|status|upgrade|fetch` (R3.1b): a VS Code workspace's meta criterion."""
    from catalyst import workspace as ws
    from catalyst.init import git_user_name
    from module_loader import REPO_ROOT

    if args.workspace_command == "fetch":
        # never fails: what it cannot fetch, `check` reports unverified (BUG-000087)
        fetched, note = ws.fetch(Path(os.path.abspath(args.criterion)), os.environ.get(ws.TOKEN_ENV) or None)
        print(note if fetched else f"catalyst: {note}", file=sys.stdout if fetched else sys.stderr)
        return 0
    path = Path(os.path.abspath(args.file))
    try:
        if args.workspace_command == "init":
            kernel = args.kernel or (REPO_ROOT / "framework" / "kernel")
            user = args.user or git_user_name(path.parent)
            if not user:
                print("catalyst: pass --user <name> (git config user.name is not set)", file=sys.stderr)
                return EXIT_USAGE
            _, steps = ws.init(path, kernel, user, args.git_username, _identity_doc(args))
            for step in steps:
                print(f"- {step}")
            return 0
        if args.workspace_command == "upgrade":
            before, after = ws.upgrade(path, args.as_user)
            if before == after:
                print(f"the workspace criterion is at kernel {after} already, the installed catalyst's release")
            else:
                print(
                    f"the workspace criterion records kernel {after} (was {before or 'unset'}), journaled; "
                    "publish it with `catalyst --working-copy <workspace criterion> criterion push`"
                )
            return 0
        out = ws.status(path)
    except (ws.WorkspaceError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"workspace  {out['workspace']}  ({out['criterion'] or 'no criterion yet: catalyst workspace init'})")
        for row in out["folders"]:
            mark = "member" if row["member"] else ("project, not a member" if row["project"] else "no catalyst")
            print(f"  {row['folder']}  {row['project'] or ''}  [{mark}]")
    return 0


def cmd_report(args) -> int:
    from catalyst.report import build, render

    r = build(open_deployment(args), args.since)
    if args.json:
        json.dump(r, sys.stdout, indent=2)
        print()
    else:
        sys.stdout.write(render(r))
    return 0


def cmd_audit(args) -> int:
    """`catalyst audit` (R6.27): the audit pack, as data, text or a page."""
    from catalyst import audit
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    pack = audit.build(dep, load_corpus(dep))
    if args.html:
        Path(args.html).write_text(audit.render_html(pack), encoding="utf-8")
        print(f"wrote the audit pack to {args.html} ({len(pack['rules'])} rule(s)); print it for a PDF")
        return 0
    if args.json:
        json.dump(pack, sys.stdout, indent=2)
        print()
    else:
        sys.stdout.write(audit.render(pack))
    return 0


def cmd_badge(args) -> int:
    """`catalyst badge` (R6.28): a README badge as an SVG file or on stdout."""
    from catalyst import badge
    from catalyst.corpus import load_corpus

    dep = open_deployment(args)
    label, value, colour = badge.measure(dep, load_corpus(dep), args.metric)
    image = badge.svg(label, value, colour)
    if args.out:
        Path(args.out).write_text(image, encoding="utf-8")
        print(f"wrote {args.out}: {label} {value}")
    else:
        sys.stdout.write(image)
    return 0


def cmd_definition_list(args) -> int:
    from catalyst import views

    rows = views.definitions(open_deployment(args))
    if args.json:
        print(json.dumps({"definitions": rows}, indent=2))
        return 0
    for r in rows:
        print(f"{r['slug']} v{r['version'] or '?'}  {r['description'][:100]}")
    return 0


def cmd_guide(args) -> int:
    """`guide list|show|for|migrate` (fw-STRUCTURE-000039): the guides the
    installed modules ship, rendered once into the criterion and served only
    for the files they match."""
    from catalyst import guides

    dep = open_deployment(args)
    try:
        if args.guide_command == "list":
            rows = guides.entries(dep)
            if args.json:
                print(json.dumps({"guides": rows}, indent=2))
                return 0
            for r in rows:
                state = f"v{r['deployed']}" if r["deployed"] else "not rendered"
                latest = f" (v{r['latest']} available)" if r["latest"] and r["latest"] != r["deployed"] else ""
                command = f"  {r['command']}" if r["command"] else ""
                print(f"{r['name']}  {r['module']}  {state}{latest}  {', '.join(r['applies_to'])}{command}")
            return 0
        if args.guide_command == "show":
            entry, body = guides.find(dep, args.name), guides.text(dep, args.name)
            if args.json:
                print(json.dumps({**entry, "text": body}, indent=2))
            else:
                print(body, end="")
            return 0
        if args.guide_command == "for":
            rel, found = guides.for_path(dep, args.path)
            if args.json:
                print(json.dumps({"path": rel, "guides": found}, indent=2))
            else:
                print("\n".join(g["text"].rstrip("\n") for g in found) + ("\n" if found else ""), end="")
            return 0
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "migrate-definition")
        old, new = guides.migrate(dep, args.name, args.version, signer, args.intent or [])
        out = {"guide": args.name, "from": old, "to": new}
        print(json.dumps(out) if args.json else f"guide {args.name}: v{old or 0} -> v{new}")
        return 0
    except (guides.GuideError, IdError, JournalError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1


def cmd_trace(args) -> int:
    from catalyst import unrecorded
    from catalyst.corpus import load_corpus
    from catalyst.trace import trace

    dep, corpus, repo = None, None, Path(os.path.abspath(args.project)) if args.project else Path.cwd()
    if not args.pattern_only:
        dep = open_deployment(args)
        corpus, repo = load_corpus(dep), dep.project_root
    try:
        from catalyst.tiers import commit_prefixes

        checked, failures = trace(
            repo, args.range, corpus, scoped=dep is not None and not dep.standalone, prefixes=commit_prefixes(dep)
        )
        manual = []
        if corpus is not None and not dep.standalone and unrecorded.baseline_missing(dep):
            print(f"WARNING unrecorded-change: {unrecorded.MISSING_BASELINE}")
        elif corpus is not None and not dep.standalone and unrecorded.baseline(dep) is not None:
            manual = unrecorded.unrecorded_commits(repo, unrecorded.scoped(dep, [args.range]), unrecorded.recorded(dep))
    except ValueError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    for f in failures:
        print(f"ERROR   {f.sha} {f.subject[:60]!r}: {f.reason}")
    levels = [unrecorded.level_of(dep, c) for c in manual]
    for c, lvl in zip(manual, levels, strict=True):
        print(f"{'ERROR  ' if lvl == 'error' else 'WARNING'} unrecorded-change: {unrecorded.describe(c)}")
    failed = bool(failures) or "error" in levels
    print(
        f"catalyst trace {'FAILED' if failed else 'passed'}: {checked} commit(s) checked, "
        f"{len(failures)} without a trace"
        + (" (pattern only)" if corpus is None else f", {len(manual)} with unrecorded changes")
    )
    return 1 if failed else 0


def cmd_gate(args) -> int:
    """`catalyst gate`: gate (iii) of design 35 §4. Exit 1 when a commit breaks a block rule, naming each commit and
    rule (L10), or when the rules themselves are malformed; `--rules` lists them instead, and `--list` every gate
    of the deployment (REQ-000150)."""
    from catalyst import pr_gates
    from catalyst.corpus import load_corpus

    if args.list:
        others = {
            "a commit range": args.range,
            "--rules": args.rules,
            "--proposals": args.proposals,
            "--decline": args.decline,
            "--protect": args.protect,
        }
        given = [name for name, value in others.items() if value]
        if given:
            print(f"catalyst: gate --list lists every gate; it does not take {', '.join(given)}", file=sys.stderr)
            return EXIT_USAGE
    dep = open_deployment(args)
    corpus = load_corpus(dep)
    if args.list:
        from catalyst import gate_list

        everything = gate_list.listing(dep, corpus)
        print(json.dumps(everything, ensure_ascii=False) if args.json else gate_list.render(everything))
        return 1 if everything["problems"] else 0
    if args.proposals or args.decline:
        return _gate_proposals(args, dep, corpus)
    if args.protect:
        from catalyst import providers

        try:
            plan = pr_gates.protect(dep, args.branch, apply=False, up_to_date=args.up_to_date)
            if not _assented(args, plan, "Protect the product's branch?", "branch protection"):
                return NEEDS_ASSENT
            print(pr_gates.protect(dep, args.branch, apply=True, up_to_date=args.up_to_date))
        except providers.ProviderError as exc:
            print(f"catalyst: gate --protect: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.rules:
        found = pr_gates.rules(dep)
        if args.json:
            print(
                json.dumps(
                    {
                        "block": [dataclasses.asdict(r) for r in found.block],
                        "propose": [dataclasses.asdict(r) for r in found.propose],
                        "problems": found.problems,
                    }
                )
            )
        else:
            print("block (a pull request fails when a commit breaks one):")
            print("\n".join(f"  {r.describe()}" for r in found.block) or "  none")
            print("propose (a merge proposes, the artifact's owner confirms):")
            print("\n".join(f"  {r.describe()}" for r in found.propose) or "  none")
            for problem in found.problems:
                print(f"ERROR   {problem}")
        return 1 if found.problems else 0
    try:
        checked, breaches, found = pr_gates.gate(
            dep.project_root, args.range or "HEAD~1..HEAD", dep, corpus, scoped=not dep.standalone
        )
    except ValueError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    failing = [b for b in breaches if b.fails]
    failed = bool(failing or found.problems)
    if args.json:
        print(
            json.dumps(
                {
                    "passed": not failed,
                    "checked": checked,
                    "rules": [r.id for r in found.block],
                    "breaches": [dataclasses.asdict(b) for b in breaches],
                    "problems": found.problems,
                }
            )
        )
        return 1 if failed else 0
    for problem in found.problems:
        print(f"ERROR   rules: {problem}")
    for b in breaches:
        if not b.fails:
            print(f"SETTLED {b.sha} {b.subject[:60]!r}: {b.rule}: {b.reason} (settled: {b.settled})")
            continue
        print(f"ERROR   {b.sha} {b.subject[:60]!r}: {b.rule}: {b.reason}")
        if b.acknowledged:
            print(
                f"        acknowledged ({b.acknowledged}); it fails until a holder of the rule grant settles it: "
                f"`catalyst signal settle {b.sha} --how rule|dismiss`"
            )
    if found.problems:
        print("catalyst gate FAILED: the pull-request rules are malformed (`catalyst check` says the same)")
    else:
        rules = ", ".join(r.id for r in found.block) or "none"
        print(
            f"catalyst gate {'FAILED' if failed else 'passed'}: {checked} commit(s) checked against {rules}, "
            f"{len(failing)} breach(es)"
            + (f", {len(breaches) - len(failing)} settled" if len(failing) < len(breaches) else "")
        )
    return 1 if failed else 0


def _gate_proposals(args, dep, corpus) -> int:
    """`catalyst gate --proposals` and `--decline`: gate (ii) of design 35 §4 (`catalyst.pr_merges`)."""
    from catalyst import pr_merges, providers

    try:
        provider = pr_merges.product_provider(dep) if args.from_provider else None
        if args.decline:
            if not args.intent:
                raise SystemExit("catalyst: --decline needs an --intent: why the move is declined")
            from catalyst.ids import resolve_signer

            merge, artifact = args.decline
            proposal = pr_merges.find(dep, corpus, merge, artifact, args.branch, provider)
            signer = resolve_signer(dep, corpus, args.as_user, "gate")
            entry = pr_merges.decline(dep, corpus, proposal, signer, args.intent)
            print(
                json.dumps(entry, ensure_ascii=False)
                if args.json
                else f"declined: merge {proposal.short} proposes {proposal.artifact} → {proposal.to} no more"
            )
            return 0
        found = pr_merges.proposals(dep, corpus, args.branch, provider)
    except (pr_merges.MergeError, providers.ProviderError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"proposals": [{**dataclasses.asdict(p), "settle": p.settle()} for p in found]}))
        return 0
    if not found:
        print("no merge proposes a move")
    for p in found:
        owner = f", for {p.owner}" if p.owner else ""
        print(
            f"{p.artifact}: merge {p.short} ({p.subject[:60]!r}) proposes {p.status or '?'} → {p.to} [{p.rule}]{owner}"
        )
        print(f"    {'  |  '.join(p.settle())}")
    return 0


def cmd_query(args) -> int:
    """`catalyst query` (REQ-000151): exit 1, saying why, for a question that cannot be answered; 0 for one that
    nothing meets."""
    from catalyst import query
    from catalyst.corpus import load_corpus

    if args.count_by and (args.select or args.limit is not None):
        print("catalyst: query --count-by counts items; it does not take --select or --limit", file=sys.stderr)
        return EXIT_USAGE
    if args.limit is not None and args.limit < 1:
        print("catalyst: query --limit must be at least 1", file=sys.stderr)
        return EXIT_USAGE
    dep = open_deployment(args)
    select = args.select.split(",") if args.select else None
    try:
        answer = query.query(dep, load_corpus(dep), args.source, args.where, select, args.count_by, args.limit)
    except query.QueryError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(answer, ensure_ascii=False) if args.json else query.render(answer))
    return 0


def cmd_unrecorded(args) -> int:
    from catalyst import unrecorded

    dep = open_deployment(args)
    if dep.standalone:
        print("catalyst: a standalone working copy has no product history", file=sys.stderr)
        return 1
    if unrecorded.baseline(dep) is None and not args.range:
        print(
            f"catalyst: the pointer declares no `{unrecorded.BASELINE_KEY}` (migration 0.42.0); "
            "pass a range to check one",
            file=sys.stderr,
        )
        return 1
    if unrecorded.baseline_missing(dep):
        print(f"catalyst: {unrecorded.MISSING_BASELINE}", file=sys.stderr)
        return 1
    try:
        revs = unrecorded.scoped(dep, [args.range or "HEAD"])
        found = unrecorded.unrecorded_commits(dep.project_root, revs, unrecorded.recorded(dep))
    except ValueError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        json.dump(
            [
                {
                    "commit": c.sha,
                    "author": c.author,
                    "subject": c.subject,
                    "files": [{"path": p, "before": b, "after": a} for p, b, a in c.changes],
                    "waits_for_monitor": c.noted,
                }
                for c in found
            ],
            sys.stdout,
            indent=2,
        )
        print()
    else:
        for c in found:
            print(unrecorded.describe(c))
        level = "error" if args.strict else unrecorded.level(dep)
        waiting = sum(c.noted for c in found)
        note = f", {waiting} waiting for the source's monitor" if waiting else ""
        print(f"{len(found)} commit(s) with changes not in the journal{note} (checked as {level}s)")
    return 1 if any(unrecorded.level_of(dep, c, args.strict) == "error" for c in found) else 0


def _commit_signals(dep, corpus, message_file: Path, prefixes: tuple[str, ...]) -> int:
    """The commit hook's review (fw-STRUCTURE-000035, 000036): catalyst's signals written into the message — a
    commit-note for any change to the source, its warnings and breaks — and the commit stopped only by a break, and
    only for a signer holding the rule grant who did not acknowledge it (`Catalyst-Ack:`)."""
    from catalyst import signals
    from catalyst.trace import check_message

    message = message_file.read_text(encoding="utf-8")
    found = signals.review_staged(dep, corpus, message)
    if found:
        message = signals.with_signals(message, found)
        message_file.write_text(message, encoding="utf-8")
    elif check_message(message, corpus, prefixes):
        return 0  # nothing of the source changed: nothing to note, nothing catalyst stops
    breaks = [s for s in found if s.kind == "break"]
    for s in found:
        if s.kind != "note":
            print(f"catalyst: commit-{s.kind}: {s.subject + ' ' if s.subject else ''}{s.text}", file=sys.stderr)
    if not breaks:
        return 0
    try:
        from catalyst import provider

        user = provider.signer(dep)
    except Exception:  # no verified identity: nobody here can settle the break, the message carries it
        user = None
    if not signals.holds_rule_grant(user) or signals.acknowledged(message):
        print(
            "catalyst: the commit goes through with its break recorded in the message, for the holders of the rule "
            "grant to settle (`catalyst signal settle`); until they do, `catalyst gate` fails a pull request "
            "carrying it",
            file=sys.stderr,
        )
        return 0
    print(
        "catalyst: commit stopped — it breaks a rule you can settle. Either change the code, or amend the rule or "
        "create one (`/rule`), then commit again; or acknowledge the break with a `Catalyst-Ack: <why>` line in "
        "the message.",
        file=sys.stderr,
    )
    return 1


def cmd_hook(args) -> int:
    from catalyst.check import hook_stop

    if args.hook_command == "commit-msg" and args.route:
        from catalyst.trace import route

        top = Path(os.path.abspath(args.project)) if args.project else Path.cwd()
        return route(top, Path(os.path.abspath(args.message_file)), [sys.executable, sys.argv[0]])
    if args.hook_command == "commit-msg":
        from catalyst.corpus import load_corpus

        try:
            hook_dep = open_deployment(args)
            corpus = load_corpus(hook_dep)
        except OldLayout as exc:  # said, since nothing else tells that this commit was not checked
            print(f"catalyst: commit not checked: {exc}", file=sys.stderr)
            return 0
        except DeploymentNotFound:
            return 0
        git_dir = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir"], check=False, capture_output=True, text=True, encoding="utf-8"
        )
        if git_dir.returncode == 0 and (Path(git_dir.stdout.strip()) / "MERGE_HEAD").exists():
            return 0  # a merge carries its parents' trace (as in `trace`)
        from catalyst.tiers import commit_prefixes

        return _commit_signals(hook_dep, corpus, Path(args.message_file), commit_prefixes(hook_dep))
    if args.hook_command == "install":
        from catalyst import criterion as cr, trace
        from project_file import home

        dep = open_deployment(args)
        # a home deployment's commits are checked through the launcher; a legacy one through its vendored CLI
        router = str(home() / "bin" / "catalyst") if cr.in_home(dep) else None
        try:
            hook = trace.hook_path(dep.project_root)
            what = (
                f"would write {hook}: the commit-msg hook (catalyst's signals written into each source commit's "
                f"message: a commit-note, and its warnings and breaks; a break stops only a holder of the rule "
                f"grant), run through {router or '.criterion/bin/catalyst.pyz'}; nothing else changes"
            )
            if not _assented(args, what, "Install the hook?", "writing into the repository's .git"):
                return NEEDS_ASSENT
            print(f"installed {trace.install_hook(dep.project_root, router)}")
        except ValueError as exc:
            print(f"catalyst: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.hook_command == "edit":
        # after an agent's edit tool wrote a file: record it for the session's Stop hook (BUG-000098); never blocks,
        # never prints — a failure here only leaves that file attributed to no one, so it still blocks as before
        from catalyst.check import hook_input, record_edit

        try:
            data = hook_input()
            record_edit(open_deployment(_hook_project(args, data)), data)
        except Exception:  # noqa: S110 — an edit must never fail because catalyst could not record it
            pass
        return 0

    # Fail closed: Claude Code ignores every exit but 2, so a crash here must
    # block the stop (with its reason) instead of switching enforcement off.
    from catalyst.check import hook_block, hook_input

    try:
        data = hook_input()
        try:
            dep = open_deployment(_hook_project(args, data))
        except WorkingCopyMissing as exc:
            return hook_block(f"catalyst: {exc}", args.format)
        except DeploymentNotFound:
            return 0
        return hook_stop(dep, data, strict=args.strict, fmt=args.format)
    except Exception as exc:
        return hook_block(f"catalyst hook stop crashed — {type(exc).__name__}: {exc}", args.format)


def _hook_project(args, data: dict):
    """The project a hook runs for: --project, else the directory the agent
    names in the hook's input (`cwd`; Cursor's `workspace_roots`), else ours."""
    if args.project or getattr(args, "working_copy", None):
        return args
    roots = data.get("workspace_roots")
    named = data.get("cwd") or (roots[0] if isinstance(roots, list) and roots else None)
    if isinstance(named, str) and named:
        args.project = Path(named)
    return args


NEEDS_ASSENT = 3  # exit code: nothing done, the user's assent is needed (INV-4)


def _assented(args, what: str, ask: str = "Publish?", act: str = "publishing") -> bool:
    """INV-4: never push without the user's assent. `--yes` carries it; an
    interactive terminal asks; anywhere else (an agent, CI) the preview is
    printed and nothing happens — the agent shows it to the user and re-runs
    with --yes once they agree. `ask` and `act` name what is asked for."""
    if getattr(args, "yes", False):
        return True
    print(what)
    if sys.stdin.isatty():
        return input(f"{ask} [y/N] ").strip().lower() in ("y", "yes")
    print(
        f"catalyst: {act} needs the user's assent (INV-4): show them the above, then re-run with --yes",
        file=sys.stderr,
    )
    return False


def _answers(args) -> dict[str, str]:
    """The answers given on the command line, by question code."""
    from catalyst.shared_merge import DISPUTED, SHARED

    taken, disputed = set(args.take_shared or ()), set(args.dispute or ())
    if both := taken & disputed:
        raise SystemExit(f"catalyst: {', '.join(sorted(both))}: take the shared version or dispute it, not both")
    return {**dict.fromkeys(taken, SHARED), **dict.fromkeys(disputed, DISPUTED)}


def _wrong_together(found: list[dict]) -> None:
    """Say what is wrong only since this work met the others' (FR-000630), and which case names it."""
    for one in found:
        case = f"{one['case']} names both changes" if one["case"] else one.get("why") or "no case"
        print(f"fine alone, wrong together with work published meanwhile: {one['problem']} ({case})")


def _landed_together(look, github: bool = False) -> None:
    """Say what merges on the shared branch made wrong together, each a warning on a GitHub run."""
    for clash in look.clashes:
        said = f"fine alone, wrong together since merge {clash.merge.commit[:10]} ({clash.author}): {clash.problem}"
        print(f"::warning::{said}" if github else said)
    if look.clashes and not github:
        print("`catalyst criterion combined --open` opens a case for each, which a person decides")
    if look.left_out:
        print(f"{look.left_out} earlier merge(s) not looked at")


def _look_after_sync(dep, old: str) -> None:
    """What the merges a sync brought in made wrong. The sync is done: a failure here is only said."""
    from catalyst import combined
    from catalyst.criterion import CriterionError

    try:
        _landed_together(combined.on_sync(dep, old))
    except (CriterionError, OSError) as exc:
        print(f"catalyst: the merges brought in were not looked at ({exc})")


def _by_hand(args, share, signer: dict) -> str:
    """For a push's preview: what of it the signer decides by a role, and what others decide (FR-000640). Empty where
    the merge table is off, and with `--yes`, which shows no preview."""
    from catalyst.edit import shown

    found = [] if args.yes else share.by_hand(signer)
    lines = []
    for one in found:
        if one.decided:
            by = ", ".join(sorted({r for roles in one.decided.values() for r in roles}))
            lines.append(f"  {one.entity}: {', '.join(map(shown, one.decided))}, decided as {by}")
    waiting = [f"  {one.entity}: {one.waiting()}: becomes a proposal with --propose" for one in found if one.waits_for]
    if waiting and share.driver == "git":
        waiting.append(
            "  (without a server this is advice: who may push to the repository can publish without catalyst)"
        )
    return "".join(f"\n{line}" for line in [*lines, *waiting])


def _asking(args, act, undone: str = "nothing was published"):
    """`act` (a push or a pull), given the answers, asking about each part both sides changed (law L4: the person's to say): on a
    terminal one by one; anywhere else they are printed for the user, nothing is done, and this returns None."""
    from catalyst.by_hand import PROPOSE, NotDecidedError
    from catalyst.shared_merge import DISPUTED, SHARED, UnansweredError

    answers = _answers(args)
    if getattr(args, "propose", False):
        answers[PROPOSE] = "yes"
    while True:
        try:
            return act(answers)
        except NotDecidedError as exc:
            print("changed here, and decided by others:")
            for f in exc.findings:
                print(f"  {f.entity}: {f.waiting()}")
            if sys.stdin.isatty():
                if input("make these a proposal for them, and publish the rest? [y/N] ").strip().lower() == "y":
                    answers[PROPOSE] = "yes"
                    continue
                print(f"catalyst: {undone}", file=sys.stderr)
                return None
            print(
                f"catalyst: {undone}. Show the user the above, then re-run with `--propose` once they agree: each "
                "becomes a proposal for who decides it, and the rest is published",
                file=sys.stderr,
            )
            return None
        except UnansweredError as exc:
            for q in exc.questions:
                print(f"{q.title}: changed on both sides  [{q.code}]\n{q.show()}")
                if sys.stdin.isatty():
                    said = input("keep the [s]hared version, [d]ispute it, or stop? [s/d/N] ").strip().lower()
                    if said not in ("s", "d"):
                        print(f"catalyst: {undone}", file=sys.stderr)
                        return None
                    answers[q.code] = SHARED if said == "s" else DISPUTED
            if not sys.stdin.isatty():
                print(
                    f"catalyst: {undone}. Each part above is the user's to answer for, never an agent's "
                    "(law L4): show them both versions, then re-run with `--take-shared <code>` (the shared version "
                    "stands) or `--dispute <code>` (it stands until a person decides the RECON- case holding both)",
                    file=sys.stderr,
                )
                return None


def _add_answers(q) -> None:
    """The options that answer for a part both sides changed."""
    q.add_argument(
        "--take-shared",
        action="append",
        metavar="CODE",
        help="the user's answer for a part both sides changed: the shared version stands (repeatable)",
    )
    q.add_argument(
        "--dispute",
        action="append",
        metavar="CODE",
        help="the user's answer for a part both sides changed: open a case holding both versions (repeatable)",
    )


def _ask_url(exc) -> str:
    """Ask for the criterion repository's URL on an interactive terminal;
    elsewhere (an agent, CI) the error stands and names --url."""
    if not sys.stdin.isatty():
        raise exc
    print(f"catalyst: {exc}", file=sys.stderr)
    url = input("publish the criterion to which repository URL? (empty to stay local): ").strip()
    if not url:
        from catalyst.criterion import CriterionError

        raise CriterionError("no URL given: nothing changed, the deployment stays local")
    return url


def cmd_analysis(args) -> int:
    from catalyst import analysis as an, journal
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    dep = open_deployment(args)
    corpus = load_corpus(dep)
    sub = args.analysis_command

    def signer():
        return resolve_signer(dep, corpus, getattr(args, "as_user", None), "run-analysis")

    def journaled(ctx, action: str, intent: str, who: dict) -> None:
        journal.append(
            dep,
            journal.AppendRequest(
                command=f"catalyst analysis {sub}",
                action=action,
                artifact=ctx.art.id,
                targets=[],
                intent=[intent],
                files=[str(f) for f in an.files_of(ctx)],
                actor=str(who.get("git_username") or who.get("name")),
                allow_unchanged=True,
            ),
        )

    def answer(analysis_id: str, result: dict, warnings: list[str] | None = None) -> int:
        """`--json` (REQ-000121): what the verb did, and the analysis as it now stands."""
        after = an.context(dep, analysis_id)
        print(
            json.dumps(
                {
                    "verb": sub,
                    "id": after.art.id,
                    "phase": an.phase(after.art),
                    "warnings": warnings or [],
                    "result": result,
                    "analysis": an.report(after),
                },
                indent=2,
            )
        )
        return 0

    def read_json(path: str):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise an.AnalysisError(f"cannot read {path}: {exc}") from exc

    if sub == "start":
        who = signer()
        ctx = an.start(dep, args.scope, args.mode, who, args.name, args.passes)
        inv = ctx.load("inventory.json")
        single = inv["passes"] == 1
        journaled(
            ctx,
            "create",
            f"{args.mode} analysis of {' '.join(inv['scope'])}" + (", single-pass" if single else ""),
            who,
        )
        if args.json:
            return answer(
                ctx.art.id,
                {
                    "files": len(inv["files"]),
                    "code_state": inv["code_state"],
                    "passes": inv["passes"],
                    "scope": inv["scope"],
                    "mode": args.mode,
                },
            )
        print(
            f"{ctx.art.id}: {len(inv['files'])} file(s) at {inv['code_state'][:10]}; "
            + (
                f"single-pass: record the pass with `catalyst analysis record {ctx.art.id} --pass A <file>`"
                if single
                else f"record two independent passes with `catalyst analysis record {ctx.art.id} --pass A|B <file>`"
            )
        )
        return 0
    if sub == "list":
        rows = an.summaries(dep, corpus)
        if args.json:
            print(json.dumps({"analyses": rows}, indent=2))
            return 0
        for r in rows:
            print(
                f"{r['id']}  {r['phase']:<11} {r['passes']} pass{'es' if r['passes'] == 2 else ''}  "
                f"{r['decided']}/{r['findings']} decided  {r['title']}"
            )
        if not rows:
            print("no analysis yet (`catalyst analysis start`)")
        return 0
    ctx = an.context(dep, args.id, corpus)
    if sub == "status" and args.json:
        print(json.dumps(an.report(ctx), indent=2))
        return 0
    if sub == "status":
        d, r = ctx.load("diff.json"), ctx.load("reconciled.json")
        decided = (ctx.load("decisions.json") or {}).get("decisions", {})
        print(f"{ctx.art.id}: {an.phase(ctx.art)} ({ctx.art.get('Mode')}; {ctx.art.get('Scope')})")
        if an.passes_of(ctx) == 1:
            print(f"passes:    single-pass; A {'recorded' if ctx.load('A.json') else '—'}")
        else:
            print(
                f"passes:    A {'recorded' if ctx.load('A.json') else '—'}, "
                f"B {'recorded' if ctx.load('B.json') else '—'}"
            )
        if d:
            print(
                f"diff:      {len(d['agreed'])} agreed, {len(d['conflicting'])} conflicting, "
                f"{len(d['a_only'])} A-only, {len(d['b_only'])} B-only"
            )
        if r:
            print(f"decisions: {len(decided)}/{len(r['findings'])} findings decided")
        for problem in an.problems(ctx):
            print(f"PROBLEM   {problem}")
        return 0
    who = signer()
    if sub == "record":
        warnings = an.record(ctx, args.which, read_json(args.file), replace=args.replace)
        journaled(ctx, "update", f"pass {args.which.upper()} recorded", who)
        if args.json:
            return answer(ctx.art.id, {"pass": args.which.upper(), "replaced": bool(args.replace)}, warnings)
        for w in warnings:
            print(f"WARNING   {w}")
        print(f"pass {args.which.upper()} recorded for {ctx.art.id}")
        return 0
    if sub == "diff":
        d = an.run_diff(ctx)
        journaled(an.context(dep, ctx.art.id), "update", "passes matched for reconciliation", who)
        if args.json:
            counts = ("agreed", "conflicting", "a_only", "b_only")
            return answer(ctx.art.id, {k: len(d[k]) for k in counts})
        print(
            f"{len(d['agreed'])} agreed, {len(d['conflicting'])} conflicting, {len(d['a_only'])} A-only, "
            f"{len(d['b_only'])} B-only — reconcile every one (`catalyst analysis reconcile`)"
        )
        return 0
    if sub == "reconcile":
        an.reconcile(ctx, read_json(args.file))
        journaled(an.context(dep, ctx.art.id), "update", "reconciled list accepted: every finding accounted for", who)
        n = len(an.context(dep, ctx.art.id).load("reconciled.json")["findings"])
        if args.json:
            return answer(ctx.art.id, {"findings": n})
        print(f"{n} reconciled finding(s): each needs the user's decision (`catalyst analysis decide`)")
        return 0
    if sub == "decide":
        an.decide(ctx, args.finding, args.verdict, who, args.artifact, args.reason)
        journaled(
            ctx,
            "update",
            f"finding {args.finding}: {args.verdict}" + (f" as {args.artifact}" if args.artifact else ""),
            who,
        )
        if args.json:
            return answer(
                ctx.art.id, {"finding": args.finding, "verdict": args.verdict, "artifact": args.artifact or None}
            )
        print(f"{args.finding}: {args.verdict}" + (f" → {args.artifact}" if args.artifact else ""))
        return 0
    if sub == "close":
        counts = an.close(ctx)
        journaled(an.context(dep, ctx.art.id), "close", "every finding decided; accepted ones exist", who)
        if args.json:
            return answer(ctx.art.id, {"counts": counts})
        print(
            f"{ctx.art.id} closed: "
            + (
                ", ".join(f"{k} {c['accept']}/{c['accept'] + c['reject']} accepted" for k, c in sorted(counts.items()))
                or "no findings"
            )
        )
        return 0
    an.abandon(ctx, args.reason)
    journaled(an.context(dep, ctx.art.id), "close", f"abandoned: {args.reason}", who)
    if args.json:
        return answer(ctx.art.id, {"reason": args.reason})
    print(f"{ctx.art.id} abandoned")
    return 0


def _criterion_combined(args, dep) -> int:
    """`criterion combined`: what pull requests merged one after the other made wrong; `--open` opens the cases."""
    from catalyst import combined

    look = combined.Look(dep, combined.merges(dep.root, "HEAD", args.since or ""))
    if args.open:
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "share")
        found = look.open_cases(signer, "catalyst criterion combined")
    else:
        found = [clash.told() for clash in look.clashes]
    if args.json:
        print(json.dumps({"found": found, "merges_left_out": look.left_out}, indent=2, ensure_ascii=False))
    elif args.open:
        _wrong_together(found)
        if any(one["case"] for one in found):
            print("`catalyst criterion push` publishes them")
    else:
        _landed_together(look, github=os.environ.get("GITHUB_ACTIONS") == "true")
    if not found and not args.json:
        print("nothing that merges made wrong together is left without a case")
    return 1 if any(args.open and not one["case"] for one in found) else 0


def cmd_criterion(args) -> int:
    from catalyst import criterion as cr

    sub = args.criterion_command
    if sub == "join":
        start = Path(os.path.abspath(args.project)) if args.project else Path.cwd()
        project = project_file.find_up(start)
        if project is None:
            raise DeploymentNotFound(f"no catalyst.toml (or legacy *.catalyst pointer) at or above {start}")
        try:
            head = cr.join(project, args.url)
        except cr.NeedsURL as exc:
            head = cr.join(project, _ask_url(exc))
        print(f"joined: .criterion at {head}")
        if cr.is_submodule(project):
            print("Commit the product repository's staged changes (if any) when ready.")
        return 0
    dep = open_deployment(args)
    if sub == "status":
        st = cr.status(dep, fetch=args.fetch)
        print(
            f"mode:     {st.mode}\nremote:   {st.remote or '(none)'}\nshared:   {st.branch}\n"
            f"branch:   {st.current or '(detached)'}\nchanges:  {len(st.dirty)} uncommitted"
        )
        if st.ahead is not None:
            print(f"vs shared: {st.ahead} ahead, {st.behind} behind")
        return 0
    if sub == "create":
        if args.url and not _assented(args, f"publish this criterion to {args.url} (shared branch {args.branch})"):
            return NEEDS_ASSENT
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), getattr(args, "as_user", None), "share")
        for note in cr.create(dep, args.url, args.branch, cr.CI_TEMPLATE, signer=signer):
            print(f"- {note}")
        if not cr.is_workspace(dep):
            print("Commit the product repository's staged changes when ready.")
        return 0
    if sub in ("push", "sync"):
        # a local-only deployment is published first, to the URL given or asked for
        url, typed = args.url, False
        while True:
            try:
                publishing = url and not cr.remote_url(dep.root)
                if publishing and not typed and not _assented(args, f"publish this criterion to {url}"):
                    return NEEDS_ASSENT
                dep, published = cr.ensure_remote(dep, url)
                break
            except cr.NeedsURL as exc:
                url, typed = _ask_url(exc), True  # typed at the prompt: the user's assent
        for note in published:
            print(f"- {note}")
        if published:
            print("Published: commit the product repository's staged changes when ready.")
    if sub == "push":
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "share")
        pv = cr.preview(dep)
        if pv.empty:
            print(pv.describe())
            return 0
        from catalyst.store import GitShare

        if not _assented(args, pv.describe() + _by_hand(args, GitShare(dep), signer)):
            return NEEDS_ASSENT
        res = _asking(args, lambda answers: cr.push(dep, signer, args.message, open_pr=not args.no_pr, answers=answers))
        if res is None:
            return NEEDS_ASSENT
        for case in res.cases:
            print(f"{case} holds the versions you dispute: the shared one stands until it is decided")
        for case in res.proposed:
            print(f"{case} proposes what others decide of your changes")
        _wrong_together(res.together)
        if res.commits == 0:
            print("nothing to push: the working copy matches the shared branch")
            return 0
        if res.direct:
            print(
                f"landed {res.commits} commit(s) on {res.branch}, with no pull request (IAM/landing.json "
                "`pull_requests: false`)" + (f" (regenerated {', '.join(res.regenerated)})" if res.regenerated else "")
            )
            return 0
        print(
            f"pushed {res.commits} commit(s) to {res.branch}"
            + (f" (regenerated {', '.join(res.regenerated)})" if res.regenerated else "")
        )
        print(
            f"pull request: {res.pr}"
            if res.pr
            else f"open a pull request from {res.branch} into {cr.shared_branch(dep)}"
            + (f" ({res.pr_note})" if res.pr_note else "")
        )
        return 0
    if sub == "sync":
        old = cr.run(dep.root, "rev-parse", "-q", "--verify", "HEAD", check=False).stdout.strip()
        print(f"working copy at {cr.sync(dep)} (shared branch {cr.shared_branch(dep)})")
        _look_after_sync(open_deployment(args), old)
        if not dep.standalone and cr.is_submodule(dep.project_root):
            print("the product repository's .criterion pointer moved: commit it to pin these rules")
        return 0
    if sub == "combined":
        return _criterion_combined(args, dep)
    if sub == "integrity":
        problems = cr.integrity(dep.root, args.head, args.parent or None)
        for p in problems:
            print(f"ERROR   {p}")
        print(f"catalyst criterion integrity {'FAILED' if problems else 'passed'}: {len(problems)} missing")
        return 1 if problems else 0
    if not _assented(args, cr.protect(dep, apply=False), "Protect the shared branch?", "branch protection"):
        return NEEDS_ASSENT
    print(cr.protect(dep, apply=True))
    return 0


def cmd_share(args) -> int:
    """The criterion's sharing driver, whichever it is (roadmaps R3.2, R3.6)."""
    from catalyst import store

    if args.share_command == "join":
        start = Path(os.path.abspath(args.project)) if args.project else Path.cwd()
        project = project_file.find_up(start)
        if project is None:
            raise DeploymentNotFound(f"no catalyst.toml (or legacy *.catalyst pointer) at or above {start}")
        print(f"joined: the criterion is at {store.join(project, args.url)} (catalyst where)")
        return 0
    if args.share_command == "login":
        from catalyst import serve

        token = args.token or sys.stdin.readline().strip()
        if not token:
            raise SystemExit("catalyst: no token given (--token, or one line on stdin)")
        print(f"token for {args.url} saved in {serve.save_token(args.url, token)}")
        return 0
    dep = open_deployment(args)
    from catalyst import joshi

    if args.share_command == "create" and args.driver == "serve" and joshi.active(dep):
        print(
            "catalyst: a single-user criterion is never served: `catalyst serve` is for several people "
            "(fw-IDENTITY-000016); share it through git, or `catalyst identity multi` first",
            file=sys.stderr,
        )
        return 1
    if args.share_command == "create":
        where = (
            args.url
            if args.driver == "serve"
            else f"{args.url} (shared branch {args.branch}); catalyst.toml records it and is staged in the project, "
            "not committed"
        )
        if not _assented(args, f"publish this criterion to {where}"):
            return NEEDS_ASSENT
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        signer = resolve_signer(dep, load_corpus(dep), args.as_user, "share")
        if args.driver == "serve":
            from catalyst import serve

            notes = serve.create(dep, args.url, signer)
        else:
            notes = store.create(dep, args.url, args.branch, protect=args.protect, signer=signer)
        for note in notes:
            print(f"- {note}")
        return 0
    share = store.share_for(dep)
    if args.share_command == "info":
        info = share.info()
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            print(f"driver:   {info['driver']}\nlocation: {info.get('location') or '(not shared)'}")
            if info.get("branch"):
                print(f"branch:   {info['branch']}")
            print(f"can:      {', '.join(info['capabilities']) or '(nothing: local only)'}")
        return 0
    if args.share_command == "status":
        st = share.status(fetch=args.fetch)
        if args.json:
            print(json.dumps(st.as_dict(), indent=2))
            return 0
        print(f"driver:   {st.driver}" + (f" ({st.mode})" if st.mode else ""))
        print(f"location: {st.location or '(not shared)'}")
        if st.branch:
            print(f"branch:   {st.branch}")
        print(f"changes:  {len(st.dirty)} not published")
        if st.ahead is not None:
            print(f"vs shared: {st.ahead} ahead, {st.behind} behind")
        return 0
    if args.share_command == "pull":
        from catalyst import criterion as cr
        from catalyst.corpus import load_corpus
        from catalyst.ids import resolve_signer

        sign = lambda: resolve_signer(dep, load_corpus(dep), getattr(args, "as_user", None), "share")  # noqa: E731
        old = cr.run(dep.root, "rev-parse", "-q", "--verify", "HEAD", check=False).stdout.strip()
        at = _asking(args, lambda answers: share.pull(sign, answers), "the pull stopped, no file changed")
        if at is None:
            return NEEDS_ASSENT
        for case in getattr(share, "cases", ()):
            print(f"{case} holds the versions you dispute: the shared one stands until it is decided")
        print(f"criterion at {at} ({share.driver})")
        if share.driver == "git":
            _look_after_sync(open_deployment(args), old)
        return 0
    from catalyst.corpus import load_corpus
    from catalyst.ids import resolve_signer

    signer = resolve_signer(dep, load_corpus(dep), args.as_user, "share")
    pv = share.preview()
    if pv.empty:
        if args.json:  # what a push of nothing prints (spec/share-push.schema.json)
            print(json.dumps({"branch": None, "commits": 0, "pull_request": None, "regenerated": []}, indent=2))
        else:
            print(pv.describe())
        return 0
    if not _assented(args, pv.describe() + _by_hand(args, share, signer)):
        return NEEDS_ASSENT
    res = _asking(args, lambda answers: share.push(signer, args.message, open_pr=not args.no_pr, answers=answers))
    if res is None:
        return NEEDS_ASSENT
    if not args.json:
        for case in res.get("cases") or ():
            print(f"{case} holds the versions you dispute: the shared one stands until it is decided")
        for case in res.get("proposed") or ():
            print(f"{case} proposes what others decide of your changes")
        _wrong_together(res.get("together") or [])
    if args.json:
        print(json.dumps(res, indent=2))
    elif not res["commits"]:
        print("nothing to publish: the criterion matches its shared copy")
    elif res.get("seq") is not None:
        print(f"published {res['commits']} file(s) as batch {res['seq']} ({share.driver})")
    else:
        print(f"published {res['commits']} commit(s) on {res['branch']} ({share.driver})")
        if res.get("pull_request"):
            print(f"pull request: {res['pull_request']}")
        elif not args.no_pr:
            why = res.get("pull_request_note")
            print(
                f"no pull request was opened{f' ({why})' if why else ''}: open one from {res['branch']} into "
                f"{share.info().get('branch')}, or run `catalyst share push` again"
            )
    return 0


def cmd_serve(args) -> int:
    """`catalyst serve` (roadmap R3.9): run the server, or manage its tokens
    on the server's host."""
    from catalyst import serve

    db = Path(args.db) if args.db else serve.default_db()
    if args.serve_command == "key":
        return _serve_key(serve, db, args)
    if args.serve_command == "members":
        return _serve_members(serve, db, args)
    if args.serve_command == "landing":
        return _serve_landing(serve, db, args)
    if args.serve_command == "token":
        app = serve.Server(db)
        if args.action == "list":
            for t in app.tokens():
                print(
                    f"{t['id']:>4}  {t['userid']}  issued {t['created']}"
                    + (f"  revoked {t['revoked']}" if t["revoked"] else "")
                )
            return 0
        if not args.who:
            raise SystemExit(
                f"catalyst: serve token {args.action} needs {'a userid' if args.action == 'issue' else 'a token number'}"
            )
        if args.action == "issue":
            number, token = app.issue(args.who)
            print(f"token {number} for {args.who} (shown once; give it to them for `catalyst share login`):\n{token}")
            return 0
        if not args.who.isdigit() or not app.revoke(int(args.who)):
            raise SystemExit(f"catalyst: no active token {args.who}")
        print(f"token {args.who} revoked")
        return 0
    if args.static and not args.local:
        raise SystemExit("catalyst: --static goes with --local: a page is served beside one project's criterion")
    if args.local:
        if args.host != "127.0.0.1":
            raise SystemExit("catalyst: serve --local listens on 127.0.0.1 only")
        project = Path(os.path.abspath(args.project)) if args.project else Path.cwd()
        try:
            server, token = serve.make_local(
                project, args.port or 0, static=args.static, origins=tuple(args.allow_origin or ())
            )
        except serve.ServeError as exc:
            raise SystemExit(f"catalyst: {exc}") from None
        url = f"http://127.0.0.1:{server.server_address[1]}"
        line = serve.start_line(url, token, os.getpid(), args.static is not None)
        print(json.dumps(line), flush=True)  # the client reads this line
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    tokens = None
    if args.identity_issuer:
        secret = os.environ.get("CATALYST_IDENTITY_API_SECRET")
        if not secret:
            raise SystemExit(
                "catalyst: --identity-issuer needs the API client's secret in CATALYST_IDENTITY_API_SECRET"
            )
        tokens = serve.ProviderTokens(args.identity_issuer, args.identity_api_client, secret)
    try:
        server = serve.make_server(
            db, args.host, args.port or 8765, tuple(args.allow_origin or ()), tokens, args.criterion
        )
    except serve.ServeError as exc:
        raise SystemExit(f"catalyst: {exc}") from None
    served = server.RequestHandlerClass.app.criterion  # type: ignore[attr-defined]
    serve.start_fingerprints(server.RequestHandlerClass.app)  # type: ignore[attr-defined]
    from catalyst import serve_landing

    serve_landing.start(server.RequestHandlerClass.app)  # type: ignore[attr-defined]
    named = f" (criterion {served})" if served else ""
    print(f"catalyst serve: {db}{named} on http://{args.host}:{server.server_address[1]} (Ctrl-C stops it)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _host_identity(app) -> tuple[dict, str, object]:
    """The identity running a host command against a server's database: whoever is logged in to the served
    criterion's provider here, else this host's system account; (actor, issuer, the system account's backend)."""
    from catalyst import provider, serve as served

    try:
        _, dep, _ = app.loaded()
    except served.ServeError as exc:
        raise SystemExit(f"catalyst: {exc}: push the criterion to this server first") from None
    doc = provider.pointer(dep)
    if doc is None or not doc.get("issuer"):
        raise SystemExit("catalyst: the served criterion has no identity provider (IAM/identity.json)")
    try:
        who = provider.verify(doc)
    except provider.ProviderError as exc:
        raise SystemExit(f"catalyst: {exc}") from None
    entry = provider.find(provider.ledger(dep.root), who.issuer, who.subject) or {}
    actor = {"name": who.username, "userid": str(entry.get("userid") or ""), "grants": list(who.grants)}
    backend = provider.system_backend(str(doc["issuer"]))
    if backend is None:
        raise SystemExit(
            "catalyst: this host has no catalyst-users system account for that provider (`catalyst-users setup`)"
        )
    return actor, str(doc["issuer"]), backend


def _serve_landing(serve, db: Path, args) -> int:
    """`catalyst serve landing`: where the server lands what it accepted, and the landings (design 33,
    fw-STRUCTURE-000024), on the server's host."""
    from catalyst import serve_landing

    app = serve.Server(db, members=False)
    out: Any
    try:
        if args.action == "connect":
            if not args.target:
                raise SystemExit("catalyst: serve landing connect needs the criterion repository's URL")
            plan = (
                f"land {db}'s accepted changes in {args.target} (branch {args.branch}, forge {args.forge}"
                f"{' at ' + args.api if args.api else ''}, credential "
                f"{args.name}{', its token read by ' + repr(args.token_command) if args.token_command else ''}), "
                "as the criterion's landing policy allows"
            )
            if not args.yes:
                print(f"would {plan}\n(re-run with --yes: the server will push to that repository, INV-4)")
                return 3
            out = serve_landing.Lander.connect(
                app, args.target, args.forge, args.token_command, args.name, args.branch, args.api
            )
            print(json.dumps(out) if args.json else f"connected: {plan}")
            return 0
        lander = serve_landing.Lander(app)
        if args.action == "tick":
            out = lander.tick()
        elif args.action == "list":
            out = lander.list()
        else:
            if not args.target or not args.target.isdigit():
                raise SystemExit("catalyst: serve landing retry needs a landing's number")
            out = {"retried": int(args.target), "batches": lander.retry(int(args.target))}
    except (serve_landing.LandingError, serve.ServeError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if args.action == "list":
        for row in out:
            where = f" {row.get('url')}" if row.get("url") else ""
            print(
                f"{row.get('id') or '-':>4}  {row['state']:<15} batches {row['batches']}{where}  {row.get('note') or ''}"
            )
        return 0
    if args.action == "retry":
        print(f"landing {out['retried']}: batches {out['batches']} held again")
        return 0
    for key in ("landed", "merged", "waiting", "conflicts"):
        for row in out.get(key) or []:
            print(f"{key}: landing {row['id']} {row['state']} {row.get('url') or ''} {row.get('note') or ''}".rstrip())
    if out.get("taken_in"):
        print(f"taken in: the shared branch, as batch {out['taken_in']}")
    for err in out.get("errors") or []:
        print(f"catalyst: {err}", file=sys.stderr)
    return 1 if out.get("errors") else 0


def _serve_key(serve, db: Path, args) -> int:
    """`catalyst serve key`: the master key (fw-IDENTITY-000013), on the server's host."""
    import json as _json

    from catalyst import membership

    app = serve.Server(db, members=False)
    try:
        if args.action == "init":
            app.init_key(args.key_command)
            print(
                "master key recorded: "
                + ("read by its command" if args.key_command else "kept in this host's keychain")
            )
            return 0
        if args.action == "escrow":
            if not args.holder or not args.threshold or not args.out:
                raise SystemExit("catalyst: serve key escrow needs --holder (repeatable), --threshold and --out")
            shares = app.escrow(list(args.holder), int(args.threshold))
            args.out.mkdir(parents=True, exist_ok=True)
            for share in shares:
                path = args.out / f"{share['holder']}.share"
                fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    _json.dump(share, fh)
                print(
                    f"share for {share['holder']}: {path} (give it to them alone; any {args.threshold} recover the key)"
                )
            return 0
        if not args.share:
            raise SystemExit("catalyst: serve key recover needs --share FILE for each holder present")
        shares = [_json.loads(p.read_text(encoding="utf-8")) for p in args.share]
        res = app.break_glass(shares, [str(s.get("holder")) for s in shares], args.reason or "the Admin is unreachable")
        print(
            f"master key recovered and replaced (batch {res['seq']}); every share is void: `catalyst serve key escrow` again"
        )
        return 0
    except (serve.ServeError, membership.MembershipError) as exc:
        raise SystemExit(f"catalyst: {exc}") from None


def _serve_members(serve, db: Path, args) -> int:
    """`catalyst serve members`: open the ledger, check it, or write its fingerprint now (design 32), on the host."""
    import json as _json

    from catalyst import membership

    if args.action == "open":
        app = serve.Server(db, members=False)
        actor, issuer, backend = _host_identity(app)
        if "cmd:*" not in actor["grants"]:
            raise SystemExit("catalyst: only the Admin opens a criterion's membership ledger")
        if not app.criterion:
            raise SystemExit("catalyst: start this server once with --criterion NAME first")
        current = sorted(backend.members(app.criterion, system=True))
        if not args.yes:
            print(f"opening {app.criterion}'s membership ledger adopts the provider's current members:")
            for name in current or ["(none)"]:
                print(f"  {name}")
            print("re-run with --yes once the Admin agrees")
            return NEEDS_ASSENT
        res = app.open_ledger(
            {"name": actor["name"], "userid": actor["userid"]},
            issuer,
            current,
            args.reason or "the criterion's membership ledger opened",
            backend,
        )
        print(
            f"{app.criterion}'s membership ledger is open: {len(current)} member(s) adopted; fingerprint batch {res['seq']}"
        )
        return 0
    try:
        app = serve.Server(db)
    except serve.ServeError as exc:
        raise SystemExit(f"catalyst: {exc}") from None
    if args.action == "fingerprint":
        res = app.fingerprint()
        print(f"fingerprint written (batch {res['seq']})")
        return 0
    try:
        findings = app.members_check()
    except (serve.ServeError, membership.MembershipError) as exc:
        raise SystemExit(f"catalyst: {exc}") from None
    if args.json:
        print(_json.dumps({"criterion": app.criterion, "findings": findings}, indent=2))
    else:
        for f in findings:
            print(f"ERROR   membership: {app.criterion}: {f}")
        print(f"catalyst serve members check {'FAILED' if findings else 'passed'}: {len(findings)} finding(s)")
    return 1 if findings else 0


def cmd_members(args) -> int:
    """`catalyst members`: a served criterion's members, through its server (design 32). A criterion shared
    without a server has admins only (§2.10)."""
    from catalyst import serve

    dep = open_deployment(args)
    if (dep.pointer or {}).get("share") != "serve":
        raise SystemExit(
            "catalyst: this criterion is not shared through a server, so it has admins only: members need its "
            "`catalyst serve` (design 32 §2.10)"
        )
    from catalyst import joshi

    if joshi.active(dep):  # a single-user criterion is never served: this is a pointer edited by hand
        raise SystemExit(
            "catalyst: this criterion is single-user (fw-IDENTITY-000016): its one member is its jōshi; "
            "`catalyst identity multi` moves it to catalyst-users"
        )
    client = serve.ServeShare(dep).client()
    try:
        if args.action == "list":
            out = client.call("GET", "/members")
        else:
            if not args.member:
                raise SystemExit(f"catalyst: members {args.action} needs the person's username")
            out = client.call("POST", "/members", {"op": args.action, "member": args.member, "reason": args.reason})
    except serve.ServeError as exc:
        raise SystemExit(f"catalyst: {exc}") from None
    if args.json:
        print(json.dumps(out, indent=2))
    elif args.action == "list":
        print("\n".join(out.get("members") or []) or "(no members)")
    else:
        verb = {"add": "added", "remove": "removed", "adopt": "adopted"}[args.action]
        print(f"{verb} {out['member']} ({out['criterion']}, ledger entry {out['seq']})")
    return 0


def _identity_doc(args) -> dict | None:
    """The pointer to catalyst-users that `--identity-issuer` and its companions describe; without them, the provider
    this machine's catalyst-users is set up for (its connection settings only, never its admin or password command);
    else None."""
    if not getattr(args, "identity_issuer", None):
        from catalyst.identity import config as users_config
        from catalyst.identity.errors import CatalystUsersError

        try:
            settings = users_config.read_settings()
        except CatalystUsersError:
            return None
        if settings is None:
            return None
        from catalyst.provider import normalised

        return normalised({"provider": settings["type"], **(settings.get("provider") or {})})
    doc = {"provider": "keycloak", "issuer": args.identity_issuer.rstrip("/")}
    if args.identity_client:
        doc["client"] = args.identity_client
    if args.catalyst_client:
        doc["catalyst_client"] = args.catalyst_client
    return doc


def cmd_init(args) -> int:
    import tempfile

    from catalyst.bundle import default_kernel

    with tempfile.TemporaryDirectory() as tmp:
        # no --kernel: this checkout's, else the one this catalyst.pyz carries (REQ-000106)
        kernel = args.kernel or default_kernel(Path(tmp))
        if kernel is None or not (kernel / "rules-of-rules.template.md").is_file():
            print("catalyst: pass --kernel <framework/kernel of a catalyst checkout or release>", file=sys.stderr)
            return EXIT_USAGE
        return _init(args, kernel)


def _on_off(value: str | None) -> bool | None:
    """A gate flag's `on` / `off`, None when not given."""
    return None if value is None else value == "on"


def cmd_setup(args) -> int:
    """`catalyst setup`: the machine's repository provider, as the profile's default (design 35 §3); the local
    choice starts Forgejo in Docker. Checks first, proposes what is missing (exit 3), applies it with --yes."""
    from catalyst import setup
    from catalyst.local_server import LocalServerError
    from catalyst.profile import ProfileError

    try:
        found = setup.plan(args.repository)
    except setup.SetupError as exc:
        print(f"catalyst setup: {exc}\n{setup.MENU}")
        return NEEDS_ASSENT
    except (ProfileError, LocalServerError) as exc:
        print(f"catalyst setup: {exc}", file=sys.stderr)
        return 1
    if not found.actions:
        print(setup.status_line(found))
        return 0
    preview = "catalyst setup — proposed (re-run with --yes to apply):\n" + "\n".join(f"  {a}" for a in found.actions)
    if not _assented(args, preview, ask="Apply?", act="setting up this machine"):
        return NEEDS_ASSENT
    try:
        done = setup.apply(found)
    except LocalServerError as exc:
        print(f"catalyst setup: {exc}", file=sys.stderr)
        return 1
    for line in done:
        print(f"- {line}")
    print(setup.status_line(found))
    if found.start_server:
        print(setup.NEXT_LOCAL)
    return 0


def _init(args, kernel: Path) -> int:
    from catalyst.init import InitError, InitRequest, git_user_name, init, local_modules

    project = Path(os.path.abspath(args.project)) if args.project else Path.cwd()
    if args.module and args.no_module:
        print("catalyst: --module and --no-module exclude each other", file=sys.stderr)
        return EXIT_USAGE
    if not args.module and not args.no_module:  # never chosen for the user: list what is here
        found = local_modules(project)
        listing = "; ".join(f"{m} ({d})" for m, d in found.items()) or "none next to the project or catalyst"
        print(
            f"catalyst: pass --module <id> (and --module-dir if it is elsewhere), or --no-module to install one "
            f"later with `catalyst module install`. Found: {listing}",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if args.mode and args.identity_issuer:
        print("catalyst: --mode (single-user) and --identity-issuer exclude each other", file=sys.stderr)
        return EXIT_USAGE
    user = args.user or git_user_name(project)
    if not user and args.mode:
        from catalyst import joshi

        user = joshi.local_account()["name"]
    if not user:
        print("catalyst: pass --user <name> (git config user.name is not set)", file=sys.stderr)
        return EXIT_USAGE
    docs = []
    for spec in args.rule_doc or []:
        doc, _, prefix = spec.partition(":")
        docs.append((doc if doc.endswith(".md") else doc + ".md", prefix or "br"))
    from catalyst.init import choose, describe
    from catalyst.profile import ProfileError

    try:  # the providers and the gates, proposed before anything is written (REQ-000125 Requirement 3)
        choices = choose(
            project,
            provider=args.provider,
            provider_api=args.provider_api,
            criterion_provider=args.criterion_provider,
            criterion_provider_api=args.criterion_provider_api,
            gates={
                "criterion_prs": _on_off(args.gate_criterion_prs),
                "merge_moves": _on_off(args.gate_merge_moves),
                "merge_checks": _on_off(args.gate_merge_checks),
            },
        )
    except (InitError, ProfileError) as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return EXIT_USAGE
    proposal = "\n".join(
        [
            "catalyst init — proposed (re-run with --yes to apply):",
            f"  name                {args.name}",
            f"  module              {args.module or 'none (`catalyst module install` later)'}",
            f"  user                {user}",
            *(f"  {line}" for line in describe(choices)),
        ]
    )
    if not _assented(args, proposal, ask="Install?", act="installing catalyst"):
        return NEEDS_ASSENT
    try:
        steps = init(
            InitRequest(
                project=project,
                name=args.name,
                module_id=args.module or None,
                user=user,
                kernel=kernel,
                module=args.module_dir,
                git_username=args.git_username or user,
                verify_as=args.git_username or args.user,  # named: sign only as them; else whoever is verified
                rule_docs=docs,
                test_locations=args.test_locations,
                at=args.at,
                agent=args.agent,
                userid=args.userid,
                runtime=not args.no_runtime,
                identity=None if args.mode else _identity_doc(args),
                mode=args.mode,
                choices=choices,
            )
        )
    except InitError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    for step in steps:
        print(f"- {step}")
    print(
        "Next: `catalyst agent install <agent>` once per machine, then the first rules (catalyst id next-rule) "
        "and `catalyst check`. Nothing was committed in the project repository."
    )
    return 0


def cmd_hook_start(args) -> int:
    """SessionStart hook: where the project stands (`catalyst open`, changing
    nothing), then the deployment's invariants (kernel, then module), so
    every session starts grounded. Never blocks a session."""
    from catalyst.check import hook_input
    from catalyst.open import open_project

    data = hook_input() if args.format != "text" or args.quiet else {}
    args = _hook_project(args, data)
    start = Path(os.path.abspath(args.project)) if args.project else logical_cwd()
    project = project_file.find_up(start)
    if project is None:
        return 0
    try:
        report = open_project(project, act=False).render()
    except Exception as exc:  # a session must start whatever happens here
        report = f"catalyst: could not read the project's state ({exc})"
    warning = None
    try:
        dep = open_deployment(args)
    except OldLayout as exc:  # no other command works until it is converted: said even when quiet
        text = warning = f"catalyst: {exc}"
    except (WorkingCopyMissing, DeploymentNotFound):
        text = report
    else:
        from catalyst import provider
        from catalyst.check import record_baseline, run, session_of
        from catalyst.laws import session_brief

        try:  # once per session: who signs when no one is logged in (REQ-000109)
            warning = provider.nobody_logged_in(dep)
        except Exception:  # a session must start whatever happens here
            warning = None
        from catalyst.guides import brief

        guides = brief(dep)  # the files a module's guide governs (fw-STRUCTURE-000039)
        text = "\n".join(
            [report, *([warning] if warning else []), session_brief(dep.root), *([guides] if guides else [])]
        )
        session = session_of(data)
        if session is not None:  # ADR-002: the Stop hook blocks on what this session breaks
            try:
                record_baseline(dep, session, run(dep))
            except Exception as exc:  # a session must start whatever happens here
                print(f"catalyst: no baseline recorded for this session ({exc})", file=sys.stderr)
    if args.quiet:
        if not warning:
            return 0
        text = warning  # quiet keeps only what the session must know (REQ-000109)
    if args.format == "text":
        print(text)
    elif args.format == "cursor":
        print(json.dumps({"additional_context": text}))
    elif args.format == "vibe":  # Mistral Vibe reads snake_case
        print(json.dumps({"hook_specific_output": {"additional_context": text}}))
    else:  # Codex, Copilot (CLI and VS Code), Gemini CLI, Claude Code
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    return 0


def cmd_spec(args) -> int:
    from catalyst.spec import SpecError, catalogue, commands, general, load_section4, parts, spec

    dep = open_deployment(args)
    try:
        if getattr(args, "json", False) and args.budget is None and not args.general:
            if not args.command:
                print(json.dumps({"commands": catalogue(load_section4(dep))}, indent=2))
            else:
                text = spec(dep, args.command, args.part)
                print(json.dumps({"command": args.command.lstrip("/"), "part": args.part, "text": text}, indent=2))
            return 0
        if args.budget is not None:
            measured = [*commands(dep), *parts(dep)]  # a command with parts is read one part at a time
            over = [(len(spec(dep, c).split()), c) for c in measured]
            over = sorted(o for o in over if o[0] > args.budget)
            for words, c in over:
                print(f"ERROR   /{c}: {words} words (budget {args.budget})")
            print(
                f"catalyst spec budget {'FAILED' if over else 'passed'}: "
                f"{len(measured)} commands and parts, budget {args.budget} words each"
            )
            return 1 if over else 0
        if args.general:
            sys.stdout.write(general(dep))
            return 0
        if not args.command:
            print("\n".join(f"/{c}" for c in commands(dep)))
            return 0
        sys.stdout.write(spec(dep, args.command, args.part))
        return 0
    except SpecError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1


def cmd_recompose(args) -> int:
    from catalyst.compose import deployed_params, recompose

    dep = open_deployment(args)
    params = deployed_params(dep.root, dep.module.id if dep.module else "")
    if dep.module is None:  # the kernel's documents alone
        base_modules = new_modules = None
        new_module = args.module_dir  # not read: only a deployment with modules names one
    elif args.base_module is None:
        print(
            "catalyst: the deployment has a module: name the one it was composed from (--base-module)", file=sys.stderr
        )
        return EXIT_USAGE
    else:
        new_module = args.module_dir or dep.module.path or dep.root / "modules" / dep.module.id
        base_modules, new_modules = args.base_module, new_module
    if len(dep.installed()) > 1:
        # several modules: the two directories stand for the one module they
        # name (the first when they name none); the others are as deployed
        from catalyst import modules

        try:
            named = modules.identity(args.base_module)["id"]
        except modules.ModuleError:
            named = dep.module.id
        if named not in [m.id for m in dep.installed()]:
            named = dep.module.id
        deployed = {m.id: dep.root / "modules" / m.id for m in dep.installed()}
        base_modules = [args.base_module if i == named else d for i, d in deployed.items()]
        new_modules = [new_module if i == named else d for i, d in deployed.items()]
    try:
        results = recompose(
            dep.root,
            params,
            (args.base_kernel, base_modules),
            (args.kernel, new_modules),
            write=not args.check,
            force=args.force,
        )
    except RuntimeError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    for r in results:
        state = (
            "frozen, skipped"
            if r.frozen
            else f"{r.conflicts} conflict(s)"
            if r.conflicts
            else ("merged" if r.changed else "unchanged")
        )
        print(f"{'would update' if args.check and r.changed else state:>14}  .criterion/{r.path}")
    conflicts = sum(r.conflicts for r in results)
    if conflicts:
        print(f"{conflicts} conflict(s) left marked (<<<<<<<) for a human or agent to resolve")
    return 1 if conflicts or (args.check and any(r.changed for r in results)) else 0


# Help for arguments their parser left without one (R4.4: the reference is generated from the parser, so the
# parser says what each argument is). By command, then by argument name for the standard ones.
_HELP_BY_COMMAND: dict[tuple[str, str], str] = {
    ("hook stop", "strict"): "block on warnings too, not only on errors",
    ("hook commit-msg", "message_file"): "the file git passes the hook, holding the commit message",
    (
        "badge",
        "metric",
    ): "what the badge shows: the deployment's check result, or how many live rules have work resting on them",
    ("journal append", "allow_unchanged"): "journal a file that has not changed since its last entry",
    ("new", "title"): "the artifact's title; its file name is made from it",
    ("rename", "title"): "the new title; the file is renamed to match",
    ("edit", "id"): "an entity ID (a rule's text changes in its document: /rule amend)",
    ("status set", "status"): "the state to set, one the type declares",
    ("link", "field_name"): "the reference field to add to, e.g. Targets",
    ("link", "ids"): "the IDs it cites",
    ("unlink", "field_name"): "the reference field to remove from, e.g. Targets",
    ("unlink", "ids"): "the IDs it no longer cites",
    ("definition migrate", "version"): "the definition version to migrate the type's artifacts to",
    ("agent install", "agent"): "the agent to wire, at user level",
    ("agent uninstall", "agent"): "the agent to unwire",
    ("workspace init", "git_username"): "the installer's username (default: their name)",
    ("analysis record", "which"): "the pass it records, A or B",
    ("analysis reconcile", "file"): "the reconciler's list of findings, every one accounted for",
    ("analysis decide", "finding"): "the reconciled finding's ID, e.g. F1",
    ("analysis decide", "verdict"): "accept the finding, or reject it",
    ("analysis decide", "reason"): "why",
    ("analysis abandon", "reason"): "why the analysis is abandoned",
    ("reconcile", "verb"): "what to do with the case",
    ("serve token", "action"): "issue a token, list them, or revoke one",
    ("criterion status", "fetch"): "fetch the shared branch first",
    ("criterion integrity", "head"): "the merge commit to check",
}
_HELP_BY_NAME = {
    "json": "machine-readable output (JSON on stdout)",
    "as_user": "you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    "id": "an entity or rule ID",
}


def _fill_help(parser: argparse.ArgumentParser, path: str = "") -> None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                _fill_help(sub, f"{path} {name}".strip())
        elif action.help is None and "--help" not in action.option_strings:
            known = _HELP_BY_COMMAND.get((path, action.dest)) or _HELP_BY_NAME.get(action.dest)
            if known is None and action.dest == "name":
                known = "the role's name" if path.startswith("role") else "the user's name"
            if known:
                action.help = known


def _offer_preview(parser: argparse.ArgumentParser) -> None:
    """`--preview` and `--forewarned` on every writing verb's own parser, for `--help` and the documentation; `main`
    reads them before parsing (`_preview_and_forewarned`)."""
    from catalyst.trial import VERBS

    def leaves(p: argparse.ArgumentParser):
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            yield p
        for sub in subs:
            for child in dict.fromkeys(sub.choices.values()):
                yield from leaves(child)

    top = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    for verb in VERBS:
        for leaf in leaves(top.choices[verb]):
            leaf.add_argument(
                "--preview", action="store_true", help="say what the change would do (its `try`); keep nothing"
            )
            leaf.add_argument(
                "--forewarned",
                action="store_true",
                help="try it first, then make it anyway, recording in its journal entry what it adds to `check`",
            )


def top_commands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """The kernel's own top-level commands and their parsers."""
    return next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices


def _split_command(argv: list[str]) -> tuple[Path | None, bool, str | None, list[str]]:
    """The global options before the command (`--project`'s directory, whether `--working-copy` is given), the
    command word and what follows it; no command word when another option comes first."""
    project, bare, i = None, False, 0
    while i < len(argv) and argv[i].startswith("-"):
        name, eq, value = argv[i].partition("=")
        if name not in ("--project", "--working-copy"):
            return project, bare, None, []
        if not eq:
            i += 1
            value = argv[i] if i < len(argv) else ""
        bare = bare or name == "--working-copy"
        project = Path(value) if name == "--project" else project
        i += 1
    return project, bare, argv[i] if i < len(argv) else None, argv[i + 1 :]


def _run_group(argv: list[str], parser: argparse.ArgumentParser) -> int | None:
    """Run the command group `argv` names (REQ-000152); None when it names none: a kernel command, an option, or a
    word no installed module declares, which argparse then answers."""
    from catalyst import command_groups

    project, bare, word, rest = _split_command(argv)
    if word is None or word in top_commands(parser):
        return None
    if bare:
        return None
    try:
        dep = load(project)
    except (DeploymentNotFound, project_file.OldLayoutError):
        return None
    group = command_groups.groups(dep).get(word)
    return None if group is None else command_groups.run(dep, group, rest)


def _groups_help(argv: list[str]) -> str | None:
    """The installed modules' command groups, for the end of `catalyst --help`; None without one."""
    from catalyst import command_groups

    if not {"-h", "--help"} & set(argv) or _split_command([a for a in argv if a not in ("-h", "--help")])[2]:
        return None
    try:
        found = command_groups.groups(load(_split_command(argv)[0]))
    except Exception:  # --help answers wherever it is asked
        return None
    lines = [f"  catalyst {g.name} …  {g.summary or 'a command group'} (module {g.module})" for g in found.values()]
    return "\n".join(["command groups of the installed modules:", *lines]) if lines else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="catalyst", description=" ".join((__doc__ or "").split()))
    parser.add_argument("--version", action="version", version=f"catalyst {version_string()}")
    parser.add_argument(
        "--project", type=Path, default=None, help="a directory inside the project (default: current directory)"
    )
    parser.add_argument(
        "--working-copy",
        type=Path,
        default=None,
        help="check a bare working copy (e.g. the criterion repository in CI)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="validate the traceability chain against the ETDs")
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("init", help="install catalyst into this project (explicit only, INV-2)")
    p.add_argument(
        "--name",
        required=True,
        help="the project's name: catalyst.toml's [project] name, its criterion $HOME/.catalyst/projects/<name>/criterion",
    )
    p.add_argument(
        "--module", help="the active process module id (no default: without it, init lists the modules it finds)"
    )
    p.add_argument("--user", help="the installer's name, as catalyst-users knows them (default: git config user.name)")
    p.add_argument("--git-username", help="the installer's username (default: --user)")
    p.add_argument(
        "--rule-doc",
        action="append",
        metavar="FILE:PREFIX",
        help="a rule document and its ID prefix, e.g. business-rules:br (repeatable)",
    )
    p.add_argument("--test-locations", help="where the project's tests live (Rules-of-Rules §2)")
    p.add_argument(
        "--at",
        type=Path,
        help="legacy: an agent-owned location reached through a .criterion "
        "symlink (default, ADR-010: $HOME/.catalyst/projects/<name>/criterion, nothing in the project)",
    )
    p.add_argument(
        "--no-runtime",
        action="store_true",
        help="do not fill the criterion's .venv now (`catalyst runtime install` later)",
    )
    p.add_argument(
        "--agent",
        default="unknown",
        help="the running agent's id, e.g. claude-code (recorded in "
        "catalyst.toml; `catalyst agent install <agent>` wires the agent, at user level)",
    )
    p.add_argument(
        "--kernel",
        type=Path,
        help="framework/kernel of a catalyst checkout or release (default: this checkout's, else the kernel this "
        "catalyst carries)",
    )
    p.add_argument("--module-dir", type=Path, help="the module's directory (default: searched)")
    p.add_argument(
        "--no-module",
        action="store_true",
        help="install the kernel only; `catalyst module install` adds a module later",
    )
    p.add_argument("--userid", help="the first userid, fixed (reproducible examples and tests); default: drawn")
    p.add_argument(
        "--identity-issuer",
        help="catalyst-users: the provider's issuer URL people sign through (design 29); log in first with "
        "`catalyst identity login --issuer <url>`",
    )
    p.add_argument("--identity-client", help="its public client with the device grant (default: catalyst-cli)")
    p.add_argument("--catalyst-client", help="the client whose roles are catalyst grants (default: catalyst)")
    p.add_argument(
        "--mode",
        choices=["duke", "duchess", "jōshi", "joshi"],
        help="single-user (fw-IDENTITY-000016): this machine's local account is the one person, the jōshi, with "
        "every right; no catalyst-users",
    )
    p.add_argument(
        "--provider",
        choices=["github", "gitlab", "forgejo", "git"],
        help="the product repository's provider, recorded in catalyst.toml (default: origin's public host, else "
        "the profile's `catalyst setup` choice)",
    )
    p.add_argument("--provider-api", help="a self-hosted product provider's REST root (`<server>/api/v1`)")
    p.add_argument(
        "--criterion-provider",
        choices=["github", "gitlab", "forgejo", "git"],
        help="the criterion repository's provider (default: the product's)",
    )
    p.add_argument("--criterion-provider-api", help="a self-hosted criterion provider's REST root")
    for flag, what in (
        ("--gate-criterion-prs", "gate (i): the criterion's changes land through pull requests"),
        ("--gate-merge-moves", "gate (ii): a merged product pull request proposes status moves"),
        ("--gate-merge-checks", "gate (iii): `catalyst gate` checks product pull requests"),
    ):
        p.add_argument(flag, choices=["on", "off"], help=f"{what} (default: on)")
    p.add_argument("--yes", action="store_true", help="apply the proposal (without it: printed, exit 3)")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup", help="ready this machine: the repository provider init proposes (design 35 §3)")
    p.add_argument(
        "--repository",
        choices=["hosted", "local", "git"],
        help="hosted (read from each remote's URL), local (Forgejo in Docker here) or git (plain git); default: "
        "the profile's",
    )
    p.add_argument("--yes", action="store_true", help="apply what is missing (without it: printed, exit 3)")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("check", help="run every check: structure, chain, journal, indexes")
    p.add_argument("--strict", action="store_true", help="treat warnings as errors")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("hook", help="entry points for agent hooks")
    hk = p.add_subparsers(dest="hook_command", required=True)
    q = hk.add_parser("stop", help="end-of-turn hook: block the stop with the failures")
    q.add_argument("--strict", action="store_true")
    q.add_argument(
        "--format",
        choices=("exit2", "json", "gemini", "cursor"),
        default="exit2",
        help="how to block: exit 2 + stderr (Claude Code), decision JSON (Codex, Copilot), "
        "Gemini CLI's, Cursor's follow-up message",
    )
    q.set_defaults(func=cmd_hook)
    q = hk.add_parser(
        "edit",
        help="after an agent's edit tool writes a file: record it for this session's stop hook, so another "
        "session's unjournaled work does not block it (BUG-000098); never blocks",
    )
    q.set_defaults(func=cmd_hook)
    q = hk.add_parser("commit-msg", help="git commit-msg hook: the message must trace to the chain")
    q.add_argument("message_file")
    q.add_argument(
        "--route",
        action="store_true",
        help="from the repository top: hand the message to each deployment owning a staged file",
    )
    q.set_defaults(func=cmd_hook)
    q = hk.add_parser(
        "install", help="install the commit-msg hook in the project's git repository (previews; --yes writes)"
    )
    q.add_argument("--yes", action="store_true", help="the user agreed: write the hook (INV-4)")
    q.set_defaults(func=cmd_hook)
    q = hk.add_parser("start", help="session-start hook: print the invariants, record the session's baseline")
    q.add_argument(
        "--format",
        choices=("text", "json", "cursor", "vibe"),
        default="text",
        help="plain text (Claude Code), additionalContext JSON (Codex, Copilot, Gemini), Cursor's, Mistral Vibe's",
    )
    q.add_argument(
        "--quiet",
        action="store_true",
        help="record the session's baseline (from the hook input) and print only the warning that no one is "
        "logged in: for an agent whose session already carries the laws",
    )
    q.set_defaults(func=cmd_hook_start)

    p = sub.add_parser("report", help="usage report: actors, tiers, traced commits, open artifacts")
    p.add_argument("--since", help="only history from this date/time on (ISO 8601)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("audit", help="the audit pack: each rule's chain and the record's integrity")
    p.add_argument("--json", action="store_true")
    p.add_argument("--html", metavar="FILE", help="write a self-contained page, printable to PDF")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("badge", help="a README badge: an SVG of check's result or of the rules in use")
    p.add_argument("--metric", choices=["check", "chain"], default="check")
    p.add_argument("--out", metavar="FILE", help="write the SVG there (default: stdout)")
    p.set_defaults(func=cmd_badge)

    p = sub.add_parser("unrecorded", help="commits whose product changes the journal does not record")
    p.add_argument("range", nargs="?", help="git revision range (default: every commit after the baseline)")
    p.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 on any unrecorded commit, whatever the deployment's format (a release gate, BUG-000060)",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_unrecorded)

    p = sub.add_parser("trace", help="check that every commit in a range cites an artifact or rule ID")
    p.add_argument("range", nargs="?", default="HEAD~1..HEAD", help="git revision range (default: HEAD~1..HEAD)")
    p.add_argument(
        "--pattern-only",
        action="store_true",
        help="no working copy (e.g. CI of a local-only deployment): accept any well-formed ID",
    )
    p.set_defaults(func=cmd_trace)

    p = sub.add_parser(
        "gate", help="pull requests as gates: fail a range of commits that break the block rules (fw-STRUCTURE-000031)"
    )
    # no default here: `--list` refuses a range, so it must know whether one was given
    p.add_argument("range", nargs="?", help="git revision range (default: HEAD~1..HEAD)")
    p.add_argument(
        "--list",
        action="store_true",
        help="list every gate in force: approval gates, pull-request gates and the landing policy",
    )
    p.add_argument("--rules", action="store_true", help="list the rules in force and where each comes from")
    p.add_argument(
        "--proposals", action="store_true", help="list the moves merges on the main branch propose (gate ii)"
    )
    p.add_argument(
        "--decline",
        nargs=2,
        metavar=("MERGE", "ARTIFACT"),
        help="the artifact's owner declines the move a merge proposes for it, journaled (L4)",
    )
    p.add_argument(
        "--protect",
        action="store_true",
        help="make the gate a required check (catalyst-gate) on the product's main branch, through its provider",
    )
    p.add_argument(
        "--up-to-date",
        action="store_true",
        help="--protect: also require a pull request's branch to hold the protected branch's tip (off by default)",
    )
    p.add_argument("--branch", help="--proposals, --decline, --protect: the product branch (default: the main one)")
    p.add_argument("--yes", action="store_true", help="--protect: the user agreed (INV-4)")
    p.add_argument(
        "--from-provider",
        action="store_true",
        help="--proposals, --decline: also the pull requests the product's provider lists as merged (squash, rebase)",
    )
    p.add_argument("--intent", action="append", help="--decline: why (repeatable; journaled)")
    p.add_argument("--as", dest="as_user", help="--decline: you, as logged in (fw-IDENTITY-000002)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_gate)

    p = sub.add_parser(
        "recompose",
        help="merge kernel/module template changes into the deployed documents, keeping local edits (three-way)",
    )
    p.add_argument(
        "--base-kernel",
        type=Path,
        required=True,
        help="framework/kernel the deployment was composed from (the old version)",
    )
    p.add_argument(
        "--base-module",
        type=Path,
        help="the module directory it was composed from (required when the deployment has a module)",
    )
    p.add_argument("--kernel", type=Path, required=True, help="the new framework/kernel")
    p.add_argument("--module-dir", type=Path, help="the new module directory (default: the deployed one)")
    p.add_argument("--check", action="store_true", help="change nothing; exit 1 if anything would change")
    p.add_argument("--force", action="store_true", help="also merge documents listed in .frozen")
    p.set_defaults(func=cmd_recompose)

    p = sub.add_parser("spec", help="print only what one command needs from CODE-OF-CONDUCT §4")
    p.add_argument("command", nargs="?", help="e.g. status or /check-rules (none: list commands)")
    p.add_argument("part", nargs="?", help="one part of a command with parts, e.g. `create bug`")
    p.add_argument("--general", action="store_true", help="the §4 rules that apply to every command")
    p.add_argument(
        "--budget", type=int, metavar="WORDS", help="check every command's spec against a word budget (exit 1 if over)"
    )
    p.add_argument("--json", action="store_true", help="the commands, or one command's spec, as JSON")
    p.set_defaults(func=cmd_spec)

    p = sub.add_parser("id", help="allocate the next ID (never reused)")
    ids = p.add_subparsers(dest="id_command", required=True)
    q = ids.add_parser("next", help="next <PREFIX>-NNNNNN-<userid> for an entity type")
    q.add_argument("prefix", help="entity type prefix, e.g. RECON or a module's type")
    q.add_argument("--count", type=int, default=1, help="that many consecutive IDs, one per line")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--peek", action="store_true", help="show the next ID without reserving it (it may be taken)")
    q.add_argument("--json", action="store_true", help="machine-readable output (JSON on stdout)")
    q.set_defaults(func=cmd_id)
    q = ids.add_parser("next-rule", help="next <doc-prefix>-<DOMAIN>-NNNNNN-<userid> rule ID")
    q.add_argument("doc_prefix", help="the rule document's prefix, e.g. br")
    q.add_argument("domain", help="a registered DOMAIN code")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--peek", action="store_true", help="show the next ID without reserving it (it may be taken)")
    q.add_argument("--json", action="store_true", help="machine-readable output (JSON on stdout)")
    q.set_defaults(func=cmd_id)

    p = sub.add_parser("journal", help="append to, verify, restore from or pin the journal")
    js = p.add_subparsers(dest="journal_command", required=True)
    q = js.add_parser("append", help="append one entry with real hashes and time")
    q.add_argument("--command", dest="cmd", required=True, help="the catalyst command, e.g. /status")
    q.add_argument(
        "--action", required=True, help="create|update|close|retire|status-change|sync|redact (journal.ACTIONS)"
    )
    q.add_argument("--artifact", required=True, help="the artifact ID or a short description")
    q.add_argument("--target", action="append", help="a rule/artifact ID this serves (repeatable)")
    q.add_argument("--intent", action="append", help="the goal of the change (repeatable)")
    q.add_argument("--file", action="append", help="a touched file (repeatable)")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--allow-unchanged", action="store_true")
    q.add_argument(
        "--tier",
        help="the change's ceremony tier, one the active module declares (default: chore, fix, feature; a chore needs no artifact)",
    )
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_journal)
    q = js.add_parser("adopt", help="record commits made outside catalyst in the journal (origin manual)")
    q.add_argument("revs", nargs="+", help="a commit, several, or a range (A..B)")
    q.add_argument("--intent", action="append", help="why the change was made (repeatable, required)")
    q.add_argument("--target", action="append", help="a rule/artifact ID this serves (repeatable)")
    q.add_argument("--artifact", help="the artifact ID or a short description (default: commit <sha>)")
    q.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    q.add_argument("--as", dest="as_user", help="signer: only the logged-in identity (fw-IDENTITY-000002)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_journal)
    q = js.add_parser("verify", help="check hash chains, blobs, pins and unjournaled edits")
    q.add_argument("--strict", action="store_true", help="treat warnings as errors")
    q.add_argument("--legacy", action="store_true", help="also list warnings on pre-CLI entries")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_journal)
    q = js.add_parser("restore", help="materialise journaled files as of a timestamp")
    q.add_argument("timestamp", help="ISO 8601 UTC, e.g. 2026-09-27T18:00:00Z")
    q.add_argument(
        "out",
        type=Path,
        nargs="?",
        help="side directory, empty or absent (default: journal-restore-<timestamp> in TMPDIR)",
    )
    q.set_defaults(func=cmd_journal)
    q = js.add_parser("show", help="read-only: journal entries, filtered, in time order")
    q.add_argument("--since", help="only entries from this date/time on (ISO 8601)")
    q.add_argument("--artifact", help="only entries for this artifact")
    q.add_argument("--actor", help="only entries by this actor (name or part of it)")
    q.add_argument("--rule", help="only entries targeting this rule or artifact ID")
    q.add_argument(
        "--content",
        action="store_true",
        help="with --artifact: the history of that entity, each change with its content before and after",
    )
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_view, view="journal")
    q = js.add_parser("redact", help="redact journaled content: a tombstone entry, the blobs out of the pins")
    q.add_argument("blobs", nargs="+", metavar="blob", help="a git blob the journal names (40 hex characters)")
    q.add_argument("--intent", action="append", help="why (repeatable; required)")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--tier", help="the change's ceremony tier (default: the module's tier with no artifact)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_journal)
    q = js.add_parser("pin", help="pin every referenced blob so git gc keeps it")
    q.add_argument(
        "--share",
        action="store_true",
        help="also merge with and push the remote's pins (working copy and product repository)",
    )
    q.set_defaults(func=cmd_journal)

    p = sub.add_parser("list", help="read-only: artifacts of a type, rules, users, roles or templates")
    p.add_argument("type", help="an entity type (prefix, name or folder), rule, user, role, template, or all")
    p.add_argument(
        "--filter",
        action="append",
        metavar="KEY=VALUE",
        help="keep items whose KEY matches VALUE (* and ? wildcards; repeatable)",
    )
    p.add_argument("--type", dest="template_type", help="with `template`: one template family")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_view, view="list")

    p = sub.add_parser("query", help="read-only: the artifacts, rules or gates that meet conditions, listed or counted")
    p.add_argument("source", help="an entity type (prefix, name or folder), rule or gates")
    p.add_argument(
        "--where",
        action="append",
        metavar="CONDITION",
        help="`<Field> is|is not|in|not in|at least|at most <value>`, `<Field> is set|is empty`; "
        "`<Reference field>.<field>` reads what it cites (repeatable: all must hold)",
    )
    p.add_argument(
        "--select", metavar="FIELDS", help="the fields to give, comma-separated (default: ID, status, title)"
    )
    p.add_argument("--count-by", metavar="FIELD", help="how many have each value of this field, instead of the items")
    p.add_argument("--limit", type=int, metavar="N", help="give only the first N (how many there are is still said)")
    p.add_argument("--json", action="store_true", help="machine-readable output (JSON on stdout)")
    p.set_defaults(func=cmd_query)

    p = sub.add_parser("view", help="read-only: artifacts or rules, their links both ways and their history")
    p.add_argument(
        "ids",
        nargs="+",
        metavar="id",
        help="an artifact or rule ID; several print each view in turn (with --json, one JSON array)",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_view, view="view")

    p = sub.add_parser("backlog", help="read-only: open work by type and status, missing links, idle rules")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_view, view="backlog")

    p = sub.add_parser("repair", help="rewrite what catalyst derives when it disagrees with its sources")
    rs = p.add_subparsers(dest="repair_command", required=True)
    q = rs.add_parser("derived", help="every derived field (another type's back-reference) from its sources, journaled")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--tier", help="the change's ceremony tier (default: the module's tier with no artifact)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_repair)

    p = sub.add_parser("graph", help="read-only: every rule, domain and artifact with its links, and the entity types")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_view, view="graph")

    p = sub.add_parser("new", help="create an artifact from its type's latest template, signed, indexed, journaled")
    p.add_argument("type", help="an entity type (prefix, name or folder)")
    p.add_argument("--title", required=True)
    p.add_argument(
        "--field",
        action="append",
        metavar="NAME=VALUE",
        help="a field value; references as comma-separated IDs (repeatable)",
    )
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="new")

    p = sub.add_parser("rename", help="a new title: heading, Name, Filename and file follow; the ID stays")
    p.add_argument("id")
    p.add_argument("--title", required=True)
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="rename")

    p = sub.add_parser(
        "edit",
        help="change an entity's fields and sections; never its ID, Name, Filename, Signed-off-by or Status (design 31)",
    )
    p.add_argument("id")
    p.add_argument("--field", action="append", help="NAME=VALUE: a plain field (repeatable; references: `link`)")
    p.add_argument("--section", action="append", help="HEADING=TEXT: a section's new text (repeatable)")
    p.add_argument("--section-file", action="append", help="HEADING=FILE: a section's new text from a file")
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="edit")

    p = sub.add_parser("approve", help="approve an entity's current version under a gate (IAM/gates.json), journaled")
    p.add_argument("id")
    p.add_argument("--gate", required=True, help="the gate's id in IAM/gates.json")
    p.add_argument("--as", dest="as_user", help="you, as logged in: never another person, never the version's author")
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("approvals", help="the gates covering an entity: approvals counted and missing")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_approvals)

    p = sub.add_parser("landing", help="how this criterion's changes land in its repository (IAM/landing.json)")
    ls = p.add_subparsers(dest="landing_command", required=True)
    q = ls.add_parser("init", help="choose the landing policy: the Admin's assent to the landings it allows")
    q.add_argument("--policy", default="standard", choices=["standard", "open", "reviewed", "host"])
    q.add_argument("--force", action="store_true", help="replace an existing IAM/landing.json")
    q.add_argument(
        "--as", dest="as_user", help="you, as logged in (an admin): never another person (fw-IDENTITY-000002)"
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_landing)
    q = ls.add_parser("show", help="read-only: the landing policy in force and where it comes from")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_landing)

    p = sub.add_parser("merge", help="how the work of several roles on one entity is to merge (IAM/merge.json)")
    ms = p.add_subparsers(dest="merge_command", required=True)
    q = ms.add_parser("table", help="read-only: which role decides and writes each part, and where each line is from")
    q.add_argument("type", nargs="?", help="an entity type's prefix, or rule, domain or IAM (default: all)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_merge)
    q = ms.add_parser("report", help="read-only: what the merge table would have decided for the work that met so far")
    q.add_argument("--since", help="only merges from this date/time on (ISO 8601)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_merge)

    for verb, text in (
        ("on", "an admin agrees to the merge table as it is now: its roles decide from here on"),
        ("off", "an admin turns the merge table off: no role decides a part by it"),
    ):
        q = ms.add_parser(verb, help=text)
        q.add_argument("--yes", action="store_true", help="the admin agreed to what is shown (exit 3 without)")
        q.add_argument(
            "--as", dest="as_user", help="you, as logged in (an admin): never another person (fw-IDENTITY-000002)"
        )
        q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
        q.add_argument("--json", action="store_true")
        q.set_defaults(func=cmd_merge)

    p = sub.add_parser("restore", help="write an entity back as it stood at a time: a new journaled change")
    p.add_argument("id")
    p.add_argument(
        "--to",
        required=True,
        help="a journal timestamp (ISO; the version after the last entry at or before it), or #N (after its Nth change)",
    )
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="restore")

    p = sub.add_parser("status", help="change an artifact's Status")
    st = p.add_subparsers(dest="status_command", required=True)
    q = st.add_parser("set", help="set Status, checked against the type's statuses and transitions")
    q.add_argument("id")
    q.add_argument("status")
    q.add_argument(
        "--force",
        action="store_true",
        help="write a status outside the type's statuses, or past a failing guard (journaled)",
    )
    q.add_argument(
        "--through",
        action="store_true",
        help="reach a later status through the states between, each transition and guard checked; one journal entry",
    )
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    q.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_edit, edit="status")

    p = sub.add_parser("link", help="cite IDs in a reference field, keeping the back-reference")
    p.add_argument("id")
    p.add_argument("field_name", metavar="field")
    p.add_argument("ids", nargs="+")
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="link")

    p = sub.add_parser("unlink", help="stop citing IDs in a reference field, dropping the back-reference")
    p.add_argument("id")
    p.add_argument("field_name", metavar="field")
    p.add_argument("ids", nargs="+")
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--command", dest="cmd", help="the slash command this runs for, journaled")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_edit, edit="unlink")

    # people and roles are catalyst-users' (design 29, fw-IDENTITY-000007): these only say where to change them
    for verb, what in (("user", "people"), ("role", "roles")):
        p = sub.add_parser(
            verb,
            help=f"{what} are catalyst-users' (design 29): refuses and says where to change them"
            + ("; `role document` prints the roles to provision there" if verb == "role" else ""),
        )
        p.add_argument("rest", nargs=argparse.REMAINDER, help="anything: the refusal is the same")
        p.set_defaults(func=cmd_people, people=verb)

    for verb, text in (
        ("freeze", "protect an item from /sync-framework (.frozen)"),
        ("unfreeze", "remove an item from .frozen"),
    ):
        p = sub.add_parser(verb, help=text)
        p.add_argument("item", help="an artifact ID, entity type, template name or working-copy path")
        p.add_argument(
            "--as",
            dest="as_user",
            help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
        )
        p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=cmd_admin, admin=verb)

    p = sub.add_parser("definition", help="deployed entity definitions")
    ds = p.add_subparsers(dest="definition_command", required=True)
    q = ds.add_parser("list", help="each deployed definition: its slug, version and description")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_definition_list)
    q = ds.add_parser("migrate", help="move definitions/<type>.md to a version that exists (INV-23)")
    q.add_argument("entity", help="the entity type's definitions folder name, e.g. role")
    q.add_argument("version", type=int)
    q.add_argument(
        "--kernel",
        type=Path,
        help="framework/kernel of the catalyst release (default: this checkout's, else the one catalyst.pyz carries)",
    )
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_admin, admin="definition")

    p = sub.add_parser("guide", help="the modules' writing guides, served only for the files they match")
    gs = p.add_subparsers(dest="guide_command", required=True)
    q = gs.add_parser("list", help="each guide: its module, deployed and latest version, globs and command")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_guide)
    q = gs.add_parser("show", help="print a deployed guide")
    q.add_argument("name", help="the guide's name, e.g. instruction-files")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_guide)
    q = gs.add_parser("for", help="the guides for writing a file; nothing for a file no guide matches")
    q.add_argument("path", help="the file about to be written, from the current directory or absolute")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_guide)
    q = gs.add_parser("migrate", help="re-render a deployed guide from another template version (L6)")
    q.add_argument("name", help="the guide's name, e.g. instruction-files")
    q.add_argument("version", type=int, help="a template version the guide's module ships")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_guide)

    p = sub.add_parser("sync", help="synchronize the deployment with a kernel (and module) release")
    sy = p.add_subparsers(dest="sync_command", required=True)
    for verb, text in (
        ("plan", "list what a sync would change, and the migrations to run"),
        ("apply", "do the mechanical half of /sync-framework, then journal it"),
    ):
        q = sy.add_parser(verb, help=text)
        q.add_argument(
            "--kernel",
            type=Path,
            required=True,
            help="the target kernel: framework/kernel of a catalyst checkout, a kernel-vX.Y.Z.zip, or a version X.Y.Z "
            "fetched from the distribution ($CATALYST_DISTRIBUTION_URL)",
        )
        q.add_argument(
            "--module",
            help="the target module: its directory, release zip, git URL[@ref], or <id>@X.Y.Z fetched from the distribution",
        )
        q.add_argument(
            "--base-kernel",
            type=Path,
            help="the kernel the deployment was composed from (default: found next to the zip, or the git tag)",
        )
        q.add_argument("--cli", type=Path, help="the catalyst.pyz to vendor (default: the release's, or built)")
        q.add_argument(
            "--commands-dir",
            type=Path,
            help="where an older catalyst wrote the project's command files, "
            "to retire them (default: .claude/commands)",
        )
        q.add_argument(
            "--as",
            dest="as_user",
            help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
        )
        q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
        q.add_argument("--json", action="store_true")
        q.set_defaults(func=cmd_sync)

    p = sub.add_parser(
        "monitor",
        help="onboard the source's new commits with their signals, and record the warnings and breaks of those "
        "journaled before they were made (a Criterion Admin's, an Admin's or the jōshi's)",
    )
    p.add_argument(
        "--branch",
        required=True,
        help="the source's branch to monitor: origin's, fetched first, when it has it; else the local branch",
    )
    p.add_argument("--no-fetch", action="store_true", help="read the branch as last fetched")
    p.add_argument("--as", dest="as_user", help="you, as logged in: names only the verified identity")
    p.add_argument(
        "--review",
        action="store_true",
        help="then have the agent review each commit onboarded against the rules its files serve (/review-changes)",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("review", help="what an agent reviews a source commit with: its diff and the rules it serves")
    p.add_argument("commit", help="the source commit")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("signal", help="the commit-warnings and commit-breaks the monitor recorded, and settling them")
    sg = p.add_subparsers(dest="signal_command", required=True)
    q = sg.add_parser("list", help="the warnings and breaks nobody settled")
    q.add_argument("--all", action="store_true", help="also the settled ones")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_signal)
    q = sg.add_parser("add", help="record a warning or a break found for a commit after it was made (the review)")
    q.add_argument("commit", help="the source commit")
    q.add_argument("--kind", required=True, choices=["warning", "break"])
    q.add_argument("--subject", help="the rule (or ID) it is about")
    q.add_argument("--text", required=True, help="what the change breaks or threatens, and where")
    q.add_argument("--as", dest="as_user", help="you, as logged in: names only the verified identity")
    q.set_defaults(func=cmd_signal)
    q = sg.add_parser("settle", help="settle a commit's warnings and breaks, journaled")
    q.add_argument("commit", help="the source commit: a revision (`HEAD`, a branch) or a prefix of its sha")
    q.add_argument(
        "--how",
        required=True,
        choices=["code", "rule", "dismiss"],
        help="code: the code was brought back in line; rule: a rule was amended or created; dismiss: not a real "
        "break (rule and dismiss need the rule grant)",
    )
    q.add_argument("--by", help="the commit that changed the code, or the rule amended or created")
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--as", dest="as_user", help="you, as logged in: names only the verified identity")
    q.set_defaults(func=cmd_signal)

    p = sub.add_parser("inbox", help="what waits for a person, with its evidence and what settles it (read-only)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inbox)

    p = sub.add_parser(
        "brief", help="what went wrong in a file before you change it; nothing when nothing did (read-only)"
    )
    p.add_argument("path", help="a file of the project")
    p.add_argument("--all", action="store_true", help="every one, not only the first three")
    p.add_argument("--type", help="the type that records a failure, when no installed module declares one (`in_brief`)")
    p.add_argument("--order", help="with --type: its enum field to rank by, the first value the most serious")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("impact", help="what an entity rests on and what rests on it, transitively (read-only)")
    p.add_argument("id", help="an artifact, a rule or a domain")
    way = p.add_mutually_exclusive_group()
    way.add_argument("--up", action="store_true", help="only what it rests on")
    way.add_argument("--down", action="store_true", help="only what rests on it")
    p.add_argument("--depth", type=int, help="stop after this many links (default: all)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_impact)

    p = sub.add_parser("module", help="the modules this criterion holds: its record, and each tree against it")
    mods = p.add_subparsers(dest="module_command", required=True)
    q = mods.add_parser("list", help="each installed module: id, version, source, commit, hash (no network)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser("install", help="install a module into a deployment that has none (seeded as init does)")
    q.add_argument("source", help="the module: its directory, release zip, or git URL[@ref]")
    q.add_argument(
        "--kernel",
        type=Path,
        help="framework/kernel of the release this deployment is at (default: this checkout's, else the kernel "
        "this catalyst carries)",
    )
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser("trust", help="let this machine run the program behind a module's command group")
    q.add_argument("id", help="the installed module")
    q.add_argument("--yes", action="store_true", help="the user agreed to run it here (exit 3 without)")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser("available", help="the releases at the module's recorded repository (the network)")
    q.add_argument("id", help="the installed module")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser("upgrade", help="move the installed module to another release, through `sync plan|apply`")
    q.add_argument("id", help="the installed module")
    q.add_argument("source", nargs="?", help="directory, release zip or git URL[@ref] (default: the recorded URL)")
    q.add_argument(
        "--kernel",
        type=Path,
        help="framework/kernel of the release this deployment is at (default: this checkout's, else the kernel "
        "this catalyst carries)",
    )
    q.add_argument("--base-kernel", type=Path, help="the kernel the deployment was composed from (default: --kernel)")
    q.add_argument("--cli", type=Path, help="the catalyst.pyz to vendor (default: the release's, or built)")
    q.add_argument(
        "--commands-dir",
        type=Path,
        help="where an older catalyst wrote the project's command files, to retire them (default: .claude/commands)",
    )
    q.add_argument("--plan", action="store_true", help="list what would change, write nothing")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser(
        "verify", help="recompute each module's hash and compare it with the record (exit 1 on a difference)"
    )
    q.add_argument("id", nargs="?", help="one module (default: all)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module)
    q = mods.add_parser(
        "audit",
        help="a module checkout's role-ownership audit: its own roles only, no kernel or other module role named "
        "(exit 1 on an error; no deployment needed)",
    )
    q.add_argument("path", type=Path, help="the module's checkout (the folder holding its module.yaml)")
    q.add_argument("--kernel", type=Path, help="the framework/kernel to audit against (default: this catalyst's)")
    q.add_argument("--warnings", action="store_true", help="also print the warnings")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_module_audit)

    p = sub.add_parser("where", help="the project's criterion: the home store, or a legacy working copy")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_where)

    from catalyst import settings as settings_mod

    p = sub.add_parser(
        "settings", help="this machine's settings ($CATALYST_HOME/settings.toml): log and journal rotation"
    )
    sset = p.add_subparsers(dest="settings_command", required=True)
    q = sset.add_parser("show", help="every setting, its value and default")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_settings)
    q = sset.add_parser("set", help="store one setting")
    q.add_argument("key", choices=settings_mod.KEYS, metavar="key", help=", ".join(settings_mod.KEYS))
    q.add_argument("value", help=f"a period ({'|'.join(settings_mod.PERIODS)}) or a whole number >= 0")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_settings)
    q = sset.add_parser("reset", help="put one setting back to its default")
    q.add_argument("key", choices=settings_mod.KEYS, metavar="key", help=", ".join(settings_mod.KEYS))
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_settings)

    from catalyst import agents as agents_mod  # the agents catalyst can wire

    p = sub.add_parser("agent", help="wire catalyst into an agent at user level (MCP server, hooks), never a project")
    ags = p.add_subparsers(dest="agent_command", required=True)
    for verb, text in (
        ("install", "add catalyst to the agent's user-level configuration"),
        ("uninstall", "remove catalyst's entries from it"),
    ):
        q = ags.add_parser(verb, help=text)
        q.add_argument("agent", choices=agents_mod.AGENTS)
        q.set_defaults(func=cmd_agent)
    q = ags.add_parser("status", help="which agents have catalyst, and which `agent run` can drive")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_agent)
    q = ags.add_parser("run", help="dispatch a command to the project's agent; stream what it does and what it cost")
    q.add_argument("command", help="a command of CODE-OF-CONDUCT.md §4, e.g. check-rules")
    q.add_argument("arguments", nargs=argparse.REMAINDER, help="its arguments, as typed after the slash command")
    q.add_argument("--agent", help="this run's agent (default: the one `catalyst open --agent` records)")
    q.add_argument("--json", action="store_true", help="the events as JSON lines (spec/run-event.schema.json)")
    q.set_defaults(func=cmd_agent_run)
    q = ags.add_parser("runs", help="this user's logged runs for the project, with what each cost")
    q.add_argument("--limit", type=int, help="only the last N")
    q.add_argument("--json", action="store_true", help="the log's lines (spec/runs.schema.json)")
    q.set_defaults(func=cmd_agent_runs)

    p = sub.add_parser("mcp", help="serve catalyst to an agent over MCP (stdio): its commands, CLI, invariants")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("task", help="run a criterion task (Taskfile.common.yml) from the project's root")
    p.add_argument("name", nargs="?", help="the task, i.e. the command name (none: list them)")
    p.add_argument("task_args", nargs=argparse.REMAINDER, help="-- <arguments> for the command")
    p.set_defaults(func=cmd_task)

    p = sub.add_parser("runtime", help="the per-version runtime, the launcher, the criterion's .venv")
    rs = p.add_subparsers(dest="runtime_command", required=True)
    q = rs.add_parser("install", help="build this version's runtime, install the launcher, fill the criterion's .venv")
    q.set_defaults(func=cmd_runtime)
    q = rs.add_parser("status", help="runtimes, launcher and the criterion's runtime version")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_runtime)
    q = rs.add_parser(
        "prune",
        help="remove the runtimes no criterion in catalyst's home uses (a dry run without --yes)",
    )
    q.add_argument("--yes", action="store_true", help="remove them; without it, only list them")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_runtime)

    p = sub.add_parser("move", help="move a legacy deployment into $HOME/.catalyst, or rename a project")
    mg = p.add_mutually_exclusive_group(required=True)
    mg.add_argument(
        "--to-home",
        action="store_true",
        help="symlink, in-project directory or submodule -> $CATALYST_HOME/projects/<name>/criterion",
    )
    mg.add_argument("--name", help="rename a home-store project")
    p.add_argument("--no-runtime", action="store_true", help="do not fill the criterion's .venv now")
    p.add_argument("--as", dest="as_user", help="you, as logged in, recorded in the journal (fw-IDENTITY-000002)")
    p.set_defaults(func=cmd_move)

    p = sub.add_parser(
        "migrate",
        help=(
            "what this deployment is behind on (legacy layout, unjournaled files, templates, .criterion paths, "
            "a flat catalyst.toml, judgment steps); "
            "--apply takes the mechanical part"
        ),
    )
    p.add_argument(
        "--kernel",
        type=Path,
        help="framework/kernel of a catalyst checkout, or a kernel release (dir or zip); default: this checkout's, "
        "else the one catalyst.pyz carries",
    )
    p.add_argument("--apply", action="store_true", help="move a legacy layout and add the templates, journaled")
    p.add_argument(
        "--template",
        action="append",
        metavar="TYPE",
        help="with --apply: also add this module type's new template (its prefix or template name, or `all`)",
    )
    p.add_argument(
        "--sections",
        action="store_true",
        help="with --apply: no longer needed, --apply always writes a flat catalyst.toml in sections; still accepted",
    )
    p.add_argument(
        "--decline",
        action="append",
        metavar="TYPE",
        help="record that you do not want this module type's new template (its prefix or name, or `all`), journaled; "
        "it is no longer offered until the module ships a different one",
    )
    p.add_argument(
        "--keep",
        action="append",
        metavar="FILE[:N,...]",
        help="keep as written the lines of this criterion file (relative to the criterion) that name `.criterion`, "
        "all or the numbered ones, journaled: no longer listed or rewritten while the line is unchanged (BUG-000106)",
    )
    p.add_argument("--since", metavar="VERSION", help="list the judgment steps of every migration after this kernel")
    p.add_argument("--no-runtime", action="store_true", help="when moving: do not fill the criterion's .venv now")
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--json", action="store_true", help="machine-readable output (JSON on stdout)")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("workspace", help="a VS Code workspace's meta criterion: shared rules, users, roles")
    wss = p.add_subparsers(dest="workspace_command", required=True)
    q = wss.add_parser("init", help="create the meta criterion and make the folders with a catalyst.toml members")
    q.add_argument("file", help="the <name>.code-workspace file")
    q.add_argument("--user", help="the installer's name, as catalyst-users knows them (default: git config user.name)")
    q.add_argument("--git-username")
    q.add_argument("--identity-issuer", help="catalyst-users: the provider's issuer URL (design 29)")
    q.add_argument("--identity-client", help="its public client (default: catalyst-cli)")
    q.add_argument("--catalyst-client", help="the client whose roles are catalyst grants (default: catalyst)")
    q.add_argument("--kernel", type=Path, help="framework/kernel (default: this checkout's)")
    q.set_defaults(func=cmd_workspace)
    q = wss.add_parser("status", help="the workspace's criterion and which folders are members")
    q.add_argument("file", help="the <name>.code-workspace file")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_workspace)
    q = wss.add_parser(
        "upgrade",
        help="record the installed catalyst's release as the workspace criterion's kernel (version.txt), "
        "journaled; sync does not touch a workspace criterion (BUG-000096)",
    )
    q.add_argument("file", help="the <name>.code-workspace file")
    q.add_argument("--as", dest="as_user", help="you, as logged in: names only the verified identity")
    q.set_defaults(func=cmd_workspace)
    q = wss.add_parser(
        "fetch",
        help="clone the workspace criterion a member criterion's workspace.json names (CI; read token in "
        "$CATALYST_WORKSPACE_TOKEN); never fails",
    )
    q.add_argument("--criterion", default=".", help="the member criterion's working copy (default: .)")
    q.set_defaults(func=cmd_workspace)

    p = sub.add_parser("index", help="regenerate entity indexes from the artifact files")
    ix = p.add_subparsers(dest="index_command", required=True)
    q = ix.add_parser("regen", help="rewrite every <folder>/<folder>.md index")
    q.add_argument("--check", action="store_true", help="change nothing; exit 1 if any index is stale")
    q.add_argument("--diff", action="store_true", help="with --check, show what would change")
    q.set_defaults(func=cmd_index)

    p = sub.add_parser("analysis", help="four-eyes analysis of existing code (ANALYSIS-PLAYBOOK.md)")
    an_sub = p.add_subparsers(dest="analysis_command", required=True)
    q = an_sub.add_parser("start", help="open an analysis: scope, mode, code state, inventory")
    q.add_argument("scope", nargs="*", default=["."], help="paths to analyse (default: the whole project)")
    q.add_argument(
        "--mode",
        choices=["bootstrap", "incremental"],
        default="incremental",
        help="bootstrap: no rules yet; incremental: find what the rules miss (default)",
    )
    q.add_argument("--name", help="a short name for the record")
    q.add_argument(
        "--passes",
        type=int,
        choices=[1, 2],
        help="independent passes: 2, four-eyes (default), or 1; the deployment's default is catalyst.toml's "
        "analysis_passes",
    )
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("record", help="store one independent pass's findings (JSON)")
    q.add_argument("id")
    q.add_argument("--pass", dest="which", required=True, choices=["A", "B", "a", "b"])
    q.add_argument("file", help="the pass's findings file")
    q.add_argument("--replace", action="store_true", help="replace a pass recorded by mistake")
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("diff", help="match the two passes: agreed, conflicting, A-only, B-only")
    q.add_argument("id")
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("reconcile", help="store the reconciler's list (every finding accounted for)")
    q.add_argument("id")
    q.add_argument("file")
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("decide", help="record the user's decision on one reconciled finding")
    q.add_argument("id")
    q.add_argument("finding")
    q.add_argument("verdict", choices=["accept", "reject"])
    q.add_argument("--artifact", help="the domain code, rule ID or artifact ID an accepted finding became")
    q.add_argument("--reason")
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("close", help="close once every finding is decided and accepted ones exist")
    q.add_argument("id")
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("abandon", help="stop an analysis, with the reason")
    q.add_argument("id")
    q.add_argument("--reason", required=True)
    q.add_argument("--as", dest="as_user")
    q.add_argument("--json", action="store_true", help="what the verb did and the analysis after it (JSON)")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("status", help="an analysis's phase and what it still needs")
    q.add_argument("id")
    q.add_argument("--json", action="store_true", help="the full report: passes, diff, findings and decisions")
    q.set_defaults(func=cmd_analysis)
    q = an_sub.add_parser("list", help="every analysis in brief, newest first")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_analysis)

    p = sub.add_parser("reconcile", help="decide a reconciliation case (role-gated: full, propose, none)")
    p.add_argument("case", help="the RECON- case ID")
    p.add_argument("verb", choices=["accept", "accept-with-edits", "reject", "propose", "close"])
    p.add_argument("--text", help="propose: the proposed resolution (a new Revisions row)")
    p.add_argument(
        "--from",
        dest="from_file",
        help="a proposal: the content it now proposes (propose) or accepts (accept-with-edits); - reads stdin",
    )
    p.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser(
        "try", help="make one change on a scratch copy of the criterion and say what it would do (nothing is kept)"
    )
    p.add_argument("--json", action="store_true")
    p.add_argument("--keep", action="store_true", help="keep the scratch copy, to look inside")
    p.add_argument("--proposal", help="try accepting this proposal (`reconcile <case> accept`)")
    p.add_argument("--as", dest="as_user", help="with --proposal: you, as logged in, accepting it (fw-IDENTITY-000002)")
    p.add_argument(
        "change", nargs=argparse.REMAINDER, help="the verb and its arguments, e.g. status set REQ-000004 Done"
    )
    p.set_defaults(func=cmd_try)

    p = sub.add_parser("propose", help="propose a change to an entity or rule document, decided by someone else")
    p.add_argument("id", help="the entity, or a rule (its document is what is proposed)")
    p.add_argument("--from", dest="from_file", required=True, help="the proposed content of its file; - reads stdin")
    p.add_argument("--title", help="the case's title (default: Proposed change to <ID>)")
    p.add_argument("--as", dest="as_user", help="you, as logged in, proposing (fw-IDENTITY-000002)")
    p.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    p.add_argument("--tier", help="the change's ceremony tier, one the active module declares")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("why", help="explain a law (L1…), an invariant (INV-n), a meta-rule or an ID")
    p.add_argument("item", help="L3, INV-17, rr-META-012, a rule or artifact ID")
    p.set_defaults(func=cmd_why)

    p = sub.add_parser("open", help="make the project ready on this machine (join, runtime) and say where it stands")
    p.add_argument("--fetch", action="store_true", help="fetch the shared copy first")
    p.add_argument("--agent", help="record the agent this user works with (catalyst task dispatches to it)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("share", help="the criterion's sharing driver: info, status, pull, push")
    ss = p.add_subparsers(dest="share_command", required=True)
    q = ss.add_parser("info", help="the driver, where the shared copy is, what it can do")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_share)
    q = ss.add_parser("status", help="this criterion against its shared copy")
    q.add_argument("--fetch", action="store_true", help="fetch the shared copy first")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_share)
    q = ss.add_parser(
        "pull",
        help="bring in what the shared copy has (git: refuses with unpublished work; server: merges by part, and asks about what both changed)",
    )
    _add_answers(q)
    q.set_defaults(func=cmd_share)
    q = ss.add_parser("push", help="publish this criterion's changes (git: a topic branch and a pull request)")
    q.add_argument("-m", "--message", required=True, help="what the change is (commit message, pull request title)")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--no-pr", action="store_true", help="git: push the branch without opening a pull request")
    q.add_argument("--yes", action="store_true", help="the user agreed to publish what the preview shows (INV-4)")
    q.add_argument(
        "--propose",
        action="store_true",
        help="the user agreed: what others decide of the changes becomes proposals for them, and the rest is published",
    )
    _add_answers(q)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_share)
    q = ss.add_parser("create", help="publish a local-only criterion for the first time (git, or a server)")
    q.add_argument("url", help="the criterion repository (empty, or holding this history), or a server's URL")
    q.add_argument("--driver", choices=("git", "serve"), default="git", help="git (default) or a catalyst serve server")
    q.add_argument(
        "--as", dest="as_user", help="serve: you, as logged in, signing the journal entry (fw-IDENTITY-000002)"
    )
    q.add_argument("--branch", default="criterion", help="the shared branch (default: criterion)")
    q.add_argument("--protect", action="store_true", help="also require pull requests and the check (GitHub)")
    q.add_argument("--yes", action="store_true", help="the user agreed to publish (INV-4)")
    q.set_defaults(func=cmd_share)
    q = ss.add_parser("join", help="bring a shared criterion to this machine (a project with catalyst.toml)")
    q.add_argument("url", nargs="?", default=None, help="the criterion repository, when catalyst.toml names none")
    q.set_defaults(func=cmd_share)
    q = ss.add_parser("login", help="keep this user's token for a catalyst serve server (in catalyst's home)")
    q.add_argument("url", help="the server's URL, as catalyst.toml's share_url names it")
    q.add_argument("--token", help="the token (default: read one line on stdin)")
    q.set_defaults(func=cmd_share)

    p = sub.add_parser("serve", help="run a server that shares criteria between people (and manage its tokens)")
    p.add_argument("--db", help="the server's database (default: $CATALYST_HOME/serve/serve.db)")
    p.add_argument("--host", default="127.0.0.1", help="the address to listen on (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=None, help="the port (default: 8765; --local: one the system picks)")
    p.add_argument(
        "--local",
        action="store_true",
        help="serve this project's own criterion read-only, on 127.0.0.1, for a client on this machine",
    )
    # the global --project, also accepted after `serve`; never overwritten by a default of its own
    p.add_argument("--project", default=argparse.SUPPRESS, help="--local: the project (default: the current directory)")
    p.add_argument(
        "--allow-origin",
        action="append",
        metavar="ORIGIN",
        help="let pages of this origin read (`https://host[:port]`, repeatable; --local adds catalyst.toml's "
        "embed_origins); each read still needs its reader's token, and nothing is written",
    )
    p.add_argument(
        "--static",
        type=Path,
        help="--local: also serve this directory's files outside /v1 (`/` is its index.html); "
        "the start line gives the page's URL with the token",
    )
    p.add_argument(
        "--identity-issuer",
        help="also accept this identity provider's access tokens, by introspection (fw-IDENTITY-000005); "
        "the API client's secret is read from CATALYST_IDENTITY_API_SECRET",
    )
    p.add_argument(
        "--criterion",
        metavar="NAME",
        help="the criterion this database serves, its project_name: recorded once, another later is refused; a "
        "pusher who administers it in catalyst-users holds every grant (fw-IDENTITY-000011)",
    )
    p.add_argument(
        "--identity-api-client",
        default="catalyst-api",
        help="--identity-issuer: the confidential client the server introspects with, and the audience a token "
        "must carry (default: catalyst-api)",
    )
    vs = p.add_subparsers(dest="serve_command")
    q = vs.add_parser("token", help="issue, list or revoke the tokens users sign with")
    q.add_argument("action", choices=("issue", "list", "revoke"))
    q.add_argument("who", nargs="?", help="issue: the user's userid; revoke: the token's number")
    q = vs.add_parser("key", help="the master key of the membership ledger: init, escrow, recover (fw-IDENTITY-000013)")
    q.add_argument("action", choices=("init", "escrow", "recover"))
    q.add_argument(
        "--key-command",
        help="init: a command printing the master key (base64), a key-management service's; default: a new key "
        "in this host's keychain",
    )
    q.add_argument("--holder", action="append", default=[], help="escrow: an admin who holds a share (repeatable)")
    q.add_argument("--threshold", type=int, help="escrow: how many shares recover the key")
    q.add_argument("--out", type=Path, help="escrow: the directory each holder's share file is written to")
    q.add_argument("--share", action="append", default=[], type=Path, help="recover: a share file (repeatable)")
    q.add_argument("--reason", default="", help="recover: why the break-glass copy is used")
    q = vs.add_parser(
        "landing", help="where the server lands what it accepted: connect, tick, list, retry (fw-STRUCTURE-000024)"
    )
    q.add_argument("action", choices=("connect", "tick", "list", "retry"))
    q.add_argument("target", nargs="?", help="connect: the criterion repository's URL; retry: the landing's number")
    q.add_argument(
        "--forge", choices=("github", "gitlab", "forgejo", "git"), default="git", help="connect: the repository's host"
    )
    q.add_argument("--api", help="connect: a self-hosted forge's REST root (its `/api/v4` or `/api/v1` URL)")
    q.add_argument("--token-command", help="connect: a command printing the push and API token (never stored)")
    q.add_argument("--name", default="serve-landing", help="connect: the credential's name, as the policy names it")
    q.add_argument("--branch", default="criterion", help="connect: the shared branch (default: criterion)")
    q.add_argument("--yes", action="store_true", help="connect: the user agreed the server pushes there (INV-4)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q = vs.add_parser("members", help="the membership ledger: open, check, fingerprint (fw-IDENTITY-000012)")
    q.add_argument("action", choices=("open", "check", "fingerprint"))
    q.add_argument("--reason", default="", help="open: why")
    q.add_argument("--yes", action="store_true", help="open: the Admin agreed to the members it adopts (INV-4)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser(
        "members", help="a served criterion's members, through its server: list, add, remove, adopt (design 32)"
    )
    p.add_argument("action", choices=("list", "add", "remove", "adopt"))
    p.add_argument("member", nargs="?", help="add, remove, adopt: the person's username at the identity provider")
    p.add_argument("--reason", default="", help="why (add, remove, adopt)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_members)

    p = sub.add_parser("criterion", help="shared deployments on git: submodule, pull requests")
    cs = p.add_subparsers(dest="criterion_command", required=True)
    q = cs.add_parser("status", help="the working copy against the shared branch")
    q.add_argument("--fetch", action="store_true")
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser(
        "create", help="version the working copy for sharing; with a URL, publish it as the .criterion submodule"
    )
    q.add_argument(
        "url",
        nargs="?",
        default=None,
        help="the criterion repository (empty, or already holding this history); without it "
        "the working copy is versioned strictly locally, and push/sync/join ask for it",
    )
    q.add_argument("--branch", default="criterion", help="the shared branch (default: criterion)")
    q.add_argument("--yes", action="store_true", help="with a URL: the user agreed to publish (INV-4)")
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("join", help="check out a shared deployment in a clone of the product")
    q.add_argument("--url", help="the criterion repository, when the product has no .criterion submodule yet")
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("push", help="commit, rebase, check, push a topic branch, open a pull request")
    q.add_argument("-m", "--message", required=True, help="commit message / pull request title")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--no-pr", action="store_true", help="push the branch without opening a pull request")
    q.add_argument("--url", help="the criterion repository, when the deployment is still local only")
    q.add_argument("--yes", action="store_true", help="the user agreed to publish what the preview shows (INV-4)")
    q.add_argument(
        "--propose",
        action="store_true",
        help="the user agreed: what others decide of the changes becomes proposals for them, and the rest is published",
    )
    _add_answers(q)
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("sync", help="fast-forward to the shared branch (refuses with local work)")
    q.add_argument("--url", help="the criterion repository, when the deployment is still local only")
    q.add_argument("--yes", action="store_true", help="with --url: the user agreed to publish (INV-4)")
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("combined", help="what pull requests merged one after the other made wrong together")
    q.add_argument("--since", metavar="REV", help="only merges after this commit (default: the latest 10 of all)")
    q.add_argument("--open", action="store_true", help="open a case for each, for a person to decide")
    q.add_argument(
        "--as",
        dest="as_user",
        help="you, as logged in: names only the verified identity, never another person (fw-IDENTITY-000002)",
    )
    q.add_argument("--json", action="store_true", help="machine-readable output (JSON on stdout)")
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("integrity", help="fail if a merge lost any ID, index row or journal line")
    q.add_argument("--head", default="HEAD")
    q.add_argument(
        "--parent", action="append", help="compare against this revision (repeatable; default: the head's own parents)"
    )
    q.set_defaults(func=cmd_criterion)
    q = cs.add_parser("protect", help="branch protection for the shared branch (GitHub)")
    q.add_argument("--yes", action="store_true", help="apply it (without: show what would be set)")
    q.set_defaults(func=cmd_criterion)

    p = sub.add_parser("identity", help="catalyst-users, which people sign through, and your login (design 29)")
    ids_ = p.add_subparsers(dest="identity_command", required=True)
    q = ids_.add_parser("configure", help="point the deployment at catalyst-users (writes IAM/identity.json)")
    q.add_argument("--provider", default="keycloak", choices=("keycloak", "static"), help="the catalyst-users backend")
    q.add_argument("--issuer", help="the provider's issuer URL, e.g. `https://id.example.com/realms/catalyst`")
    q.add_argument("--client", help="the public client with the device grant (default: catalyst-cli)")
    q.add_argument("--catalyst-client", help="the client whose roles are catalyst grants (default: catalyst)")
    q.add_argument("--link", help="first keep this retired user's userid as yours (`identity link`), then sign")
    q.add_argument("--as", dest="as_user", help="signer, under the provider in force before the change")
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.set_defaults(func=cmd_identity)
    for verb, text in (
        ("login", "log in with a code shown in your browser (the device flow), or --password"),
        ("logout", "revoke your session and delete your tokens"),
        ("whoami", "who catalyst-users says you are: userid, groups, roles, grants (verified now)"),
        ("status", "the provider, whether you are logged in, and whether the provider confirms it when reachable"),
    ):
        q = ids_.add_parser(verb, help=text)
        q.add_argument("--issuer", help="a provider's issuer URL, outside any deployment (e.g. before `catalyst init`)")
        q.add_argument("--client", help="with --issuer: its public client (default: catalyst-cli)")
        if verb != "logout":
            q.add_argument("--json", action="store_true")
        if verb == "whoami":
            q.add_argument("--as", dest="as_user", help="the tests' static backend: which declared person")
        if verb == "login":
            q.add_argument(
                "--password",
                action="store_true",
                help="log in with your username and password instead: the password from --password-command, else "
                "one line of standard input, else asked; never an argument (catalyst-users' id-AUTH-000007)",
            )
            q.add_argument("--username", help="with --password: who logs in (asked on a terminal when not given)")
            q.add_argument(
                "--password-command", help="with --password: a command printing the password (run without a shell)"
            )
        q.set_defaults(func=cmd_identity, json=False)
    q = ids_.add_parser(
        "single",
        help="make the criterion single-user (fw-IDENTITY-000016): you, an admin here, become its one person, the "
        "jōshi, tied to this account and machine",
    )
    q.add_argument(
        "--mode",
        default="jōshi",
        choices=["duke", "duchess", "jōshi", "joshi"],
        help="the jōshi's title: duke, duchess or jōshi, the same role and rights (default: jōshi)",
    )
    q.add_argument("--as", dest="as_user", help="you, as logged in: names only the verified identity")
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.set_defaults(func=cmd_identity)
    q = ids_.add_parser(
        "multi",
        help="move a single-user criterion to catalyst-users: the jōshi, logged in there, keeps their userid",
    )
    q.add_argument("--issuer", help="the provider's issuer URL (default: the pointer it had before single-user)")
    q.add_argument("--provider", default="keycloak", choices=("keycloak", "static"), help="the catalyst-users backend")
    q.add_argument("--client", help="the public client with the device grant (default: catalyst-cli)")
    q.add_argument("--catalyst-client", help="the client whose roles are catalyst grants (default: catalyst)")
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.set_defaults(func=cmd_identity)
    q = ids_.add_parser(
        "rebind", help="tie a single-user criterion's jōshi to this account and machine (journaled, both named)"
    )
    q.add_argument(
        "--new-account",
        action="store_true",
        help="this OS account has another username than the bound one: tie the criterion to it instead",
    )
    q.add_argument("--intent", action="append", help="why (repeatable; journaled)")
    q.set_defaults(func=cmd_identity)
    q = ids_.add_parser(
        "start",
        help="start catalyst-users (`docker compose up -d` in its checkout), wait for its realm, and log the run in "
        "$CATALYST_HOME/services/catalyst-users/logs/runs.log (fw-IDENTITY-000018)",
    )
    q.add_argument("--dir", help="the catalyst-users checkout (default: the last logged start's)")
    q.add_argument("--issuer", help="the realm to wait for (default: the deployment's, else localhost:8080's catalyst)")
    q.add_argument(
        "--wait", type=float, default=90.0, help="seconds to wait for the realm to answer (default 90; 0: do not wait)"
    )
    q.add_argument("--last", action="store_true", help="print the latest logged run, a start or a stop; start nothing")
    q.set_defaults(func=cmd_identity)
    q = ids_.add_parser(
        "stop",
        help="stop catalyst-users (`docker compose stop` in its checkout, keeping its containers) and log the run in "
        "$CATALYST_HOME/services/catalyst-users/logs/runs.log (fw-IDENTITY-000018)",
    )
    q.add_argument("--dir", help="the catalyst-users checkout (default: the last logged run's)")
    q.set_defaults(func=cmd_identity)
    q = ids_.add_parser("link", help="keep a retired user's userid as yours, once (migration 0.106.0)")
    q.add_argument("user", help="the retired user (name, username or userid), who must be you")
    q.add_argument("--as", dest="as_user", help="the tests' static backend: which declared person")
    q.set_defaults(func=cmd_identity, json=False)

    p = sub.add_parser("userid", help="userid operations")
    uid = p.add_subparsers(dest="userid_command", required=True)
    q = uid.add_parser("gen", help="draw a new unique userid (INV-26)")
    q.set_defaults(func=cmd_userid)
    _offer_preview(parser)
    _fill_help(parser)
    return parser


# commands that never end with the status line: long-running, about the status itself, or for machines
_NO_STATUS_LINE = {"check", "hook", "mcp", "serve", "init", "agent", "spec", "help", "settings"}


def _status_line(args) -> None:
    """The last check's result after a command, on an interactive terminal only (brand item 9, `09` §5.4):
    on stderr, so a pipe never sees it; never for `--json`; `CATALYST_FOOTER=0` turns it off."""
    if os.environ.get("CATALYST_FOOTER") == "0" or getattr(args, "json", False):
        return
    if getattr(args, "command", None) in _NO_STATUS_LINE:
        return
    if not (sys.stdout.isatty() and sys.stderr.isatty()):
        return
    try:
        from catalyst.check import status_line

        print(status_line(open_deployment(args)), file=sys.stderr)
    except Exception:  # the status line never fails a command
        return


_GLOBAL_WITH_VALUE = ("--project", "--working-copy")


def _writing_verb(argv: list[str]) -> int | None:
    """Where a writing verb (`trial.VERBS`) starts in `argv`, after the global options; None if none does."""
    from catalyst.trial import VERBS

    i = 0
    while i < len(argv):
        token = argv[i]
        if token in _GLOBAL_WITH_VALUE:
            i += 2
        elif token.startswith(tuple(f"{o}=" for o in _GLOBAL_WITH_VALUE)):
            i += 1
        else:
            return i if token in VERBS else None
    return None


def _preview_and_forewarned(argv: list[str]) -> tuple[list[str], list[str] | None]:
    """A writing verb's `--preview` (design 31: `catalyst try` of the same change) and `--forewarned` (the change
    tried first, its added findings recorded in its journal entry). Returns the arguments to parse, and the change
    to try first when `--forewarned` is given."""
    start = _writing_verb(argv)
    if start is None or not {"--preview", "--forewarned"} & set(argv[start:]):
        return argv, None
    head, change = argv[:start], [a for a in argv[start:] if a not in ("--preview", "--forewarned")]
    if "--preview" in argv[start:]:
        wants_json = "--json" in change
        return [*head, "try", *(["--json"] if wants_json else []), *[a for a in change if a != "--json"]], None
    return [*head, *change], [a for a in change if a != "--json"]


def _forewarn(args, change: list[str]) -> bool:
    """Try the change first; what it would add to `check` goes into its journal entry, and is said. False when the
    trial itself could not run (its reason said); a refused change goes on, to be refused for real."""
    from catalyst import trial

    try:
        report = trial.attempt(open_deployment(args), change)
    except trial.TryError as exc:
        print(f"catalyst: {exc}", file=sys.stderr)
        return False
    added = report["check"]["added"] if report["ok"] else []
    if not added:
        return True
    said = "; ".join(f"{f['level']}: {f['text']}" for f in added)
    args.intent = [*(getattr(args, "intent", None) or []), f"forewarned: {len(added)} finding(s) added: {said}"]
    print(f"catalyst: forewarned, made anyway: {len(added)} finding(s) added", file=sys.stderr)
    for f in added:
        print(f"  + {f['level']}: {f['text']}", file=sys.stderr)
    return True


# Commands that find the project themselves: `--working-copy`, which names a criterion, means nothing to them.
_PROJECT_ONLY = (
    "cmd_where",
    "cmd_open",
    "cmd_mcp",
    "cmd_task",
    "cmd_runtime",
    "cmd_move",
    "cmd_migrate",
    "cmd_init",
    "cmd_serve",
    "cmd_workspace",
    "cmd_hook_start",
)


def _working_copy_refused(args) -> bool:
    """`--working-copy` given to a command that would ignore it: said, never silently ignored (a usage error)."""
    func = getattr(args, "func", None)
    if not getattr(args, "working_copy", None) or getattr(func, "__name__", "") not in _PROJECT_ONLY:
        return False
    name = func.__name__.removeprefix("cmd_").replace("_", " ")
    print(
        f"catalyst: {name} works on a project, not a working copy: give --project (or run it from the project) "
        "instead of --working-copy",
        file=sys.stderr,
    )
    return True


def main(argv: list[str] | None = None) -> int:
    """The `catalyst` command line: run one subcommand and return its exit code.

    Every run, whatever its outcome, is appended to its part's command log (fw-STRUCTURE-000040,
    `command_log`): its exit code, and the error when it failed.
    """
    from datetime import UTC, datetime

    from catalyst import command_log

    raw = list(sys.argv[1:] if argv is None else argv)
    started = datetime.now(UTC)
    failure: list[str] = []  # the error a failed run reported, for its log line
    code = 1
    try:
        code = _run(raw, failure)
        return code
    except SystemExit as exc:  # argparse's usage errors and --help, a subcommand's own exit
        code = command_log.exit_code(exc.code)
        if code and not isinstance(exc.code, int) and exc.code is not None:
            failure.append(str(exc.code))
        raise
    except BaseException as exc:  # an unexpected error, or Ctrl-C: logged, then raised as before
        code = 130 if isinstance(exc, KeyboardInterrupt) else 1
        failure.append(f"{type(exc).__name__}: {exc}")
        raise
    finally:
        command_log.record(raw, started, code, failure[-1] if failure else None)


def _run(argv: list[str], failure: list[str]) -> int:
    """`main`'s work: parse `argv`, run its subcommand, report catalyst's own errors; each reported error is
    appended to `failure` for the command log."""
    from catalyst import command_groups

    for stream in (sys.stdout, sys.stderr):  # UTF-8 out, whatever the code page (cp1252), so
        if hasattr(stream, "reconfigure"):  # git and hooks read it back; degrade, never crash
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    try:
        code = _run_group(argv, parser)
    except (command_groups.GroupError, OSError) as exc:
        failure.append(str(exc))
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    if code is not None:
        return code
    if groups_help := _groups_help(argv):
        parser.epilog, parser.formatter_class = groups_help, argparse.RawDescriptionHelpFormatter
    argv, forewarn = _preview_and_forewarned(argv)
    args = parser.parse_args(argv)
    if _working_copy_refused(args):
        failure.append("a project-only command was given --working-copy")
        return EXIT_USAGE
    try:
        if forewarn is not None and not _forewarn(args, forewarn):
            return 1
        code = args.func(args)
        _status_line(args)
        return code
    except (IdError, JournalError, CriterionError, AnalysisError, ShareError) as exc:
        failure.append(str(exc))
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1
    except (DeploymentNotFound, project_file.OldLayoutError) as exc:  # WorkingCopyMissing too: no deployment to work on
        failure.append(str(exc))
        print(f"catalyst: {exc}", file=sys.stderr)
        return EXIT_NO_DEPLOYMENT
    except OSError as exc:  # e.g. git missing, unreadable file
        failure.append(str(exc))
        print(f"catalyst: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
