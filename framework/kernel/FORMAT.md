# The catalyst on-disk format

**Format version: `1.0-rc`.**

This document specifies the files a catalyst deployment consists of, as
the tools read and write them: the project file the product repository tracks,
the working copy it points to, and every file in it that carries meaning.
It is agent-agnostic and module-agnostic. Examples use the fictional
module entity type `ITEM` (folder `items`, `MODULE-SPECIFICATION.md` §4.4),
a rule document with the prefix `br`, and the userid `Ab3xR9pQ`.

The procedures that *produce* these files are specified elsewhere
(`CLI.md`, `CODE-OF-CONDUCT.md`, `Rules-of-Rules.md`); this document says
only what a conforming file looks like, and what `catalyst check` and
`catalyst validate` enforce about it. "Structure" below means the
structural checks `catalyst check` runs; "validate" means the chain
checks `catalyst validate` runs (and `catalyst check` repeats). Their
codes are listed in `CLI.md`.

## Format versions

- **`1.0-rc`** is the release candidate. It is declared **`1.0`** only
  after the multi-user trial finds no format change is needed. Until
  then a format change is still possible, and ships with a migration
  like any other.
- **From `1.0` on**, a breaking change to anything specified here is a
  new major format version (`2.0`), always with a migration
  (`migrations/`). A change that existing readers ignore safely (a new
  optional field, a new optional file) is a minor version (`1.1`).
- A deployment declares its format in `catalyst.toml`'s `format` field. The
  CLI knows which formats it reads (`SUPPORTED_FORMATS`): `catalyst check`
  **warns** when the project file declares none (a deployment from before
  `1.0-rc`; migration `0.41.0` adds it) and **fails** when it declares one
  the CLI does not read — update the vendored CLI, or migrate the
  deployment. A bare working copy (`--working-copy`) has no project file and is
  not format-checked.
- **The declared format sets how strict the history checks are.** While
  it is a release candidate, [unrecorded changes](#7-the-journal) are
  warnings; from `1.0` they are errors, as are commits without a trace in
  the hook and `trace` — the same rollout. A project file may opt in earlier
  with `"strict_journal": true`.

## General conventions

- Text files are UTF-8. Markdown tables are GitHub-flavoured pipe
  tables; a literal `|` inside a cell is written `\|`.
- Every recorded path is relative — to the project root or to the working
  copy, as each section says. No tracked file holds an absolute or
  machine-specific path (INV-1, INV-6).
- Dates are `YYYY-MM-DD`; timestamps are ISO 8601 in UTC,
  `YYYY-MM-DDTHH:MM:SSZ`.
- A **userid** is 8 characters from `[A-Za-z0-9]` with at least one
  uppercase letter, unique in the signers ledger (§6, INV-26).
- Readers ignore JSON fields they do not know; writers that rewrite a
  JSON file keep the fields they do not know.

## 1. The project file: `catalyst.toml`

`catalyst.toml` at the product repository's root, committed: the only
catalyst file a project holds (INV-6, law L5). The directory holding it is
the **project root**. It never holds a path. It has one section per
subject (fw-STRUCTURE-000042):

```toml
format = "1.0-rc"

[project]
name = "shop"
created = "2026-09-28"
created_by = "Ada Lovelace"
updated = "2026-09-28"

[catalyst]
kernel = "0.140.0"
module = "example-process"
agent = "claude-code"

[criterion]
url = "git@example.com:shop/shop-criterion.git"
branch = "criterion"

[journal]
since = "4f1c2a9e0b7d3c5e8a6f9b2d1c0e7a3b5d8f6c4e"
```

Every key has its section; the documents name one by its field in the table
below, such as `kernel_version` for `kernel` of `[catalyst]`. A command that
changes the file keeps every key and table it does not know; comments are not
kept.

**The flat layout, no longer read.** Before kernel 0.140 the file held those
fields as `key = value` lines, with no section, and one left with such a line
at its top is in that layout still. Every command refuses it, except
`catalyst migrate --apply` and `catalyst sync apply`, which write it in
sections.

**Legacy.** A deployment made before kernel 0.48 has `<app-name>.catalyst`
instead — one JSON object with the same keys — read for one minor and
moved with `catalyst move --to-home`. If several `*.catalyst` files exist,
the first, in name order, that parses as a JSON object is read.

<!-- generated: project-keys (scripts/gen_docs.py; do not edit by hand) -->

| Field | Place | Type | Meaning | Checked |
|---|---|---|---|---|
| `project_name` | `[project]` `name` | string | The project's name: its criterion is `$CATALYST_HOME/projects/<project_name>/criterion`. | — |
| `format` | `format`, at the top level | string | The format version this deployment is written in: `1.0-rc` today, `1.0` read ahead of the release. | `check`: warning if absent, error if not supported. |
| `kernel_version` | `[catalyst]` `kernel` | string | The kernel version the deployment is at. | Structure: must equal the criterion's `version.txt` (`version drift`). |
| `module` | `[catalyst]` `module` | string | The first installed module's id; `modules/modules.json` records every one. | A module that cannot be found leaves the checks kernel-only (the check's scope line says so). |
| `agent` | `[catalyst]` `agent` | string | The project's default agent, e.g. `claude-code` (`unknown` if none was given). Each user's own choice wins: `catalyst open --agent <id>` records it in `$CATALYST_HOME/projects/<name>/agent`, never here. | — |
| `workspace` | `[project]` `workspace` | string | Optional: the VS Code workspace this project is a member of; it inherits that workspace criterion's rules, domains, roles template and, when it has none, its pointer to catalyst-users (R3.1b, design 29). | — |
| `role_check` | `[policy]` `role_check` | string | Optional: `enforce` (the default) or `warn`. A writing verb refuses a signer whose grants from catalyst-users do not allow its command, or warns with `warn` (decision D5, design 29). | — |
| `embed_origins` | `[serve]` `embed_origins` | string | Optional: the origins, comma-separated (`https://wiki.example.com, http://localhost:3000`), whose pages may read this criterion through `catalyst serve --local` (decision B8): their reads get CORS headers, each with its reader's token; nothing is written. Absent: no other origin. | `serve` refuses an origin that is not `scheme://host[:port]`. |
| `analysis_passes` | `[policy]` `analysis_passes` | integer | Optional: the default number of independent passes of an analysis, `2` (four-eyes, the default) or `1`; `catalyst analysis start --passes` overrides it for one analysis. | `catalyst analysis start` refuses another value. |
| `governance` | `[policy]` `enforcement` | string | Optional. `suspended`: the owner suspended enforcement — `catalyst hook stop` reports it and never blocks; `catalyst check` still reports everything. | — |
| `share` | `[criterion]` `share` | string | Optional: the criterion's sharing driver, `git`, `serve` or `local` (`catalyst share`). Absent: `git` when the criterion has a remote or `catalyst_repo_url` is set, else `local`. | An unknown driver is refused by `catalyst share`. |
| `share_url` | `[criterion]` `server` | string | With `share = "serve"`: the server's URL (`catalyst serve`). Each user's token for it is in `$CATALYST_HOME/credentials` (`catalyst share login`), never here. | `catalyst share` refuses `serve` without it. |
| `product_provider` | `[product]` `provider` | string | Optional: the product repository's provider, `github`, `gitlab`, `forgejo` or `git` (design 35 §3, fw-STRUCTURE-000030), chosen at `catalyst init`. Absent: read from `origin`'s URL (a public host), else plain git. A self-hosted server is never guessed from its URL: it is named here. | An unknown provider is refused where catalyst reaches the provider. |
| `product_provider_api` | `[product]` `provider_api` | string | Optional: a self-hosted product provider's REST root, e.g. `http://localhost:3000/api/v1` for the local Forgejo `catalyst setup` starts. Absent: the public host's. | — |
| `criterion_provider` | `[criterion]` `provider` | string | Optional: the criterion repository's provider, as `product_provider`; the two may differ. Absent: read from `catalyst_repo_url`. | An unknown provider is refused where catalyst reaches the provider. |
| `criterion_provider_api` | `[criterion]` `provider_api` | string | Optional: a self-hosted criterion provider's REST root, as `product_provider_api`. | — |
| `catalyst_repo_url` | `[criterion]` `url` | string or null | The criterion repository's URL, when shared through git (INV-18). | — |
| `criterion_branch` | `[criterion]` `branch` | string or null | The shared branch; `null` means `criterion`. | — |
| `created_by` | `[project]` `created_by` | string or null | The installing user's name (`ACCESS-CONTROL.md`). Informational. | — |
| `created` | `[project]` `created` | date | When the project file was written. | — |
| `updated` | `[project]` `updated` | date | When it last changed. | — |
| `journal_since` | `[journal]` `since` | string | The baseline for changes made outside catalyst: the product commit after which every commit's changes must be in the journal (`catalyst init` writes `HEAD`); `""` checks the whole history. | `check`: warning if absent (history not checked); unrecorded changes after it reported (§7). |
| `strict_journal` | `[journal]` `strict` | boolean | Optional, default `false`: `true` makes unrecorded changes errors before format `1.0`. | — |

Read only from an older project file, never written:

- `repoed`: Whether the deployment is shared, before `share`, `catalyst_repo_url` and the criterion's git remote alone told it; ignored, and dropped when the file is next written.
- `catalyst_repo`: The criterion repository's name, which its URL holds; ignored, and dropped when the file is next written.
- `name`: `project_name` before it had that name.
- `framework_version`: `kernel_version` before 0.35.0.
- `agent-source`: A path to the criterion, written by kernels before 0.37.0; honoured when present.
- `identity`: `local` or `oidc` (0.105.x, design 28); migration 0.106.0 moves the pointer into `IAM/identity.json`.
- `identity_issuer`: The provider's issuer (0.105.x); migration 0.106.0 moves it into `IAM/identity.json`.
- `identity_client`: The provider's login client (0.105.x); migration 0.106.0 moves it into `IAM/identity.json`.

<!-- end generated: project-keys -->

The project file holds no path.

## 2. The working copy

The project's criterion: `$CATALYST_HOME/projects/<name>/criterion`
(`$HOME/.catalyst` by default), named by `catalyst.toml`'s `project_name`
and found with `catalyst where` — never inside the project (INV-6, law L5).
It is its own git repository; shared, it has a remote (`catalyst share`),
or, through a server (`share = "serve"`), a record of the server's state it
last saw (`serve.json` in its git directory).
Its `.venv` holds its runtime and is git-ignored. Paths in this section are
relative to it. In the journal and the CLI's output, `.criterion/<path>` names
a file of the criterion — a namespace, not a directory in the project; a
document names it by its place,
`$HOME/.catalyst/projects/<name>/criterion/<path>` (`catalyst migrate` rewrites
the old notation in the criterion's living documents,
fw-STRUCTURE-000037-yCNjAMXO). A legacy deployment reaches it as
`<project root>/.criterion` (a symlink, a submodule or a directory), read for
one minor.

### 2.1 Root files

| Path | Content | Checked |
|---|---|---|
| `version.txt` | The kernel version, one line. | Structure: must exist and equal `catalyst.toml`'s `kernel_version`. |
| `CODE-OF-CONDUCT.md` | The composed rules of development (`MODULE-SPECIFICATION.md` §6). | — (its §4 is what `catalyst spec` reads) |
| `ACCESS-CONTROL.md` | Who may write what, and the default roles' grants, verbatim from the kernel. | — |
| `DEPLOYMENT.md` | Project, kernel, module and version, installer, sharing — a Markdown bullet list, informational. | — |
| `README.md` | The deployment's landing page. | — |
| `Taskfile.common.yml` | The composed common tasks. | — |
| `composition.json` | The parameters the governing documents were composed with (§2.3). | — |
| `bin/catalyst.pyz` | The vendored CLI. | — |
| `ANALYSIS-PLAYBOOK.md` | The analysis process's phases, prompts and findings format, verbatim from the kernel (`/run-analysis`). | — |
| `definitions/<type>.md` | One frozen definition per kernel and module entity type, plus `definitions/README.md` (INV-23). | Structure: one per type. |
| `guides/<name>.md` | One module guide, rendered once from its versioned template and frozen; `catalyst guide migrate` moves it (fw-STRUCTURE-000039). | Structure: its first line names the guide, version and module. |
| `modules/<module-id>/` | The whole active module tree, as released. | — |
| `modules/modules.json` | The record of each installed module: id, version, source, commit, sha256 of its tree, date, and (catalyst >= 0.117.3) its `history`: each version move `{from, to, date, kernel}`, appended, never rewritten. Written by `init` and `sync apply`; read by `catalyst module list\|verify`, `check` and `migrate --since`. | — |
| `modules/declined.json` | (catalyst >= 0.118.0) The optional module templates a person declined: each `{template, type, file, source, sha256, date, by}`, `sha256` of the seeded text. Written by `catalyst migrate --decline` (and cleared by naming the template in `migrate --apply --template`); read by `migrate`, which stops offering that exact template. | — |
| `.gitattributes` | Shared deployments: the union-merge block (§8). | — |
| `.github/workflows/catalyst.yml` | Shared deployments: the criterion repository's CI (`CLI.md`). | — |
| `.frozen` | Optional: items `/sync-framework` leaves alone (§9). | — |
| `.ledger/` | The agent's task ledgers; not part of the format. | — |

### 2.2 Entity folders

Every entity type — the kernel's (`rules/`, `rules/domains/`,
`reconciliations/`, `workflows/`, `analyses/`,
`IAM/users/`, `IAM/roles/`, `IAM/groups/`) and each of the active
module's — has one folder of this shape (INV-20); the `IAM/` folders hold
only their `README.md` and display `templates/` (`.json`, §6):

```
<folder>/
  README.md                    what the folder holds
  <folder>.md                  the index (§4); rules/ has rules.md, domains/ has domains.md
  templates/
    README.md
    templates-<type>.md        catalog: | Version | File | Timestamp | Notes |
    TEMPLATE-<TYPE>-v1.md      one file per version, never edited once a newer one exists
  <instances>
```

A module type's folder sits at `<location>/<folder>/` when its ETD
declares `location`, else at the working-copy root. The CLI looks there
first, then at the root, then one level down in any non-hidden
directory.

Structure checks: every module folder present has its `<folder>.md`;
`workflows/workflows.md` exists; every path the module's manifest lists
under `required_paths` exists; every `.md` file in an entity folder,
other than a fixed name (an index, `README.md`, an all-uppercase name, a
template or a templates catalog), is named `<id>-<short-summary>.md` and
not a bare ID (INV-7) — except in folders of `naming: free-form` types.

### 2.3 `composition.json`

Written by `catalyst init`, its `kernel` kept current by `catalyst sync`; read
by both and by `catalyst recompose`, so the documents are composed with the
same parameters.

| Field | Type | Meaning |
|---|---|---|
| `module` | string | The module the documents were composed with. |
| `userid` | string | The userid the `rr-META-` meta-rule IDs are signed with. |
| `rule_docs` | list of strings | The rule documents, e.g. `["business-rules.md"]`. |
| `test_locations` | string | What fills `{{TEST_LOCATIONS}}` in `Rules-of-Rules.md` §2. |
| `rules_dir` | string | The rules directory, `rules`. |
| `kernel` | string | The kernel version the documents were last composed from; a sync merges from it. Absent on one written before it was recorded (catalyst 0.143.0 and older). |

Absent (deployments installed before `catalyst init`), `recompose` reads
the parameters back from `rules/Rules-of-Rules.md`.

## 3. Entity files

A per-file entity type (ETD `naming: id-summary`, the default) stores one
Markdown file per instance, **directly in its folder** (the 1.0-rc CLI
does not read instance files in subfolders), named:

```
<PREFIX>-<NNNNNN>-<short-summary>.md        ITEM-000012-login-form-validation.md
```

The name may also carry the userid after the number
(`ITEM-000012-Ab3xR9pQ-login-form-validation.md`). Only files matching
`<PREFIX>-` + six digits + `-` + anything + `.md` are read as instances.

```markdown
# `ITEM-000012-Ab3xR9pQ` — Login form validation

| Field | Value |
|---|---|
| **ID** | `ITEM-000012-Ab3xR9pQ` |
| **Name** | `login-form-validation` |
| **Status** | Open |
| **Targets** | `br-AUTH-000003-Ab3xR9pQ`, `br-AUTH-000004-Ab3xR9pQ` |
| **Domain** | `AUTH` |
| **Signed-off-by** | Ada Lovelace |

## Description
...
```

- **Title.** The first H1; its title is the text after the first `—`,
  or the whole heading if it has none.
- **Fields.** Every table row whose first cell is bold, `| **Field** |
  value |`, is a field; its value is the second cell (a third cell is a
  note, not part of the value). The first row for a name wins. Field
  names match an ETD field loosely: case, punctuation and a trailing
  plural `s` or `(s)` are ignored (`Target(s)` = `Targets`).
- **The ID.** The `ID` field's first cited value (below); if there is no
  `ID` field, the `<PREFIX>-NNNNNN` the file name starts with. Validate:
  the ID must be `<PREFIX>-NNNNNN-<a signer's userid>` and the file name
  must start with `<PREFIX>-NNNNNN-` (`id-shape`); an ID defined in two
  files is `duplicate-id`.
- **References.** A reference field cites IDs as backticked tokens
  (`` `br-AUTH-000003-Ab3xR9pQ` ``, several separated by commas); a value
  with no backticks is read as comma-separated bare tokens. Each cited
  value must resolve to a rule, a domain code, an artifact or a row item
  (`dangling-ref`, an error); a value of the wrong type for the ETD's
  `target_type` is `ref-type`, several values in a single `ref` field are
  `cardinality`, a retired rule is `retired-target`, and a missing
  declared back-reference is `backref` (warnings).
- **Empty values.** A value is empty when it is blank, `-`, `—`, `n/a`
  or `none` (any case), or starts with `*(none` (e.g. `*(none yet)*`). An
  empty required field is `required-field`; an empty
  `required_when_closed` field on a closed artifact is
  `closed-incomplete` (errors).
- **Status.** Read from the first run of letters, ignoring `*`, `` ` ``
  and `_`, so `**Closed**`, `` `Closed` `` and `Closed ✅` are all
  `Closed`; compared without regard to case against the ETD's
  `closed_states`. An `enum` value outside `allowed_values` is
  `enum-value` (a warning).
- **Grounding.** A type whose ETD grounding is `required` or `inherited`
  must have at least one resolvable value in its `grounding_field`
  (`ungrounded`, an error — INV-5).
- **Signer.** `Signed-off-by` names a signer of the ledger (§6) by
  `name`, `username` or `userid` (any case, backticks ignored), or a person
  of a retired users registry; missing or unknown is `signer` (an error —
  INV-16).

**Free-form types** (ETD `naming: free-form`, e.g. items kept as rows of a
hand-edited table) store no file per instance: an item is a table row in
any `.md` file of the folder whose first cell is its ID,
`| ITEM-000012-Ab3xR9pQ | ... |` (backticks optional). Such items resolve
as references; they have no generated index and are exempt from INV-7.

## 4. Index files

A per-file type's index is `<folder>/<folder>.md`, generated by
`catalyst index regen` and never edited by hand or merged.

```markdown
# Items index

| ID | Title | Status |
|---|---|---|
| [ITEM-000012-Ab3xR9pQ](ITEM-000012-login-form-validation.md) | Login form validation | Open |
```

- The **ID table** is the first table whose header has an `ID` column.
  Everything else in the file — prose, other tables, the header's
  columns — is kept as written. A new index gets `| ID | Title | Status |`.
- One row per instance, in ID-number order. `ID` is
  `[<ID>](<file name>)`; `Title` is the instance's title; any other column
  is the instance field of the same (loosely matched) name, references
  rendered bare and joined with `, `. A column with no matching field
  keeps the old row's cell.
- A row whose file is gone is kept, so its number is never reused.
- A `*(none yet)*` placeholder line after the table is removed once the
  table has rows.

A row is read as a registration when its first cell is
`` [<ID>](<file>) `` (the ID optionally backticked). Validate: a
registered ID with no file is `index-orphan` (an error); an instance with
no row, or a row linking another file name, is `index-drift` (a warning,
repaired by `index regen`). `catalyst check` also warns when any index
differs from what `index regen` would write.

## 5. Rules

### 5.1 Rule documents

Every `.md` file under `rules/`, at any depth, is read for rule headings,
except `rules.md`, templates, templates catalogs, and anything under
`rules/domains/` or a `templates/` folder. `Rules-of-Rules.md` is read for
its `rr-META-` rules, and a rule in its own file (§5.2) is that rule; every
other such file is a **rule document**: it
must contain a `## Contents` heading and a
`## Linked Artifacts — Quick Index` heading, and its file name (or stem)
must appear in `rules/rules.md` (structure, INV-8).

### 5.2 Rule headings and IDs

A rule is defined in one of two shapes, mixed freely in a deployment:

- **A heading** in a rule document, whose first element is its backticked
  ID, optionally after a section number (below);
- **its own file**, named `<ID>-<slug>.md` under `rules/` (outside
  `domains/` and `templates/`) and containing no rule heading: the file
  name gives the ID, the file is the rule, and a rule document lists it in
  a table. A citation of `<ID>-<slug>` resolves to the rule.

A heading-defined rule:

```markdown
### `br-AUTH-000003-Ab3xR9pQ` Session expires after 30 minutes idle
## 12. `rr-META-000012-Ab3xR9pQ` The journal is transaction-log-grade
```

- **ID grammar:** `<doc-prefix>-<DOMAIN>-<NNNNNN>[-<parent>]-<userid>` —
  a lowercase document prefix, an uppercase domain code
  (`[A-Z][A-Z0-9]*`, or one sub-domain level, `PARENT.SUB`), a six-digit
  number, an optional parent segment (`Rules-of-Rules.md` §3), and the
  signer's userid last (8 characters with at least one uppercase letter,
  which is how `<ID>-<slug>` splits). Structure: the number must have six
  digits and the last segment must be a signer's userid (INV-26).
- A rule's body runs to the next heading. It is **retired** when its
  heading contains `🗑`, or a line of its body contains both `🗑` and the
  word "status" (`Rules-of-Rules.md` §4).
- A rule's **strength** is the value of the first line of its body that
  reads `**Strength**` (a list item or not, the colon inside or after the
  bold, the value plain or backticked): `must`, `should` or `may`, in any
  case. A rule that states none is `must`. A breach of a `must` rule is a
  violation, of a `should` rule a warning, of a `may` rule a note
  (`Rules-of-Rules.md` §5).
- A heading containing "owned by the active module" is the kernel's
  placeholder for a module-owned meta-rule, not a definition.
- Validate: a rule ID defined twice is `duplicate-id`; a rule not listed
  in `rules/rules.md` is `rule-unindexed`; a strength other than the three
  is `rule-strength`; a file named as a rule that also holds a rule heading
  is `rule-file-heading`, since it would be read as a rule document and its
  own rule lost (errors). `rr-META-` rules in
  `Rules-of-Rules.md` govern themselves and are never listed there.

### 5.3 `rules/rules.md`

Hand-maintained (never generated, never union-merged): a `## Documents`
table (`| Prefix | Document | Domains |`) and a `## Rule IDs` list. A rule
counts as listed when its full ID appears backticked anywhere in the
file: ``- `br-AUTH-000003-Ab3xR9pQ` — Session expires after 30 minutes idle``.
At least one `TEMPLATE-RULE-vN.md` exists, and only in `rules/templates/`
(structure, INV-8).

### 5.4 Domains

- **Domain files:** `rules/domains/<doc-prefix>-<CODE>-<short-summary>.md`
  (sub-domain: `<doc-prefix>-<PARENT>.<SUB>-<short-summary>.md`), shaped by
  `templates/domain.template.md` (`Rules-of-Rules.md` §7). Structure:
  INV-7 naming.
- **Domains index:** `rules/domains/domains.md`, a hand-maintained table
  (`| Code | Document | Defined |`). A row registers a domain when its
  first cell starts with the backticked code, optionally linked:
  ``| [`AUTH`](br-AUTH-authentication.md) | rules/business-rules.md | 2026-09-28 |``.
  Codes are `[A-Z][A-Z0-9_.]*`. A `Domain` reference resolves only to a
  registered code. `catalyst id next-rule` refuses a domain not
  registered here (`META` is always accepted).

## 6. People: the pointer, the signers ledger, the display templates

A criterion holds no user or role registry: people, roles, groups and what
each may do are catalyst-users' (design 29, INV-16).

`IAM/identity.json`: the pointer to the deployment's catalyst-users
configuration, written by `catalyst identity configure` (or `catalyst
init`):

```json
{"provider": "keycloak", "issuer": "https://id.example.com/realms/catalyst", "client": "catalyst-cli", "catalyst_client": "catalyst"}
```

`provider` names the catalyst-users backend (`keycloak`); a `keycloak`
pointer gives its `issuer`, or its `url` and `realm`. `client` (the public
client with the device grant, default `catalyst-cli`) and `catalyst_client`
(the client whose roles are the grants, default `catalyst`) are optional.
Structure: the file exists, or the workspace's does for a member, and is a
pointer its backend accepts; a `static` pointer (catalyst's tests only)
is a warning.

A **single-user** criterion (`fw-IDENTITY-000016`) has no catalyst-users:
its pointer names the provider `jōshi` and its one person, written by
`catalyst init --mode` or `catalyst identity single`:

```json
{"provider": "jōshi", "mode": "duke", "signer": {"iss": "urn:catalyst:jōshi", "sub": "…", "userid": "Ab3xR9pQ", "username": "ada", "name": "Ada Lovelace"}, "binding": {"os_user": "ada", "os_uid": 501, "machine": "<sha256 of the machine id, 32 hex>"}, "since": "2026-11-28T12:00:00Z", "previous": {"provider": "keycloak", "issuer": "…"}}
```

`mode` is `duke`, `duchess` or `jōshi`: one role, `jōshi`, with every
grant. `signer` is the jōshi's ledger identity; `binding` the OS account
(its uid where the system has one) and a hash of the machine's id, never
the id; `since` when it became single-user; `previous` the multi-user
pointer it replaced, which `catalyst identity multi` restores. Structure:
those keys present, the mode known, the jōshi's userid in the ledger, and
no journal entry or ledger line by anyone else after `since`. A ledger
line may carry `succeeds` (`{"iss", "sub"}`): that identity continues the
userid of the line it names, as when a jōshi moves to catalyst-users.

**Commit signals** (fw-STRUCTURE-000036): a source commit's message may carry `Catalyst-Note: -1 …`,
`Catalyst-Warning: 0 [<subject>] …` and `Catalyst-Break: 1 [<subject>] …` trailers, and a person's `Catalyst-Ack: …`.
The journal records them in `signal` entries (`commit`, `signals`: each `kind`, `level`, `subject`, `text`) and their
settlement in `settle` entries (`settles`: each `commit`, `index`, `how`, `by`). A signal's index is its place in its
entry, from 0; in a later entry for the same commit each signal carries its own `index`, which follows the earlier ones.

Grants come from the provider's token, never from the criterion:
`cmd:<command>` allows that command, `cmd:*` every one, and
`reconcile:<level>` sets the reconciliation level (`full`, `propose`;
none: `none`, INV-21). A writing verb refuses a signer whose grants allow
none for its change (`Rules-of-Rules.md` §11), unless `catalyst.toml` sets
`role_check = "warn"`.

`IAM/users/templates/`, `IAM/roles/templates/` and `IAM/groups/templates/`
(`TEMPLATE-USERS-vN.json`, `TEMPLATE-ROLES-vN.json`,
`TEMPLATE-GROUPS-vN.json`, INV-20) shape how users, roles and groups are
shown: their fields, labels and order, and the roles' names. They hold no
person and grant nothing. A gate's or a workflow's role names a role of the
latest roles template, held as the provider's role of that name.

A deployment migrated from kernel 0.105 keeps `IAM/users/users.retired.json`
and `IAM/roles/roles.retired.json`: history only, read to resolve who signed
before; nothing writes them.

`IAM/signers.jsonl`: the signers ledger, one JSON object per line, appended
by catalyst at an identity's first signature (journaled), never edited or
removed, merged by union in a shared criterion:

```json
{"userid": "Xk3pQ9aB", "iss": "https://id.example.com/realms/catalyst", "sub": "3c154a14-…", "username": "alice", "name": "Alice Example", "first_signed": "2026-10-23"}
```

The person is `iss` + `sub`; `username` (the journal's `actor` for their
entries) and `name` are a snapshot. Structure: every line is JSON with
`userid`, `iss`, `sub` and `username`; a userid names one identity; no line
the journal recorded is changed or removed. Its userids are registered for
INV-26.

## 7. The journal

One JSON object per line, append-only, never edited, deleted or
reordered (INV-17), sharded since kernel 0.50:

```
development/journal/<actor>@<machine>/<YYYY-MM>.jsonl
development/journal.jsonl            # before 0.50 only: read, never written
```

- **Shards.** Each entry goes to its actor's shard for this machine and
  the entry's month: `<actor>` is the actor lowercased, every run of
  characters outside `[a-z0-9._-]` replaced by `-`; `<machine>` is a random
  id created once in `$CATALYST_HOME/machine` (never the host name). Two
  people, or one person on two machines, never write the same file, so a
  shared criterion merges without conflicts.
- **Lock.** `journal append` and `journal adopt` hold the criterion's
  journal lock (a file in the working copy's git directory) from reading
  the last states to writing the entry: concurrent sessions never compute
  a `before` from a stale state.
- **Order.** The journal reads as every source merged in causal order:
  each source keeps its own order, and the next entry is the earliest one
  whose files all start from their state so far (or, for a file not seen
  yet, from a state no pending entry produces); timestamps only break ties,
  so a machine with a skewed clock cannot reorder a chain. Tools refer to an
  entry as `<source>:<line>` (`journal/ada@k3j9q2/2026-10.jsonl:3`,
  `journal.jsonl:12`).

```json
{"timestamp": "2026-09-28T10:00:00Z", "actor": "ada", "command": "/create-item", "action": "create", "artifact": "ITEM-000012-Ab3xR9pQ", "targets": ["br-AUTH-000003-Ab3xR9pQ"], "intent": ["Validate the login form as br-AUTH-000003 requires."], "files": [{"path": ".criterion/items/ITEM-000012-login-form-validation.md", "before": null, "after": "3b18e512dba79e4c8300dd08aeb37f8e728b8dad"}, {"path": "src/login.py", "before": "9f87015fb23e4f7322f05d868f516b97b75ba037", "after": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"}], "writer": "catalyst/0.41.0", "tier": "feature"}
```

| Field | Type | Meaning |
|---|---|---|
| `timestamp` | string | UTC, `YYYY-MM-DDTHH:MM:SSZ`; non-decreasing down a shard. |
| `actor` | string | The signer: its `username` in the signers ledger (§6); before kernel 0.106, a registered user's `git_username`, else `name`. |
| `command` | string | The command, e.g. `/create-item`; for a tiered change outside any command, the tier (`chore`). |
| `action` | string | `create`, `update`, `close`, `retire`, `status-change` or `sync`; `conflict` on the entry of a merge that stopped. |
| `artifact` | string | The artifact or rule ID, or a short description when there is none. |
| `targets` | list of strings | Rule or artifact IDs the change serves; `[]` states that it serves none. |
| `intent` | list of strings | One or more statements of the goal (at least one, non-empty). |
| `files` | list of objects | Per touched file: `path`, `before`, `after`. |
| `files[].path` | string | Relative to the **project root**: a working-copy file is `.criterion/<path>` and hashed into the working copy's repository; any other path into the project's. |
| `files[].before`, `files[].after` | string or null | The file's git blob SHA-1 (40 lowercase hex) before and after; `null` when it did not exist (create) or no longer exists (delete). |
| `writer` | string | `catalyst/<version>` on every CLI-written entry. |
| `tier` | string | Optional: one of the active module's tiers (`module.yaml` `tiers:`; by default `chore`, `fix` or `feature`). |
| `via` | string | Optional (from kernel 0.116.0, on every entry): how the change was made: `agent` (in an agent's session), `person`, or `server` (a server's own entry); fw-STRUCTURE-000022. An earlier entry has none. |
| `authors` | object | Optional, on the entry of a merge catalyst made: for each path whose merged versions had several authors, their names. None of them approves that version (REQ-000144). |
| `role_ids` | list of strings | Optional (REQ-000145): the ids of the installed roles the signer held when signing, as the identity provider said; `criterion-admin` only for who administers this criterion. `[]`: verified, none held. Absent: nobody verified, a server's own entry, or an earlier entry. A `catalyst serve` server refuses a push that records a role its signer does not hold; without one it is only the signer's claim. An approval also has `roles`, the display names a gate counts. |
| `versions` | object | Optional, on the entry of a merge, made or stopped (REQ-000145): for each criterion file both sides changed, the blobs `base` (what both started from), `shared` (the shared copy's) and `incoming` (not shared yet), `null` where the file was absent. Pinned and shared like the blobs of `files`. |
| `stopped` | list of strings | Optional, on the entry of a push, pull or landing that stopped on a conflict (REQ-000145): the files a person settles. `files` is empty and `action` is `conflict`, except on the entry of the `RECON-` case a landing opened. Written once per set of `versions`. |
| `origin` | string | Optional: `manual` on an entry `catalyst journal adopt` wrote for a commit made outside catalyst. |
| `commit` | string | With `origin`: the adopted product commit's full sha. |
| `files[].superseded` | bool | Optional, on an adopted entry: the file was journaled again after the commit, so this records history only — excluded from the hash chain, the file's last state and restore. |

- **Pinning.** Every blob an entry references is kept reachable under the
  ref **`refs/catalyst/journal`** of the repository it was hashed into: a
  commit chain whose trees hold each blob under its own hash.
- **Legacy entries** (no `writer`: bare working-copy-relative paths,
  `<repo>:path` prefixes, absolute paths) are normalised on read and never
  rewritten.
- Structure: the journal exists (a shard or the legacy file); every line is a JSON object with the eight
  required fields; every `files[]` entry has a `path` and 40-hex-or-null
  hashes (on CLI-written entries: a pre-CLI entry is immutable, and its gaps
  are `journal verify` warnings). `catalyst journal verify` (part of `check`) adds: timestamps in
  order, each file's `before` equal to its previous `after`, every blob
  present, every CLI-written blob pinned, and no journaled file changed
  since its last entry — errors on CLI-written entries, warnings on legacy
  ones. `catalyst check` also warns about a product file git shows as
  changed that the journal has never recorded.
- **Unrecorded changes.** A non-merge product commit after `catalyst.toml`'s
  `journal_since` that changes a file to a blob its journal chain does not
  reach after the commit's parent blob (a blob never journaled, or a hand
  revert to an older state), and was not adopted for that commit, is an
  unrecorded change. Content decides, never clocks: committing before
  journaling, rebases and skewed machines do not matter. An unrecorded change (`catalyst unrecorded`; `check`,
  `trace` and the commit-msg hook report it): a warning while the format
  is a release candidate, an error from `1.0` or under `strict_journal`.
  `.criterion` is never a product file. `catalyst journal adopt` records
  it (`origin`, `commit`); rejecting it means reverting the commit.

## 8. `.gitattributes` (shared deployments)

`catalyst criterion create` and `push` keep one block in the working
copy's `.gitattributes`: the header line, then one union line per file
that is append-only or regenerated — the journal and every per-file
type's index:

```
# catalyst: append-only and regenerated files merge by union (catalyst criterion)
development/journal.jsonl merge=union
development/journal/**/*.jsonl merge=union
items/items.md merge=union
reconciliations/reconciliations.md merge=union
workflows/workflows.md merge=union
```

The block is rewritten whole; every other line is the team's and kept.
`rules/rules.md` and `domains.md` are hand-maintained and deliberately not
listed, so concurrent edits to them conflict. Not checked by `check`;
`criterion integrity` verifies after a merge that nothing recorded was
lost.

## 9. `.frozen`

An optional plain-text file in the working copy's root or the project
root: one path per line, working-copy-relative (a leading `.criterion/`
is accepted); blank lines and lines starting with `#` are ignored. A
listed item is skipped by `/sync-framework` and `catalyst recompose`
unless forced (`SYNCHRONIZE.md`, `/freeze`). Not checked.

## 10. Entity Type Definitions

<!-- generated: kernel-types (scripts/gen_docs.py; do not edit by hand) -->

The kernel's own entity types, from `framework/kernel/entities/`; a module adds its own.

| Prefix | Type | Folder | States | Closed |
|---|---|---|---|---|
| `ANALYSIS` | Analysis | `analyses/` | Extracting, Reconciling, Deciding, Closed, Abandoned | Closed, Abandoned |
| `RECON` | Reconciliation | `reconciliations/` | Open, Under Review, Resolved-Accepted, Resolved-Accepted-with-Edits, Resolved-Rejected, Closed | Resolved-Accepted, Resolved-Accepted-with-Edits, Resolved-Rejected, Closed |
| `WORKFLOW` | Workflow | `workflows/` | Draft, Active, Deprecated | Deprecated |

<!-- end generated: kernel-types -->

An ETD is a YAML file in the module (`schemas/<entity>.yaml`, listed in
`module.yaml`) or the kernel (`entities/`). Its fields — `id_prefix`,
`name`, `plural_name`, `folder`, `location`, `naming`, `grounding`,
`grounding_field`, `parent_field`, `in_brief`, `brief_order`, `fields[]`
(`name`, `kind`, `required`, `allowed_values`, `target_type`, `backref`, `required_when_closed`) and
`workflow` (`initial`, `states`, `closed_states`, `transitions`) — are
specified in `MODULE-SPECIFICATION.md` §4, and machine-readably in
[`schemas/entity-type-definition.schema.json`](schemas/entity-type-definition.schema.json).
The ETDs are the format of each module entity file: §3 above is how the
CLI reads any type an ETD declares.

## 11. What the product repository carries

- `catalyst.toml` (§1) — and nothing else of catalyst: no criterion, no
  Taskfile, no agent files (law L5). `catalyst hook install` may add a
  commit-msg hook in `.git/hooks`, which git never tracks.
- Commit messages that trace: every product commit cites an artifact or
  rule ID that resolves in the deployment, or its subject starts with
  `chore:` or `chore(<scope>):` (INV-5; `catalyst hook commit-msg`,
  `catalyst trace`, `CLI.md`). A commit message is not a file of the
  format, but the trace convention is part of it.
- Commits whose product changes the journal records (§7), after
  `catalyst.toml`'s `journal_since`; a change made outside catalyst is
  adopted or reverted.
- Optionally, `.catalystignore` files, in any directory: what is not
  governed by catalyst. Empty (blank lines and `#` comments aside): that
  directory and everything below it. Otherwise one path per line,
  relative to the file's directory — a file, or a directory and
  everything below it; `/`-separated, no wildcards, a leading `/` or
  `./` ignored. A directory with its own `catalyst.toml` is a
  separate, nested deployment, outside its parent's scope (`CLI.md`,
  "What a deployment governs").

## Related docs

- [`CLI.md`](CLI.md) — the commands that read and write these files, and every check code.
- [`MODULE-SPECIFICATION.md`](MODULE-SPECIFICATION.md) — modules, manifests and ETDs.
- [`ARTIFACT-LAYOUT.md`](ARTIFACT-LAYOUT.md) — the working copy's tree at a glance.
- [`rules-of-rules.template.md`](rules-of-rules.template.md) §3, §7, §12, §13 — rule IDs, domains, the journal, shared deployments.
- [`migrations/0.41.0/traced-commits-and-format.md`](migrations/0.41.0/traced-commits-and-format.md) — adding `format` to an existing project file.
- [`migrations/0.42.0/changes-outside-catalyst.md`](migrations/0.42.0/changes-outside-catalyst.md) — adding `journal_since` to an existing project file.
