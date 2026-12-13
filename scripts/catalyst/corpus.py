"""Parse a deployment's working copy into plain data: rules, domains, users,
artifacts and index registrations.

Artifacts are the active module's (and the kernel's) per-file entities:
Markdown files named `<PREFIX>-NNNNNN-<summary>.md` whose fields live in a
`| **Field** | value |` table. Free-form entity types (ETD
`naming: free-form`, e.g. a roadmap whose items are table rows) are read as
row tables instead.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from catalyst.deployment import Deployment
from check_deployment import (
    DOMAIN_CODE,
    RULE_HEADING_RE,
    TEMPLATE_RE,
    TEMPLATES_CATALOG_RE,
)
from module_loader import ETD

FIELD_ROW_RE = re.compile(r"^\|\s*\*\*(.+?)\*\*\s*\|")
TICKED_RE = re.compile(r"`([^`]+)`")
H1_RE = re.compile(r"^#\s+(.*)$")
DOMAIN_ROW_RE = re.compile(r"^\|\s*\[?`([A-Z][A-Z0-9_.]*)`")
LINK_ID_RE = re.compile(r"^\|\s*\[`?([A-Za-z]+-[0-9]{3,6}(?:-[A-Za-z0-9]+)?)`?\]\(([^)]+)\)")
# A rule ID at the start of a citation or a file name: `<doc>-<DOMAIN>-NNNNNN`
# plus its signer's userid (8 characters, at least one uppercase — a slug is
# lowercase, so `<id>-<slug>` splits unambiguously).
META_ID_RE = re.compile(r"^(rr-[A-Z]+|INV(?:-[A-Z]+)?)-0*(\d+)(?:-[A-Za-z0-9]{8})?$")


def meta_key(value: str) -> tuple[str, int] | None:
    """A meta-rule or invariant ID by namespace and number, however it is
    written: `rr-META-021`, `rr-META-000021-Ab12Cd34` and `INV-SE-4` alike."""
    m = META_ID_RE.match(value.strip())
    return (m.group(1), int(m.group(2))) if m else None


RULE_ID_RE = re.compile(rf"^([a-z]+-{DOMAIN_CODE}-\d{{3,6}}(?:-(?=[A-Za-z0-9]{{0,7}}[A-Z])[A-Za-z0-9]{{8}})?)(?=-|$)")
TABLE_ID_RE = re.compile(r"^\|\s*`?([A-Z]+-[0-9]{6}(?:-[A-Za-z0-9]{8})?)`?\s*\|")
PLACEHOLDER_MARK = "owned by the active module"
# A rule's strength (FORMAT.md §5.2, decision S): a `**Strength**` line of its
# text, `must` when it states none.
STRENGTHS = ("must", "should", "may")
STRENGTH_RE = re.compile(r"^\s*(?:[-*]\s+)?\*\*Strength:?\*\*:?\s*`?([^`\s]*)`?", re.IGNORECASE)
EMPTY_VALUES = {"", "-", "—", "n/a", "none"}


def norm_field(name: str) -> str:
    """Field names compared loosely: case, punctuation and a trailing plural
    `(s)` or `s` are ignored ("Requirement(s)" == "Requirements")."""
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return key[:-1] if key.endswith("s") else key


def is_empty(raw: str) -> bool:
    text = raw.strip()
    return text.lower() in EMPTY_VALUES or text.startswith("*(none")


def is_unset(raw: str | None, allowed: Iterable[str] | None = ()) -> bool:
    """Whether a field holds no value: empty (`is_empty`), unless the text is one of the values its field allows. A
    module's enum value (`None`, `N/A`, `-`) is a value, never emptiness (INV-30: the kernel assumes nothing of a
    module's values)."""
    if raw is None:
        return True
    if not is_empty(raw):
        return False
    return raw.strip().strip("`").strip().lower() not in {a.lower() for a in allowed or ()}


def ref_values(raw: str) -> list[str]:
    """The IDs a field value cites: backticked tokens, else comma-separated
    bare tokens."""
    if is_empty(raw):
        return []
    ticked = TICKED_RE.findall(raw)
    if ticked:
        return [t.strip() for t in ticked if t.strip()]
    return [t.strip() for t in raw.split(",") if t.strip()]


@dataclass
class Rule:
    id: str
    file: Path
    line: int
    retired: bool = False
    inherited: bool = False  # from the project's workspace criterion (R3.1b), read-only
    stated: str | None = None  # its `**Strength**` line's value, as written

    @property
    def strength(self) -> str:
        return (self.stated or "must").lower()


@dataclass
class Artifact:
    id: str
    prefix: str
    file: Path
    title: str
    fields: dict[str, str] = field(default_factory=dict)  # raw name -> raw value

    def get(self, name: str) -> str | None:
        want = norm_field(name)
        for key, value in self.fields.items():
            if norm_field(key) == want:
                return value
        return None


@dataclass
class Corpus:
    rules: dict[str, list[Rule]] = field(default_factory=dict)
    indexed_rules: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    users: list[dict] = field(default_factory=list)
    artifacts: dict[str, list[Artifact]] = field(default_factory=dict)  # id -> defs
    by_prefix: dict[str, list[Artifact]] = field(default_factory=dict)
    index_rows: dict[str, dict[str, str]] = field(default_factory=dict)  # prefix -> id -> file
    row_items: dict[str, set[str]] = field(default_factory=dict)  # prefix -> ids
    # the module's `aliases:` by meta key: an old meta-rule ID -> what it is now
    aliases: dict[tuple[str, int], tuple[str, int]] = field(default_factory=dict)
    # a member whose workspace criterion is not on this machine (a CI runner
    # without its read token): the workspace's record, so what it would
    # resolve is reported unverified instead of dangling (BUG-000087)
    unreached_workspace: dict | None = None

    def unverified(self, value: str) -> bool:
        """`value` would resolve in the unreached workspace: a rule under one
        of its prefixes, or one of its domain codes, as its record lists them."""
        ws = self.unreached_workspace
        if not ws:
            return False
        if value in (ws.get("domains") or []):
            return True
        return RULE_ID_RE.match(value) is not None and value.split("-", 1)[0] in (ws.get("rule_prefixes") or [])

    def rule_id(self, value: str) -> str | None:
        """The rule a citation names: the ID itself, or `<id>-<slug>` (the
        rule's file name, as one-file-per-rule documents cite it), or an old
        meta-rule ID the module lists under `aliases:` (IDs are permanent:
        what cited it keeps resolving)."""
        if value in self.rules:
            return value
        m = RULE_ID_RE.match(value)
        if m and m.group(1) in self.rules:
            return m.group(1)
        key = meta_key(value)
        now = self.aliases.get(key) if key else None
        return next((r for r in self.rules if meta_key(r) == now), None) if now else None

    def all_ids(self) -> set[str]:
        ids = set(self.rules) | set(self.artifacts)
        for items in self.row_items.values():
            ids |= items
        return ids

    def user(self, name: str) -> dict | None:
        wanted = name.strip().lower()
        for u in self.users:
            if wanted in {str(u.get(k, "")).lower() for k in ("name", "git_username", "userid")}:
                return u
        return None


def _rules(root: Path) -> tuple[dict[str, list[Rule]], set[str]]:
    rules_dir = root / "rules"
    found: dict[str, list[Rule]] = {}
    indexed: set[str] = set()
    if not rules_dir.is_dir():
        return found, indexed
    index = rules_dir / "rules.md"
    if index.is_file():
        indexed = set(re.findall(rf"`([a-z]+-{DOMAIN_CODE}-\d+(?:-[A-Za-z0-9]+)*)`", index.read_text(encoding="utf-8")))
        indexed |= {m.group(1) for i in indexed if (m := RULE_ID_RE.match(i))}  # `<id>-<slug>` rows
    for f in sorted(rules_dir.rglob("*.md")):
        if (
            f.name == "rules.md"
            or TEMPLATE_RE.match(f.name)
            or TEMPLATES_CATALOG_RE.match(f.name)
            or "domains" in f.relative_to(rules_dir).parts
            or "templates" in f.relative_to(rules_dir).parts
        ):
            continue
        lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        own = RULE_ID_RE.match(f.stem)
        if own and not any(RULE_HEADING_RE.match(line) for line in lines):
            # one file per rule, named `<id>-<slug>.md` (FORMAT.md §5.1)
            rule = Rule(own.group(1), f, 1)
            rule.retired = any("🗑" in line and "status" in line.lower() for line in lines)
            rule.stated = next((m.group(1) for line in lines if (m := STRENGTH_RE.match(line))), None)
            found.setdefault(rule.id, []).append(rule)
            continue
        current: Rule | None = None
        for lineno, line in enumerate(lines, 1):
            m = RULE_HEADING_RE.match(line)
            if m and PLACEHOLDER_MARK in line:
                # a kernel placeholder for a module-owned meta-rule
                # (MODULE-SPECIFICATION.md §6.1), not a definition
                current = None
            elif m:
                current = Rule(m.group(1), f, lineno)
                found.setdefault(current.id, []).append(current)
                current.retired = "🗑" in line
            elif current is not None and line.startswith("#"):
                current = None
            elif current is not None and "🗑" in line and "status" in line.lower():
                current.retired = True
            elif current is not None and current.stated is None and (sm := STRENGTH_RE.match(line)):
                current.stated = sm.group(1)
    return found, indexed


def _domains(root: Path) -> set[str]:
    index = root / "rules" / "domains" / "domains.md"
    if not index.is_file():
        return set()
    codes = set()
    for line in index.read_text(encoding="utf-8").splitlines():
        m = DOMAIN_ROW_RE.match(line)
        if m:
            codes.add(m.group(1))
    return codes


def local_users(root: Path) -> list[dict]:
    """The people the deployment registered before catalyst-users (`IAM/users/users.json`, retired as
    `users.retired.json` by migration 0.106.0): history only, who signed before; none of them signs now."""
    for name in ("users.retired.json", "users.json"):
        path = root / "IAM" / "users" / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        users = data.get("users", []) if isinstance(data, dict) else []
        return [{**u, "active": False} for u in users if isinstance(u, dict)]
    return []


def _users(root: Path) -> list[dict]:
    """Everyone who signs or signed: the signers ledger's identities (fw-IDENTITY-000003), then the people
    registered before catalyst-users (history), each userid once. A ledger signer carries `iss` and `sub`, and no
    roles: those come from catalyst-users."""
    from catalyst import provider

    signers = [provider.as_user(e) for e in provider.ledger(root)]
    known = {str(u.get("userid")) for u in signers}
    return signers + [u for u in local_users(root) if str(u.get("userid")) not in known]


def _roles_at(root: Path) -> list[dict]:
    """The deployment's role catalogue: the names (and provider ids) of the latest roles template, which only shapes
    how roles are shown (fw-IDENTITY-000010); what a role grants is catalyst-users'."""
    folder = root / "IAM" / "roles" / "templates"
    found = sorted(
        (
            (int(m.group(1)), p)
            for p in folder.glob("TEMPLATE-ROLES-v*.json")
            if (m := re.search(r"-v(\d+)\.json$", p.name))
        ),
        reverse=True,
    )
    for _, path in found:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        roles = data.get("roles", []) if isinstance(data, dict) else []
        return [r for r in roles if isinstance(r, dict)]
    return []


def _workspace_root(dep: Deployment) -> Path | None:
    """The workspace criterion a member inherits from (R3.1b), if any."""
    import project_file

    name = project_file.workspace_of(dep.pointer or {})
    root = project_file.workspace_criterion(name) if name else None
    return root if root is not None and root.is_dir() and root != dep.root else None


def roles(dep: Deployment) -> list[dict]:
    """The deployment's roles, and a workspace member's inherited ones whose
    names it does not use itself (R3.1b): every role check reads these."""
    own = _roles_at(dep.root)
    root = _workspace_root(dep)
    if root is None:
        return own
    names = {str(r.get("name")) for r in own}
    return own + [r for r in _roles_at(root) if str(r.get("name")) not in names]


def parse_artifact(path: Path, prefix: str) -> Artifact | None:
    text = path.read_text(encoding="utf-8", errors="ignore")
    fields: dict[str, str] = {}
    title = ""
    for line in text.splitlines():
        if not title:
            h1 = H1_RE.match(line)
            if h1:
                heading = h1.group(1)
                title = heading.split("—", 1)[1].strip() if "—" in heading else heading.strip()
                continue
        m = FIELD_ROW_RE.match(line)
        if m and m.group(1).strip() not in fields:
            # cell 2 only: a third "notes" cell is not part of the value
            row = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            fields[m.group(1).strip()] = row[1] if len(row) > 1 else ""
    raw_id = fields.get("ID", "")
    ids = ref_values(raw_id)
    art_id = ids[0] if ids else ""
    if not art_id:
        m = re.match(rf"^({re.escape(prefix)}-\d{{6}})", path.name)
        art_id = m.group(1) if m else ""
    if not art_id:
        return None
    return Artifact(art_id, prefix, path, title, fields)


def _index_rows(index: Path) -> dict[str, str]:
    rows: dict[str, str] = {}
    if not index.is_file():
        return rows
    for line in index.read_text(encoding="utf-8").splitlines():
        m = LINK_ID_RE.match(line)
        if m:
            rows[m.group(1)] = m.group(2)
    return rows


def _row_items(folder: Path, prefix: str) -> set[str]:
    ids: set[str] = set()
    for f in folder.glob("*.md"):
        for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = TABLE_ID_RE.match(line)
            if m and m.group(1).startswith(prefix + "-"):
                ids.add(m.group(1))
    return ids


def _inherit_workspace(dep: Deployment, corpus: Corpus) -> None:
    """A member of a VS Code workspace (`workspace = "<name>"` in its
    catalyst.toml) also sees the workspace criterion's rules, domains and
    users, read-only; its own entries win on a clash (R3.1b). Roles are read
    through `roles`."""
    root = _workspace_root(dep)
    if root is None:
        import project_file

        name = project_file.workspace_of(dep.pointer or {})
        if name:
            corpus.unreached_workspace = project_file.workspace_record(dep.root) or {"name": name}
        return
    rules, indexed = _rules(root)
    for rid, defs in rules.items():
        if rid not in corpus.rules:
            for rule in defs:
                rule.inherited = True
            corpus.rules[rid] = defs
            corpus.indexed_rules.add(rid)
    corpus.domains |= _domains(root)
    known = {str(u.get(k, "")).lower() for u in corpus.users for k in ("name", "git_username", "userid")}
    corpus.users += [
        u for u in _users(root) if not {str(u.get(k, "")).lower() for k in ("name", "git_username", "userid")} & known
    ]


def load_corpus(dep: Deployment) -> Corpus:
    corpus = Corpus()
    corpus.rules, corpus.indexed_rules = _rules(dep.root)
    corpus.domains = _domains(dep.root)
    corpus.users = _users(dep.root)
    for module in dep.installed():
        for old, new in module.aliases.items():
            ko, kn = meta_key(old), meta_key(new)
            if ko and kn:
                corpus.aliases[ko] = kn
    _inherit_workspace(dep, corpus)
    file_re_cache: dict[str, re.Pattern] = {}
    for prefix, etd in dep.etds.items():
        folder = dep.folder(etd)
        if folder is None:
            continue
        if etd.naming == "free-form":
            corpus.row_items[prefix] = _row_items(folder, prefix)
            continue
        pattern = file_re_cache.setdefault(prefix, re.compile(rf"^{re.escape(prefix)}-\d{{6}}-.+\.md$"))
        arts = []
        for f in sorted(folder.glob("*.md")):
            if not pattern.match(f.name):
                continue
            art = parse_artifact(f, prefix)
            if art is not None:
                arts.append(art)
                corpus.artifacts.setdefault(art.id, []).append(art)
        corpus.by_prefix[prefix] = arts
        corpus.index_rows[prefix] = _index_rows(folder / f"{folder.name}.md")
    return corpus


def etd_for(dep: Deployment, prefix: str) -> ETD | None:
    return dep.etds.get(prefix)
