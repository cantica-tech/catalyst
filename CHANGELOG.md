# Changelog

catalyst is pre-1.0: minor versions may change the deployed layout. Every
such change ships a migration (`framework/kernel/migrations/migrations.md`)
that `/sync-framework` applies to an existing deployment. Versions before
0.37.0 are described by that migrations index and by the tagged commit
messages.

## 0.144.2 — unreleased

- Fixed: a Mistral Vibe session is told to fix the unjournaled files it wrote when another session is at work in the
  project too. Nothing recorded what Vibe wrote, so its files were reported as nobody's and its turn ended. `catalyst
  agent install vibe` now adds a third hook, `catalyst hook edit` after each tool that writes a file, and a sub-agent's
  files count as its parent session's. Run it again on a machine already wired, which `catalyst agent status`
  reports as incomplete until then (BUG-000120).
- Fixed: a session is no longer told to fix a file it already journaled when something else changes it later. The stop
  hook kept only the paths a session wrote, for as long as the session lasted, so the later change was charged to it,
  and the session that made the change through its shell could end its turn. Each write is now recorded with its time
  and the file's blob, and counts only until it is journaled. What a session wrote before the upgrade keeps counting
  until it writes the file again (BUG-000121).

## 0.144.1 — 2027-01-01

- Fixed: a session that stops in a project it did not start in is no longer told to fix files another session wrote
  there. The stop hook had no baseline for it in that project, so it charged it with every failure. Failures that are
  not about an unjournaled file still block it, older ones too. A file written from one governed project into another is
  now recorded in the project it belongs to (BUG-000118).
- Fixed: every command compiled all of catalyst again, because Python keeps nothing it compiles from a zip. A runtime
  built from now on holds the code of its `catalyst.pyz` unpacked and compiled once, beside the file itself. A command
  that only reads takes about a third of the processor time it did. The catalyst that runs an upgrade builds the
  runtime, so one from 0.144.0 or older still builds it the old way: run `python3 catalyst.pyz runtime install` with
  this version's file first, and the upgrades on that machine use its runtime (BUG-000119).
- Fixed: a write no longer looks up every blob the journal ever named, reads the pins once instead of three times, and
  asks for a commit only when it needs one: 7 git calls instead of 13 for an edit. With the above, the two writes of a
  finding's triage take well under half the time they did (BUG-000119).

## 0.144.0 — 2027-01-01

- Added: a type's guards gain `children_status: <field> / <status>[, <status>]`: every artifact the field cites has one
  of these statuses, where `children_closed` takes any closed one. `check` reports one that is malformed, or that names
  a field or a status that does not exist.
- Added: `catalyst identity start` opens Docker Desktop when Docker is not running, waits up to 90 seconds for it, then
  starts catalyst-users; so does the start button of the VS Code extension's Users panel, which runs it. When Docker
  cannot be opened or does not answer, it says "Docker isn't running" instead of Docker's own error (REQ-000154).
- Fixed: an upgrade run by an agent (`catalyst agent run sync-framework`) is judged by what it left, not by whether a
  tool was refused on the way: the version asked for, the sync's journal entry, and the four-eyes verification journaled
  as approved. One that worked was reported as failed over a single refused command; one that skipped the verification,
  or applied nothing, could be reported as done. Every other command still fails on a refused tool (BUG-000114).
- Changed: Copilot has no shell during an upgrade, nor have its sub-agents, even where the person's settings allow one.
  It was told not to use it, and did (BUG-000114).
- Changed: the four-eyes verification is waived for a sync that changes only the CLI and the version and has no
  migration. `sync plan` and `sync apply` say whether it is needed (`verification` with `--json`, and in the sync's
  journal entry), and `sync apply` prints the command that records the approval (BUG-000114).
- Fixed: a sync of a project with no module brings its governing documents up to the new kernel, as it does with one. It
  raised the version, left them as installed and said nothing. `composition.json` now records the kernel they were last
  composed from, and a sync merges from that one, so the next sync, even to the version already deployed, repairs a
  project left behind. `recompose` needs `--base-module` only when a module is installed (BUG-000117).
- Fixed: the stop hook no longer tells a session to fix files another one wrote through a shell. For Claude Code and
  Copilot, the files a session's shell commands name and change are now recorded as its own, and so are those Copilot's
  edit tools write. A file no session is recorded for blocks only a session that was alone; otherwise it is reported as
  nobody's. Run `catalyst agent install claude-code` or `copilot` again to get the new hooks (BUG-000116).

## 0.143.0 — 2026-12-31

- Added: a module can add a command group to `catalyst`. `module.yaml`'s `command_group` names it and the program behind
  it, one `.py` or `.pyz` file the module ships, and `catalyst <group> …` runs that program from the project's root and
  passes on its exit code. A machine runs it only once somebody there has trusted that exact file, with the new
  `catalyst module trust <id>`; a changed program is asked about again. A malformed or clashing group is refused at
  install and reported by `check` and `module audit` (REQ-000152, FR-000646, FR-000647, FR-000648, STEP-000250).
- Added: `catalyst gate --list` lists every gate of a deployment, each with where it comes from: the approval gates of
  `IAM/gates.json`, which no command listed, the pull-request rules and the landing policy. A malformed declaration is
  reported beside the kinds that can be read. `--json` is described by `spec/gate-list.schema.json` (REQ-000150,
  FR-000641, FR-000642, STEP-000248).
- Added: `catalyst query <source>` answers a question about a deployment: which artifacts of a type, rules or gates meet
  every `--where`, written as a gate's `when`, with a field of what an item cites one link away
  (`Targets.domain is STRUCTURE`). `--select`, `--count-by` and `--limit` choose what is printed. A misspelt field or
  value is refused, naming what is allowed. `--json` is described by `spec/query.schema.json` (REQ-000151, FR-000643 to
  FR-000645, STEP-000249).
- Fixed: `catalyst list --filter` answered `(none)` for a field that does not exist, and never matched an item kept as a
  table row, such as a roadmap item. A field that nothing listed has is now refused, naming those there are, and a table
  row is matched on its cells. What `list` prints for an item is unchanged (BUG-000113).

## 0.142.0 — 2026-12-29

- Added: `catalyst merge on` and `merge off`. The merge table decides nothing until an admin of the criterion agrees to
  it. What they agreed to is kept line by line, so a line that a module's new version changes waits for a new yes, and
  `check` says so. `merge table` says whether the table is on (`on`, `in_force` with `--json`) (REQ-000149, FR-000637,
  STEP-000242).
- Changed: where the merge table is on, `edit`, `link`, `unlink`, `rename` and `restore` ask it. A role that decides a
  part changes it, and one that writes it proposes, both without the `/create` grant and on that part only. Anyone
  else's change to it is a proposal on an entity of theirs, and refused on another's. The journal records the role used
  (`decided_as`). Where the table is off, nothing changes (REQ-000149, FR-000638,
  STEP-000243).
- Changed: where the merge table is on, a proposal is decided by whoever decides every part it changes, whatever their
  reconciliation level, or by an admin; a `full` level alone no longer decides such a part. `inbox`, `view` and
  `propose` name who decides (`decided_by`), and the inbox lists first what is yours to decide (REQ-000149, FR-000639,
  STEP-000244).
- Changed: `catalyst merge report` says whether the table is on (`on` with `--json`). The kernel's documents say who
  decides a proposal where it is on, and that a proposal is refused only when a part it changes has moved (REQ-000149,
  STEP-000247).
- Fixed: two people who each proposed a change to one entity before either's was published got the same file name for
  their cases, and the second push stopped. A case's file name now ends with its author's `userid`; existing cases keep
  theirs (BUG-000112).
- Fixed: `spec/journal-entry.schema.json` describes `proposal` and `proposed_by`, which accepting a proposal records.
- Added: where the merge table is on, `criterion push` and `share push` look at what was changed by hand. A part others
  decide is asked about before anything is published (exit `3`); with `--propose` it becomes a proposal for them and the
  rest is published (`proposed` with `--json`). The preview names what a role of yours decides. A server refuses what a
  client did not settle, and takes what a role decides without a command's grant or a reconciliation level
  (REQ-000149, FR-000640, STEP-000245).
- Fixed: accepting a proposal that changes the `Filename` or a reference left the file under its old name and what it
  cites without its back-reference. Both now follow, as with `rename`, `link` and `unlink` (REQ-000149, FR-000638,
  STEP-000243).

## 0.141.0 — 2026-12-27

- **Breaking:** the flat `catalyst.toml` (`project_name = "…"`, no section) is no longer read (REQ-000147, STEP-000237,
  fw-STRUCTURE-000042; migration `0.141.0/catalyst-toml-only-in-sections.md`). Every command stops, exit `4` (`check`
  `1`), and names the one that converts it. `catalyst migrate --apply` now does so without `--sections`, still accepted;
  so does a `catalyst sync apply` run by this release. The launcher and `catalyst mcp` still find such a project and
  hand it to its own catalyst, so one not synced yet works as before.
- Added: work that is fine alone and wrong together opens a case. When one person retires a rule while another adds
  work that leads to it, no file is changed twice, and nobody was told. A push through git, a push to a server and the
  shared branch a server takes in now look for a problem that neither side had alone: both changes land, a `RECON-`
  case names them, and `share push --json` lists them (`together`) (REQ-000146, FR-000630, STEP-000238).
- Added: `catalyst criterion combined` finds what two pull requests, open at the same time and merged one after the
  other, made wrong together. `criterion sync` and `share pull` say so, the next push of whoever landed second opens a
  `RECON-` case, and the criterion's workflow warns on the run after the merge; `--open` lets anyone open the case. A
  squashed or rebased pull request leaves no merge to look at (REQ-000146, FR-000630, STEP-000239).
- Changed: a criterion shared through a server merges by the same parts as through git. `share pull`, and a `share push`
  that finds files moved, merge each entity and rule document both sides changed, and ask about a part both changed
  (`--take-shared`, `--dispute`, exit `3`). A landing lands what nobody else changed; for a part the shared branch
  changed too, that version stands and the server opens a `RECON-` case holding both (REQ-000146, FR-000627,
  STEP-000236). It stopped whole on any document both had changed.
- Changed: `catalyst merge report` says who was asked about a part both sides changed, and whether they kept the shared
  version or which `RECON-` case holds both (`asked` with `--json`) (REQ-000146, STEP-000241).
- Fixed: a merge journaled in the same second as the edit it took in, or by a computer whose clock is behind, is read
  after that edit. It was read first, and `check` reported a broken chain that was not there (BUG-000111).
- Fixed: an entity renamed, or a file removed, can be published through a server, and lands: the server took the old
  name's removal for an unjournaled change, and a landing that removed a file always failed (BUG-000110).
- Fixed: a merge that is one side's own text keeps its line endings, and leaves nothing uncommitted on Windows
  (STEP-000236).
- Changed: a push through git (`criterion push`, `share push`) merges each entity and rule document both sides changed
  part by part: changes to different fields, sections or rules land together, neighbouring rows and a renamed file
  included. A part both changed is asked about, with both versions, before anything is published (exit `3`):
  `--take-shared <code>` keeps the shared one, `--dispute <code>` opens a `RECON-` case holding both, the shared one
  standing until it is decided. Two edits of one section, which git blended when their lines were apart, are now asked
  about. The merge's entry says what was contested (`contested`); `share push --json` lists the cases (REQ-000146,
  FR-000626, FR-000628, STEP-000235).
- Fixed: a push after its pull request was squashed no longer meets its own earlier version as a conflict (STEP-000235).
- Changed: `catalyst reconcile <case> accept` takes a proposal whose entity changed since, when the parts the proposal
  changes did not: what others changed elsewhere stays, and the entry names the authors of both versions. A part both
  changed is refused by name; `accept-with-edits` follows the same rule. Approvals of the proposed version do not count
  for a merged one (REQ-000146, FR-000629, STEP-000234). It refused whenever the file had changed.
- Fixed: an upgrade with Copilot (`catalyst agent run --agent copilot sync-framework`) can run catalyst. Copilot denies,
  in `-p` mode, whatever no rule allows, so every such upgrade did nothing. That run, and no other, now passes
  `--allow-tool=catalyst`: catalyst's own MCP server. It may also read and edit the project's criterion, but its `.git`
  and `.venv`, for the migrations' judgment steps; never the shell (BUG-000109, STEP-000229).
- New: `/catalyst <command> [<arguments>]` in Copilot CLI's slash menu, e.g. `/catalyst sync-framework`. `catalyst agent
  install copilot` writes it as a personal skill; run it again on a machine already wired, which `catalyst agent status`
  reports as incomplete until then (REQ-000148, STEP-000240).
- Fixed: a Copilot run whose tools were denied is reported as failed, with the tools named (BUG-000109). It was
  logged as done.
- Fixed: `catalyst sync`, and an agent run of `/sync-framework`, run the newest catalyst on the machine when the
  project's own is older (BUG-000109). One before 0.135.2 refused the version an upgrade asks for. Run `catalyst runtime
  install` to refresh the launcher. An upgrade also starts on a project whose `catalyst.toml` is still flat.

## 0.140.0 — 2026-12-26

- Fixed: `catalyst init` journals every file it installs, the install ledger aside, so `catalyst check` reports a hand
  edit to any of them (BUG-000107, STEP-000228). It journaled five, and an edit to another went unnoticed until a
  command first wrote that file. Upgrading a criterion installed before this release: run `catalyst migrate --apply`
  once; its new `journal` step records the first state of the files its journal does not name (STEP-000232). A file
  changed or added by hand is listed for a person instead.
- Fixed: `catalyst monitor` judges a cited artifact by its Status when the commit was made, as the pull-request gate
  does; it judged it as it is when the monitor runs, so a commit made while its step was open got a false
  `no-finished-artifact` break once the step was done (BUG-000108, STEP-000231, fw-STRUCTURE-000036). The commit hook
  still judges the commit being made by the Status now.
- Changed: `catalyst init`, and `catalyst move --to-home`, write `catalyst.toml` in sections (REQ-000143, STEP-000230,
  fw-STRUCTURE-000042). A catalyst before 0.139.0, and a tool that reads only the flat keys, finds no project in such a
  file. A flat file still reads the same and is still written flat.
- New: `catalyst migrate --apply --sections` writes a flat `catalyst.toml` in sections, journaled and not committed.
  Only when asked: `catalyst migrate` offers it, and a plain `--apply` leaves the file flat. A file that contradicts
  itself is reported and left as it is (REQ-000143, FR-000614; migration `0.140.0/catalyst-toml-in-sections.md`).
- New: `catalyst migrate --keep <file>[:<n>,…]` keeps as written a line naming `.criterion` that a person means, such
  as a pattern a check must match: recorded by its text in `modules/declined.json` (`references`) and journaled, it is
  no longer listed or rewritten by `--apply` while the line is unchanged; every other path under `.criterion/` is still
  rewritten (BUG-000106, STEP-000227, fw-STRUCTURE-000037). `--apply` rewrote every one.
- Changed: catalyst needs Python 3.13 or later (3.11 before); a machine or a criterion's CI on an older one must
  upgrade first. With `uv`, a criterion's runtime brings its own Python, now always 3.13. 3.15 is optional: allowed,
  and tested in a CI run of its own that never blocks.
- Changed: the gate workflow catalyst writes into a criterion's repository runs on Python 3.13. One it already wrote is
  rewritten by the next `catalyst criterion push`.

## 0.139.0 — 2026-12-26

- `catalyst.toml` may have one section per subject (REQ-000143, ADR-000052, fw-STRUCTURE-000042), beside the flat
  layout: `[project]`, `[catalyst]`, `[criterion]`, `[product]`, `[journal]`, `[policy]` and `[serve]`, recognised by
  `[project]`; `FORMAT.md` §1 gives each key's place. This release reads both and keeps a file in the layout it has;
  `catalyst init` still writes the flat one, and no migration converts a file yet. Do not convert one by hand while an
  older catalyst, or a tool that reads only the flat keys, opens the project.
- Changed: `repoed` and `catalyst_repo` are no longer written, and are dropped from `catalyst.toml` when a command next
  writes it. Nothing read them: a criterion is shared when `share`, its URL or its git remote says so.
- Fixed: a command that writes `catalyst.toml` (or `profile.toml`) keeps the tables it does not know; it dropped them.
- The merge table (REQ-000145, ADR-000053): a module may declare in `module.yaml` `merge` which of its roles decides
  each part of its types and which may write it, and a criterion may replace a line in `IAM/merge.json`. `catalyst
  check` and `catalyst module audit` check it, and the new `catalyst merge table [<TYPE>] [--json]` shows the table in
  force. It is declared only: no merge changes.
- The journal records what a report on the merge table will need (REQ-000145):
  - `role_ids`, on every entry: the ids of the installed roles the signer held, as the identity provider said. **The
    shared journal keeps people's roles for good.** A `catalyst serve` server refuses a push that records a role its
    signer does not hold. An older server ignores the field; an older entry has none.
  - `versions`, on a merge's entry: the three versions of each file both sides changed.
  - A push, pull or landing that stops on a conflict is journaled, once per set of versions (`action: "conflict"`,
    `stopped`). `criterion push` commits that entry on the topic branch.
- New: `catalyst merge report [--since <date>] [--json]` says what the merge table would have decided for each file two
  sides changed at once, part by part, and where a person decided otherwise (REQ-000145). It only reads.
- Fixed: whoever wrote a version of a file stays its author when someone else records it again, by settling a conflict
  with it or restoring it, and cannot approve it at a gate (BUG-000103). Only the last to record it counted. Both
  count now: such a version needs its approval from a third person.
- Fixed: `CLI.md`'s steps for withdrawing an edit that conflicts in `criterion push` led to the same conflict again
  (BUG-000104). They now rebase by hand, taking the shared version at each stop, and a test runs them as written.
- Fixed: `catalyst signal settle --how rule|dismiss` settles a break that only `catalyst gate` finds, in a commit whose
  message carries no trailer for it (BUG-000105, fw-STRUCTURE-000031). Such a commit failed its pull request for good.
  A signal recorded later for the same commit is no longer taken for one already settled.
- Changed: the Observer's description no longer says it proposes changes; no command ever let it (REQ-000145).
- Fixed: `catalyst monitor` records the warnings and breaks of a commit whose changes were journaled before it was
  made, in a `signal` entry of their own, without onboarding its files again (BUG-000070, STEP-000214,
  fw-STRUCTURE-000036, amended). Such a commit was never onboarded, so its signals stayed message text: no inbox and
  no `catalyst signal list` showed them. `monitor --json` lists it with `entries` 0; `--review` reviews only the
  commits it onboarded.
- Fixed: `scripts/check_kernel_purity.py --rules <criterion>` checks the kernel's rule documents, which live in
  catalyst's criterion, for a module's names and roles, a retired rule and an `**Amended …**` note left out as history
  (BUG-000070, STEP-000215, fw-IDENTITY-000020). A multi-word role name is now found across a line break and in the
  plural, by this check and by `catalyst module audit`. `/dogfood` runs it.
- Fixed: `scripts/check_kernel_purity.py` reads a format-3 module's entity types (its `entities` map), so it checks
  entity prefixes, folders and names again; it read only format 2's `entity_types`, and checked none of them since the
  modules moved to format 3 (BUG-000102, STEP-000222, fw-STRUCTURE-000018). A numbered citation (`PREFIX-000125`) is
  an ID and passes; a folder counts only in a criterion path (`.criterion/<folder>/`, `<location>/<folder>/`,
  `<folder>/<PREFIX>-`, `<folder>.md`), not as any `tests/`; `CHANGELOG.md` and the migrations are history for entity
  names too.
- Concurrent work merges without accidents (REQ-000144, ADR-000053; the first phase of merging by part and role, no
  roles involved yet):
  - Two people who each create an entity of one type no longer block each other on a `catalyst serve` server. Indexes,
    fields derived from references and the signers ledger merge by what each side added and removed, on `share pull`
    and `share push`, and on `criterion push`. What people wrote on both sides still stops, and so does a reference
    added while the other side changed the entity's `Status`.
  - The entry of a merge names every author of the merged version (`authors`), and none of them can approve it at a
    gate. Only the person who pushed was recorded.
  - A landing that shares a file with an open one waits for it. A conflict on a document opens a `RECON-` case, when
    the server has an identity to sign its own entries.
  - `catalyst serve` refuses a push with an entry whose command none of the signer's grants allows (identity
    provider tokens). **Someone whose role lacks a grant they used from an altered or outdated client is now refused.**
    The server ignores the client's `role_check = "warn"`.
  - Fixed: on a criterion joined through a server, a file's first journal entry recorded it as new (`before: null`).
    `journal verify` accepts two people starting from a file's state before its first entry.
- Fixed: `catalyst sync apply` rewrites a shared criterion's gate hash (`bin/catalyst.pyz.sha256`) when it replaces
  the vendored CLI, and journals it with the sync (BUG-000071, STEP-000203, fw-STRUCTURE-000011). Only `catalyst
  criterion push` rewrote it, so a sync published with a plain `git push` failed the criterion's CI gate, on that
  push and every pull request after it. A criterion without the gate still gets no hash file.
- Fixed: `catalyst edit`'s help names entity IDs only, as fw-STRUCTURE-000021 defines the verb; it promised rule
  IDs, then refused them as unknown artifacts (BUG-000073, STEP-000204). Given a rule ID, `edit` (and `rename`,
  `status set`, `link`, `unlink`) now says it is a rule and that a rule changes in its document (`/rule amend`,
  `/rule retire`, journaled with `catalyst journal append --command /rule`).
- Fixed: from an installed catalyst, `catalyst definition migrate ledger|user|role <version>` finds the kernel's
  own definitions without `--kernel`, as migrations 0.106.0 and 0.128.0 and `catalyst migrate` tell a deployment to
  run it (BUG-000074, STEP-000205). It looked only in a catalyst checkout, so it knew only the module's types.
  `catalyst migrate` had the same gap: it planned with no kernel, so it compared no templates and listed no
  judgment steps. Both now use the kernel the running catalyst.pyz carries, as `catalyst init` does, and ask for
  `--kernel` when there is none.
- Fixed: `catalyst workspace init` journals the `catalyst.toml` change it makes in each member's own journal
  (BUG-000066, STEP-000206, fw-STRUCTURE-000009). It journaled only in the workspace criterion, so every member's
  `catalyst check` failed on an unjournaled `catalyst.toml`. A member whose criterion it cannot reach is reported
  with the `catalyst journal append` that settles it.
- Fixed: `catalyst migrate` lists only the judgment steps left (BUG-000075, STEP-000211, fw-STRUCTURE-000037).
  One whose outcome is on disk (a `catalyst definition migrate <type> <version>` step and its definition's version,
  the landing policy and `IAM/landing.json`, the criterion's old place and the documents that still name it) drops
  once done; the others stay, marked not checkable. `migrate --json`'s steps gain `checkable`.
- Fixed: a person whose reconciliation level is `propose` can propose a change, revise a proposal and withdraw their
  own (BUG-000101, fw-IDENTITY-000008). All three also asked for the `cmd:reconcile` grant, which only the roles that
  decide cases hold, so Contributors and Developers were refused; and `catalyst serve` refused an author's withdrawal.
  Deciding a case still needs the grant and the level `full`.

## 0.138.2 — 2026-12-25

- Fixed: `catalyst monitor` (and `catalyst journal adopt`) no longer reorders a file's journal chain when it onboards
  an old commit after later work on the same file was journaled (BUG-000100, STEP-000202, fw-STRUCTURE-000009,
  fw-STRUCTURE-000035; issue #427). The old commit's state was appended as the newest one, so the later commit
  looked unrecorded (`unrecorded-change`) and, after another monitor run, `catalyst check` could fail with
  `journal unjournaled` on a committed, unchanged file. The old commit is now recorded as history only
  (`superseded`). A project already affected settles with one `catalyst journal append --file <path>` per file
  reported.

## 0.138.1 — 2026-12-18

- Fixed: from a project whose root is a subfolder of its git repository (a monorepo), `catalyst check` no longer
  reports every journaled blob as unpinned, and `catalyst journal pin` adds to the pins instead of replacing them
  with the blobs of its own run (BUG-000099, STEP-000201, fw-STRUCTURE-000009). The pins under
  `refs/catalyst/journal` were listed relative to that subfolder, so they read as empty. No blob was lost; run
  `catalyst journal pin` once after upgrading to put every journaled blob back in the pin ref's tree.

## 0.138.0 — 2026-12-16

- Fixed: `catalyst hook stop` no longer blocks a session on another session's unjournaled work (BUG-000098,
  STEP-000200, ADR-000026). Its baseline is taken when the session starts, so a file another session left
  unjournaled while it ran blocked it, with nothing it could do. New `catalyst hook edit`, Claude Code's `PostToolUse`
  hook for `Edit`/`Write`/`MultiEdit`/`NotebookEdit` (wired by `catalyst agent install claude-code` — run it again —
  and the plugin), records the files each session writes; at stop, a new unjournaled file another session recorded
  writing, and this one did not, is reported, not blocked on. A file written by a shell command, or by both
  sessions, still blocks.
- Added: `catalyst brief <file>` shows what went wrong in a file before, for whoever is about to change it
  (REQ-000142, STEP-000199, fw-STRUCTURE-000041): up to three entities, the most serious then the most recent first,
  found through the journal and the commits that changed the file; `--all` shows every one, `--json` follows
  `spec/brief.schema.json`. A file with none prints nothing. It only reads.
- Added: a type may declare `in_brief: true` (its entities record something that went wrong, so a brief shows them) and
  `brief_order`, the enum field that ranks them, its first value the most serious. Both are read from `module.yaml`
  and ETD files and served in the type view (`spec/graph.schema.json`); `catalyst check` reports a `brief_order` that
  names no enum field of the type, or one on a type without `in_brief`. Until a module declares them, `brief` needs
  `--type <TYPE>` (and `--order <field>`).

## 0.137.7 — 2026-12-16

- Fixed: `catalyst criterion push` writes no CI gate into a workspace criterion (BUG-000097, STEP-000198). It
  refreshed the project criterion's `.github/workflows/catalyst.yml` there and journaled `CI gate refreshed`; a
  workspace criterion vendors no `bin/catalyst.pyz`, so that workflow would fail every push and pull request once
  merged. `create` already wrote none for one.

## 0.137.6 — 2026-12-16

- Fixed: a workspace criterion's `version.txt` follows the installed catalyst (BUG-000096, STEP-000197). `catalyst
  sync` refuses a workspace criterion (BUG-000094), which left the file at the version `workspace init` wrote —
  `0.0.0` for one made before 0.137.4 — and kept its closed journal shards from being archived. New `catalyst
  workspace upgrade <name>.code-workspace [--as <you>]` records the installed catalyst's release, journaled and
  signed by the verified identity; `check` warns (`version:`) while a workspace criterion records an older kernel.

## 0.137.5 — 2026-12-15

- Fixed: `catalyst migrate --apply` signs its journal entries with the verified identity's username, as every writing
  command does (BUG-000095, STEP-000194, fw-IDENTITY-000002). `--as "<display name>"` was journaled as typed,
  opening a second journal folder (`<display-name>@<userid>/`); `--as` naming anyone else than the logged-in
  identity is now refused. Entries already written under a display name stay where they are (the journal is
  append-only).
- Fixed: the distribution's READMEs list releases by version, newest first (BUG-000093, STEP-000196). The packager
  sorted release folders as text, so v0.99.0 was listed above v0.137.3 and a module's overview showed v0.9.0 as
  latest instead of v0.10.0.

## 0.137.4 — 2026-12-15

- Fixed: `catalyst sync plan|apply` refuses a workspace criterion (exit `2`) instead of planning a full deployment
  upgrade for it — every migration, a vendored CLI, the kernel documents and entity definitions (BUG-000094,
  STEP-000193, fw-STRUCTURE-000012). `catalyst workspace init` records the kernel version it was made with in
  `version.txt` (a kernel release's manifest, catalyst's checkout, else the running release), never `0.0.0`.

## 0.137.3 — 2026-12-15

- Fixed: a workspace criterion passes `catalyst check` (BUG-000092, STEP-000192, fw-STRUCTURE-000012). `check`
  recognises one (`$CATALYST_HOME/workspaces/<name>/criterion`, scope `workspace criterion`) and no longer asks it
  for a deployment's `definitions/` (INV-23) or `workflows/` (INV-24); `catalyst workspace init` seeds the rule and
  domain templates its rules are written with (INV-8, INV-20).

## 0.137.2 — 2026-12-14

- Fixed: a workspace member's criterion CI resolves the workspace's shared rules (BUG-000087, STEP-000191,
  fw-STRUCTURE-000033). A member criterion records its workspace in `workspace.json` (name, shared URL and branch,
  rule prefixes, domain codes), written by `criterion create`/`push`; a bare `--working-copy` checkout inherits from
  it. The CI workflow runs the new `catalyst workspace fetch` before `check`, with the repository's
  `CATALYST_WORKSPACE_TOKEN` secret; without it, references to the workspace's rules and domains are `unverified`
  warnings instead of `dangling-ref`/`ungrounded` errors. Share the workspace criterion first
  (`catalyst --working-copy ~/.catalyst/workspaces/<name>/criterion criterion create <url>`), which now shares a
  workspace criterion: on the shared branch, pushed, its sharing journaled in it, without a CI gate.

## 0.137.1 — 2026-12-13

- Fixed: a part's legacy `$CATALYST_HOME/logs/<part>/commands.log`, written again by a catalyst 0.136.x still running
  on the machine after the move, is appended to the new log instead of being left behind for good, and the old folder
  goes (BUG-000086, STEP-000190, fw-STRUCTURE-000040). Archives still never overwrite one already in the new folder.

## 0.137.0 — 2026-12-13

- Changed: each part's command log moves to `$CATALYST_HOME/projects/<part>/logs/commands.log`
  (`~/.catalyst/projects/catalyst-core/logs/…` by default), its zipped archives beside it (REQ-000141, STEP-000189,
  fw-STRUCTURE-000040). A part's logs still in `$CATALYST_HOME/logs/<part>/` are moved there by its next run, never
  overwriting a file already in the new folder, and the old folder is removed once empty.

## 0.136.0 — 2026-12-12

- Added: every run of the `catalyst` command line is logged (REQ-000140, STEP-000187, fw-STRUCTURE-000040): one JSON
  line, appended when it ends, to `$CATALYST_HOME/logs/<part>/commands.log` (`~/.catalyst/logs/…` by default), with
  its start, duration, account, directory, arguments (every secret's value masked), exit code and, when it failed, the
  error. The part is `catalyst-core` for the kernel, `catalyst-<module>` for the commands a module's task runs
  (`catalyst task` hands it to the task) and, for a client of the CLI, the name it sets in `CATALYST_LOG_PART`
  (`catalyst-ui`, `catalyst-user-management`). A log that cannot be written never fails the command.
- Added: command logs and journal shards rotate by time or size, daily or at 10 MiB by default, and what is rotated is
  zipped byte for byte (REQ-000140, fw-STRUCTURE-000040). A log keeps its newest 30 archives; a journal archive
  (`<shard>.jsonl.zip`) is never deleted, and every journal reader reads it as the shard it holds.
- Added: `catalyst settings show|set|reset` reads and edits this machine's `$CATALYST_HOME/settings.toml`, where the
  rotation periods and limits are.
- Changed: journal shards are named by day (`2026-12-12.jsonl`) instead of by month, unless
  `rotation.journal.period` says otherwise.
- Upgrading: a catalyst before 0.136.0 cannot read a zipped shard. Closed shards are zipped only once the deployment
  and, for a criterion shared through git, its shared branch as last fetched are both on 0.136.0 or later; a criterion
  shared through `catalyst serve` is not zipped (BUG-000085). Everyone who reads the criterion needs 0.136.0 by then.

## 0.135.2 — 2026-12-12

- Added: `catalyst sync plan|apply --kernel X.Y.Z` and `--module <id>@X.Y.Z` fetch those releases from the
  distribution (REQ-000139, STEP-000185): catalyst's public distribution repository, or `$CATALYST_DISTRIBUTION_URL`
  (an https or `file://` URL, or a local folder). They land in `$CATALYST_HOME/cache/distribution/` with the deployed
  kernel's zip beside them as the sync's base, are reused, and are refused unless each is a release zip of the version
  asked for. A headless `/sync-framework <version>` no longer needs a checkout or a download it cannot make.
- Changed: `/sync-framework … --confirmed` (CODE-OF-CONDUCT §4): the person confirmed in a host (the catalyst UI's
  Upgrade), so a plan with no conflict and no step for the person is applied without asking; otherwise the agent stops
  after the plan, applies nothing and reports why. Without it, the plan still waits for the user's confirmation.

## 0.135.1 — 2026-12-11

- Added: `catalyst agent status` says which agents `catalyst agent run` can drive on this machine (REQ-000138,
  STEP-000184): each row of `--json` gains `binary` (the CLI its run adapter starts; null with no adapter) and
  `runnable` (that CLI is on PATH); the text output marks such an agent `runs`. A UI offers only those for the calls it
  makes, so a migration never goes through an IDE's chat.
- Fixed: a writing verb (`new`, `edit`, `link`, `status set`, `rename`, `restore`) whose journal entry is refused
  restores the files it wrote, so none stays written and unjournaled (BUG-000082, fw-STRUCTURE-000009). An index
  another writer already regenerated and journaled is left out of the entry, never a reason to refuse it: two
  sessions creating entities in one criterion at once no longer leave a new entity unjournaled.

## 0.135.0 — 2026-12-11

- Added: `catalyst identity stop [--dir <checkout>]` stops catalyst-users
  (REQ-000137, STEP-000183, fw-IDENTITY-000018): `docker compose stop` in
  its checkout (`--dir`, else the last logged run's), keeping its containers
  for the next `identity start`. Every stop is logged in
  `$CATALYST_HOME/services/catalyst-users/logs/runs.log` like a start
  (`how: catalyst identity stop`); `identity start --last` prints the latest
  run, a start or a stop. The UI's Users panel uses it for its power switch.

## 0.134.0 — 2026-12-10

- Added: a type may declare `parent_field`, a `ref` or `ref-list` field whose first target its entities are shown
  under when it is not the grounding field (REQ-000136, STEP-000180): a module can show a test under the requirement it
  verifies. It is read from `module.yaml` and ETD files and served in the type view
  (`catalyst graph`, the UI; `spec/graph.schema.json`); `catalyst check` reports one that names no field of the type, or a field that is not a
  reference. An `inherited` type is still shown under its `grounding_field`.
- Fixed: `journal verify` (and so `catalyst check`) no longer reports a `.DS_Store`, `Thumbs.db` or `desktop.ini` as
  unjournaled when a journal entry once recorded it by mistake (BUG-000079): the operating system rewrites it at will.
  It is the set `check` already ignored as unrecorded changes.

## 0.133.0 — 2026-12-09

- Added: a type's guards gain `subsections_have: <section> / <label>` (REQ-000135, STEP-000178). Entering the
  guarded state needs every `###` subsection of `## <section>` to carry a `- **<label>**:` item that holds a link or
  a code span; `status set` names each subsection without one, and a section with no subsection passes.
- Added: any guard may end with ` since <YYYY-MM-DD>`. `status set` applies it as before; `catalyst check` skips it
  for an artifact whose journal shows it entered its state before that date, or never records it entering it, so a
  guard a module adds does not flag work closed before it existed.
- Changed: `catalyst check` reports every malformed guard as an error (an unknown condition, a `since` that is not a
  date, a `subsections_have` without ` / `), where it used to report only a malformed `holds`.

## 0.132.2 — 2026-12-06

- Fixed: `catalyst check`, `catalyst trace` and `catalyst unrecorded` report a hand commit carrying the commit hook's
  commit-note as waiting for the source's monitor (BUG-000078). They name `catalyst monitor`, as `catalyst inbox`
  already did, instead of `catalyst journal adopt`, which journaled the commit without its signals. Such a commit is
  only ever a warning at the format's level; `catalyst unrecorded --strict` still fails on it until the monitor
  onboards it. `catalyst unrecorded --json` gains `waits_for_monitor`.

## 0.132.1 — 2026-12-06

- Fixed: `catalyst gate` and the commit hook agree on an acknowledged break (BUG-000077). The hook lets a commit with
  a `Catalyst-Ack:` line through. The gate shows the acknowledgement and fails on the break until a holder of the
  rule grant settles it (`catalyst signal settle <commit> --how rule|dismiss`). After that it prints the break as
  `SETTLED` and passes. `signal settle` now accepts a commit the monitor never onboarded, recording the warnings and
  breaks its message carries first, and takes any revision (`HEAD`, a branch) as well as a SHA prefix. An artifact
  cited both in full and by its short ID now counts as one break, in the hook's trailers and in the gate.
  `catalyst gate --json`'s breaches gain `acknowledged` and `settled`.

## 0.132.0 — 2026-12-06

- Added: the repository provider and the three pull-request gates are chosen at install (REQ-000125 Requirement 3,
  STEP-000177, design 35 §3–§4). `catalyst init --provider`/`--provider-api` and `--criterion-provider`/
  `--criterion-provider-api` name the product's and the criterion's providers, recorded in `catalyst.toml`
  (`product_provider`, `product_provider_api`, `criterion_provider`, `criterion_provider_api`). The default is
  `origin`'s public host, else the machine profile's choice, else plain git. catalyst then reaches the provider
  `catalyst.toml` names, so a self-hosted server works. `--gate-criterion-prs`, `--gate-merge-moves` and
  `--gate-merge-checks` (`on`/`off`, on by default) turn a gate off: gate (i) writes `IAM/landing.json` with
  `pull_requests: false`, and gates (ii) and (iii) list the module's default rule ids in `IAM/gates.json`
  `pull_requests.off`.
- Changed: `catalyst init` proposes before it installs. Without `--yes` it prints the proposal (the project, the
  module, the installer, the providers and each gate, with where each came from) and exits `3`. A script or CI that
  ran `init` adds `--yes`.
- Added: `catalyst setup [--repository hosted|local|git] [--yes]` readies the machine's repository provider as the
  default `init` proposes, in `$CATALYST_HOME/profile.toml`. `local` starts Forgejo 17.0.2 in Docker
  (`catalyst-forgejo`, port 3000); it is idempotent. The other parts of design 34's `setup` are REQ-000123's.

## 0.131.0 — 2026-12-05

- Fixed: `catalyst gate --protect` no longer forces a pull request's branch to hold the protected branch's tip
  (BUG-000076). Requiring an up-to-date branch is off by default; `--up-to-date` opts in (GitHub `strict`, Forgejo
  `block_on_outdated_branch`; on GitLab the project's merge method decides, and the plan says so).
- Added: catalyst's own CI runs `catalyst gate` on every pull request as the `catalyst-gate` job, the status check
  `catalyst gate --protect` makes required. It clones the criterion with the read-only deploy key and fails rather
  than skipping without it.
- Changed: the identity core is vendored from catalyst-users 0.12.0; `provision_roles` gains keyword-only `exact`,
  `plan` and `criterion` arguments that catalyst does not pass, so its behaviour is unchanged.
- Fixed: the membership ledger's at-rest test decodes the stored ciphertext before looking for plaintext
  (BUG-000072).
- Changed: `AGENTS.md`, `CLAUDE.md`, `QWEN.md` and `.github/copilot-instructions.md` rewritten by the
  instruction-files guide, with a test for `AGENTS.md`'s agent table.

## 0.130.0 — 2026-12-03

- Changed: each role belongs to its owner (REQ-000134, fw-IDENTITY-000020; fw-IDENTITY-000014 and -000017 amended,
  -000015 retired). The kernel's roles template holds only overarching roles, in every criterion whatever its
  modules: Contributor, Rule Steward, Release Manager, Observer, Admin and Criterion Admin. They grant only the
  kernel's commands, and the rule grant is the Rule Steward's by default. The roles it held for one module are that
  module's now.
- Changed: a module declares its own roles in `module.yaml` `roles` (`id`, `name`, `actions`, `reconciliation`),
  granting only its own commands. It never names, extends or manages a kernel role or another module's role.
  `catalyst role document` prints the kernel's roles, then each installed module's, each with its `owner`; an entry
  in the old grant form, one naming a kernel role, and an id another module declares are reported and left out.
  `module install` refuses a module whose role id is already held.
- Added: `catalyst module audit <module checkout>`, a module's standard role-ownership audit (exit `1` on an error).
  `scripts/check_kernel_purity.py` also reports a module's role named in the kernel, outside its frozen migrations.
  `catalyst check` warns when a role in a criterion's roles template is held outside its owner.
- Migration 0.130.0: `catalyst sync apply` writes the roles template's next version, each role under its owner,
  keeping the criterion's own roles. Judgment steps: upgrade the modules, provision the roles again, and give each
  person a kernel role.

## 0.129.0 — 2026-12-03

- Added: a module's guides (REQ-000132, fw-STRUCTURE-000039): how to write one kind of file, declared in
  `module.yaml` under `guides:` (a `version`, the `applies_to` globs, optionally the module's `command`) and shipped
  as versioned templates, `guides/<name>/TEMPLATE-GUIDE-<NAME>-v<N>.md`, with the placeholders `{{agent}}`,
  `{{project}}`, `{{guide}}` and `{{version}}`. `init`, `module install` and `sync apply` render a missing guide into
  the criterion's `guides/<name>.md`, frozen after that; `catalyst guide list|show|for|migrate` lists, prints, serves
  by path (nothing for a file no guide matches) and moves one to another version, journaled. The session start and
  the `catalyst mcp` server's instructions name each guide's globs. A module whose guides are wrong, or that shares
  a guide name with an installed module, is refused at install (`MODULE-SPECIFICATION.md` §6.7).
- Fixed: `catalyst agent` backs a file up as `<file>.before-catalyst` only when it holds something of the user's
  (BUG-000068). A file catalyst created is never backed up, so a backup no longer holds only catalyst's entries, and
  `uninstall` removes it, and the directories it leaves empty, once nothing of the user's is left; in the user's own
  file, the objects catalyst's entry leaves empty (`"hooks": {}`, `"mcpServers": {}`) go too. Install then uninstall
  leaves a machine as it was.
- Fixed: `catalyst sync apply` writes and journals the project's pointer only when it changes (BUG-000069). A
  release bump that had already set `kernel_version`, on the day of the sync, stopped the sync half-applied, the
  criterion's version and CLI written but unjournaled.

## 0.128.0 — 2026-12-03

- Added: `catalyst migrate` rewrites, in every run whatever the kernel, the paths under `.criterion/` that a
  criterion's living documents still name, to `$HOME/.catalyst/projects/<name>/criterion/` (REQ-000131,
  fw-STRUCTURE-000037): a `reference` step, taken by `--apply` and journaled with the run. History is left as written
  (the journal, the ledger, migration notes, DEPLOYMENT.md's dated lines, closed entities, superseded template
  versions), as are the files a sync owns and the generated indexes; a bare `.criterion`, the `.criterion/<path>`
  notation, a rule document and a deployed definition are listed as judgment steps.
- Changed: the kernel's deployed documents name the criterion's place instead of `.criterion/` (`ACCESS-CONTROL.md`,
  `ANALYSIS-PLAYBOOK.md`, `definitions/README.md`), and the ledger definition is at v2 for the same reason; a
  document names a criterion file by its place, `.criterion/<path>` staying the journal's and the CLI's notation
  (`FORMAT.md` §2).
- Fixed: `spec/migrate.schema.json` names the `identity` step kind `catalyst migrate` already emitted.
- Added: `catalyst agent install` wires twelve more agents (REQ-000133): `vibe` (Mistral Vibe), `qwen` (Qwen Code),
  `junie` (JetBrains Junie), `grok` (xAI Grok Build), `devin` (Devin, formerly Windsurf) and `kimi` (Kimi Code) get
  the MCP server, the session-start hook and the blocking end-of-turn check; `kiro`, `antigravity`, `amp`, `cline`,
  `augment` and `zed` get the MCP server only, their hooks not able to block a turn or not documented. catalyst's
  entries in an agent's TOML files are found by the launcher's path, like its JSON entries. `catalyst hook start
  --format vibe` answers in Vibe's `hook_specific_output.additional_context`.
- Changed: the generic agent entry `AGENT.md` is now `AGENTS.md`, the cross-agent convention most agents load on
  their own; it lists every agent's entry. Added beside `CLAUDE.md`: `COPILOT.md` (Copilot CLI and VS Code agent
  mode, reached through `.github/copilot-instructions.md`), `GEMINI.md` and `QWEN.md`, which their agents load by
  name, and under `agents/` one entry per other agent (Codex, Cursor, Vibe, Junie, Grok Build, Devin, Kimi Code,
  Kiro, Antigravity, Amp, Cline, Augment, Zed, Goose, OpenCode, Aider). Each states what `catalyst agent install`
  wires for it. They serve catalyst's own repository; a deployment still writes none of them.

## 0.127.0 — 2026-11-30

- Added: `catalyst identity start [--dir <checkout>] [--issuer <url>] [--wait <s>] [--last]` (REQ-000130,
  fw-IDENTITY-000018): starts catalyst-users (`docker compose up -d` in its checkout, the last logged one by default),
  waits for its realm, and logs every start in `$CATALYST_HOME/services/catalyst-users/logs/runs.log`, one JSON line
  each, the last the latest. A start made by hand is logged as observed, from Docker's record, its command null, by
  `identity start` and `identity status`. Needs no deployment.
- Changed: `catalyst monitor` requires `--branch <b>` and reads that branch (fetched first; `--no-fetch` reads it as
  it is here) (STEP-000170).

## 0.126.0 — 2026-11-29

- Added: hand-made source changes onboarded on their own (REQ-000129, fw-STRUCTURE-000035, 000036, ADR-000051). The
  commit hook writes catalyst's signals into every source commit's message as trailers (`Catalyst-Note: -1` always,
  `Catalyst-Warning: 0`, `Catalyst-Break: 1`) and needs no ID or `chore:` any more; a break stops only a holder of the
  rule grant, who may acknowledge it (`Catalyst-Ack:`). `catalyst monitor` onboards the source's new commits for a
  Criterion Admin, an Admin or the jōshi; `--review` has the agent judge each against the rules its files serve
  (`/review-changes`, `catalyst review`, `catalyst signal add`). `catalyst signal settle`. The inbox gains
  `commit-warning`, `commit-break` and `criterion-behind`.
- Added: the rule grant (fw-IDENTITY-000017): the kernel's `/rule` command (create, amend, retire), `cmd:rule` for the
  Tech Lead.
- Added: single-user mode (REQ-000128, fw-IDENTITY-000016, ADR-000050): one jōshi (or duke, or duchess), verified by
  the operating system and bound to a local account and machine, holding every right; `init --mode`, `identity
  single|multi|rebind`; their own approvals and acceptances count, marked `single_user_assent`.
- Added: repository providers and pull requests as gates (REQ-000125, design 35): GitHub, GitLab and Forgejo through
  one interface; `catalyst gate` with block rules, merge proposals, `--decline`, `--protect` and `--from-provider`
  (squash and rebase merges); a criterion that lands without pull requests.
- Changed: laws L1, L2 and L4 reworded for the above. Migration: `migrations/0.126.0/hand-made-changes-and-single-user.md`.

## 0.125.1 — 2026-11-06

- Fixed: a project moved to a folder with another name keeps a valid journal chain (BUG-000067, fw-STRUCTURE-000009).
  Journal entries written before kernel 0.38 name project files with a repository prefix (`<project>:<path>`). That
  prefix was matched only against the folder's name, so after a move those entries counted as another repository's
  files and `catalyst check` reported a chain error. The prefix now also matches the name `catalyst.toml` records
  (a legacy pointer's `project_name`). No deployment needs a step.
- Changed: catalyst's own repository is a member of a VS Code workspace's meta criterion (`workspace` in
  `catalyst.toml`).

## 0.125.0 — 2026-11-06

- Added: `catalyst agent run` reads Gemini CLI's and GitHub Copilot CLI's JSON event streams (REQ-000120, roadmap R5.5,
  owner decision B2). Gemini CLI runs with `--output-format stream-json`: its replies (chunks joined into one text per
  reply), its tool calls and their results, a tool its policy refused (named in `denied`, and the run is then not
  `ok`), and its token usage and duration. It reports no cost, so `cost_usd` is null. Copilot CLI runs with
  `--output-format json`: its replies, tool calls, denied permissions, turns and duration. Its `end` is made when it
  exits, `ok` on exit `0` with no `session.error` and nothing denied. It is `measured: false` unless the CLI wrote
  token usage, and `cost_usd` is null (Copilot bills premium requests, not dollars). Until now both were run in `-p`
  mode and only their printed text was passed on. As before, catalyst passes neither agent a flag that widens its
  permissions. A run whose agent reported no tokens keeps `measured: false` in the run log (`agent runs`,
  `spec/runs.schema.json`), and its summary line says "tokens not reported" instead of zeros.
- Added: `--json` on the analysis verbs that write (REQ-000121, roadmap R6). `catalyst analysis start`, `record`,
  `diff`, `reconcile`, `decide`, `close` and `abandon` print one object
  (`spec/analysis-change.schema.json`): the verb, the analysis's phase after it, its warnings, what it did, and the
  analysis as `analysis status --json` reports it. Checks, refusals and journal entries are unchanged.
- Changed: CI comments and CONTRIBUTING.md say that a stalled macOS job is one that never gets a runner, not a
  timeout.

## 0.124.0 — 2026-11-03

- Added: a module may make a type's creating command the only grant that creates it (REQ-000119,
  fw-STRUCTURE-000026). Next to `created_by: /<command>`, an entity in `module.yaml` (or an ETD file) may declare
  `created_by_exclusive: true`. `catalyst new` for that type then checks the declared command's grant alone
  (`cmd:<command>`, or `cmd:*`): neither `cmd:create`, nor a `create-<type>` alias, nor `create:<TYPE>` lets a signer
  create it. Without the flag (the default, `false`) the general create's grant still counts, as before. The creation
  check also accepts the declared command's grant, so a role holding that command alone may create the type.
  `role_check = "warn"` warns instead of refusing, as for any grant. Opt-in: no deployment needs a step.

## 0.123.0 — 2026-11-03

- Added: a module may give the kernel's roles its own commands, and `catalyst role document` prints the roles to
  provision (REQ-000118). In `module.yaml`, `roles` is a list of `{id, actions}`, where `id` is a kernel role and
  `actions` are the module's `/commands`. `catalyst role document` prints the kernel's roles template with each
  installed module's actions merged in, as the file to give `catalyst-users roles provision`. A provider already set up
  gets the commands when that document is provisioned again.
- Fixed: the kernel's default roles let Tech Lead / Architect and Release Manager run `/reconcile` (BUG-000064). Both
  had the reconciliation level `full` but no `cmd:reconcile` grant, so only an Admin could decide a `RECON-` case. A
  provider that is already provisioned gets the grant when `catalyst-users roles provision` is run again with the
  template.
- Added: CI checks that every pushed commit's changes are in the journal (REQ-000117). The Deployment Rules workflow's
  new `journal` job clones the private criterion named in `catalyst.toml` with a read-only deploy key (the secret
  `CRITERION_DEPLOY_KEY`) and runs `catalyst unrecorded --strict` and a full `catalyst trace` over the pushed range or
  the pull request's range. It fails a pull request into `main` or `release` and warns elsewhere, since a commit's
  entries reach the shared criterion only when its criterion pull request is merged (CONTRIBUTING.md gives the order).
  Without the secret it prints a notice and checks nothing. The range logic is `scripts/ci_range.py`, shared with the
  trace step.
- Changed: `catalyst identity status` asks the provider whether it confirms the stored login, when tokens are stored and
  the provider is reachable. It adds `verified` (`yes`, `no`, `unreachable`, `not_checked`) and, on `yes`, `username`
  (`spec/identity-status.schema.json`). The check uses the person's own session only and never the system account, so
  a lapsed session reads `no`, not as verified. The offline `logged_in` and `session` fields are unchanged; the
  `status` row of `identity --help` and `CLI.md` say so.
- Chore: the process modules declare `created_by:` (REQ-000113, fleet fix 6.2) on the types whose creating command is in
  their `commands:` catalogue. The modules' own changelogs and migrations say which types; none is declared here.
- Fixed: `task release` writes the generated sections (`gen_docs.py`, journaled as any gen_docs write is) and checks
  them again before it packages. Before, it only checked them, so `SYNCHRONIZE.md`'s migrations table was missed by the
  0.120.0 and 0.121.0 releases (the kernel round's "release steps journaling `SYNCHRONIZE.md`").

## 0.122.0 — 2026-11-01

No layout change; nothing mechanical for a deployment (no migration note). `catalyst sync apply` recomposes
`CODE-OF-CONDUCT.md` with the `/create` bullet's new sentence.

- Added: a module may declare, per type in `module.yaml`, the one command that creates it, `created_by: /<command>`
  (REQ-000113, fw-STRUCTURE-000026, new; `MODULE-SPECIFICATION.md` §3.3, both schemas). For such a type the kernel
  composes no generic `/create <type>` part, `catalyst new <PREFIX>` refuses unless it runs with `--command
  /<command>` (which that command's procedure passes) and names the command, the grant of that command also allows the
  creation, and `catalyst spec create <type>` (and the MCP prompt, `agent run`) gives the command's procedure. A module
  that declares nothing keeps the generic part. Optional for module authors.
- Fixed: `catalyst identity status` no longer reads stored tokens as a live session (BUG-000059, fw-IDENTITY-000002).
  It adds `session` (`active`, `refreshable`, `expired`, `none`), read from the tokens' expiry without the network,
  and says "logged in, session expired — run catalyst identity login" when the access and refresh tokens have both
  expired. A writing verb still refreshes an expired access token first; when the session has lapsed, it says on
  stderr whose session lapsed and that the system account signs instead (and `hook start` says the same), instead of
  "no one is logged in".
- Fixed: generated sections are journaled when written (BUG-000060, fw-BEHAVIOR-000005). `scripts/gen_docs.py`, which
  rewrites `SYNCHRONIZE.md`'s migrations table among others, journals what it rewrites in a governed checkout (a chore,
  or `--target <ID> --tier <tier>`); twice a release commit carried such a rewrite unrecorded. `catalyst unrecorded
  --strict` fails on any unrecorded commit whatever the format, and `task check:journaled` (run first by `task
  release`) refuses a release with one.
- Fixed: a journal entry is stamped when it is written, under the journal lock, not when its request is built
  (BUG-000061, fw-STRUCTURE-000009). A process that built its request first but took the lock second wrote an earlier
  time after a later one, and concurrent entries read back out of the order they were written (the intermittent
  `test_concurrent_appends_are_serialised` failure on Windows).
- Fixed: the landing token command (`serve landing`) and a served criterion's master-key command are split by the
  platform's rules (BUG-000062, fw-IDENTITY-000013, fw-STRUCTURE-000024): on Windows a path keeps its backslashes;
  an unsplittable or empty command is refused without being run. catalyst-users 0.11.1's core is vendored for its
  `split_command` (fw-IDENTITY-000006), which a password command already used.
- Chore: the four `fw-PLUGINS` rules of catalyst's own criterion, whose plugin system went in 0.72.0, are retired in
  place.

## 0.121.0 — 2026-10-31

Exit-code change for callers of the CLI (migration 0.121.0: nothing mechanical for a deployment).

- Changed: no deployment exits `4` (REQ-000110, fw-STRUCTURE-000025, new). No `catalyst.toml` at or above the
  directory or `--project`, a criterion that is not reachable, or `--working-copy` naming no working copy exited `2`,
  the code of a usage error and of a blocking `hook stop`; `move`, `migrate` and `task` exited `1`. `2` is now a usage
  error only (argparse's and the arguments a command refuses itself) and a blocking `hook stop`. `agent run` with no
  adapter for the agent or its CLI not on `PATH` exits `1`; an unknown command stays `2`. `check` and the hooks outside
  a project still exit `0`. A caller that tested `2` for "no deployment" tests `4`.
- Added: `catalyst id next --peek` and `id next-rule --peek` print the next ID without reserving it, with a
  "(not reserved)" note (REQ-000111, rr-META-000006): `ids.json` is only read and the ID lock is not taken. `--json`
  prints `{"ids": [...], "reserved": ...}` (`spec/id-next.schema.json`). Reserving stays the default.
- Changed: `scripts/package_release.py` writes nothing into a module repository (REQ-000112, fw-STRUCTURE-000016): a
  module release is staged in this checkout's ignored `catalyst/modules/` and copied only into `--publish-dir`, the
  distribution repository, and `--push` commits and pushes that directory alone. Publishing refuses a module checkout
  that is not at its version's tag, as it did the kernel's, unless `--unreleased`; `--module <id>` packages and
  publishes only the modules named, `--no-kernel` leaves the kernel out. A release manifest's `entry` names the
  module's built UI bundle (`module.yaml`'s `entry`, else `ui/index.js`) only when the release ships it.

## 0.120.0 — 2026-10-31

Layout change: `IAM/identity.json` names its provider by its `issuer` (migration 0.120.0, mechanical: `catalyst
migrate --apply`). `Taskfile.common.yml` changes on the next `/sync-framework` (`CMD_PREFIX`).

- Added: `catalyst identity login --password` (REQ-000107, fw-IDENTITY-000002): a password login through the
  provider's password client, the password from `--password-command`, else one line of standard input, else asked
  without echo, never an argument. The identity core is catalyst-users 0.11.0, vendored (fw-IDENTITY-000006).
- Added: one login for `catalyst-users login` and `catalyst identity login` (REQ-000108): when this machine's
  catalyst-users is set up for the deployment's provider, same issuer spelling and login client, catalyst keeps its
  tokens in catalyst-users' credentials file; otherwise in its own file per provider. That file holds one login at a
  time, and a logout from either tool ends both.
- Added: `catalyst hook start`, `--quiet` included, says once when no one is logged in and who would sign the
  session's entries, the system account or nobody (REQ-000109). It reads local files only.
- Fixed: `IAM/identity.json` has one shape (BUG-000057, fw-IDENTITY-000007, fw-IDENTITY-000003). A pointer naming its
  provider by `url` and `realm`, as `init` copied it from catalyst-users' settings, is read as its issuer, `check`
  warns of it and `catalyst migrate --apply` rewrites it; `init` writes the issuer. Tokens and the snapshot are kept
  per provider as one provider is named (`canonical_issuer`: a loopback host is `localhost`, no trailing `/`), so a
  login carries across shapes and spellings; a token file kept under the old url shape is no longer read (log in
  once more). The signers ledger compares issuers the same way: one person signing in at `localhost` and at
  `127.0.0.1` keeps one line and one userid. No ledger line is rewritten.
- Fixed: with no one logged in, the system account is found when catalyst-users' settings name the same provider
  under another spelling (BUG-000058, fw-IDENTITY-000002), and reached at the pointer's spelling.
- Changed: `catalyst journal verify` names its notes by kind (merged concurrent edits, redactions); a redaction was
  counted as a merged concurrent edit.
- Added: `catalyst runtime prune` removes the runtimes under `$CATALYST_HOME/runtimes/` that no criterion in the
  home uses (REQ-000104, rr-META-000014). It keeps the versions the home's criteria carry in their `.venv`, the
  running catalyst's and the newest, and removes the rest and any half-built runtime; without `--yes` it only lists
  them and the space they take. `--json` is described by `spec/runtime-prune.schema.json`.
- Added: `catalyst view` takes several IDs and reads them in one process (REQ-000105). With `--json` it prints one
  JSON array of the single views, in the order given; without it, each view in turn. An ID that does not resolve
  fails the whole call (exit 1, naming it) with nothing on stdout. One ID prints as before.
- Added: `catalyst init` runs from the installed launcher with no catalyst checkout and no release `catalyst.pyz`
  (REQ-000106). Every `catalyst.pyz` now carries its `framework/kernel`. With no `--kernel`, `init` and
  `module install|upgrade` use the checkout's kernel, else the bundled one. `init` vendors the `catalyst.pyz` it runs
  from, including a runtime's.
- Fixed: `catalyst task` names each command the way the agent serves it (BUG-000047, rr-META-000014):
  `/catalyst:<name>`, the `catalyst mcp` server's prompt, for Claude Code, `/<name>` for other agents, through the
  Taskfile's new `CMD_PREFIX` (set it to override).
- Fixed: `catalyst agent install codex` writes a session-start hook (`catalyst hook start --quiet`) beside the Stop
  hook, both in `$CODEX_HOME/hooks.json` (else `~/.codex`) (BUG-000048, rr-META-000014). The Claude Code plugin runs
  the launcher in `$CATALYST_HOME/bin` (default `~/.catalyst/bin`).
- Fixed: `catalyst share create` (both drivers) and `criterion create|join` sign their journal entries as the
  verified identity, with `share create`'s `share` grant checked (BUG-000049, fw-IDENTITY-000002). Before, the git
  driver signed as the users file's first person, else the fixed actor `catalyst`.
- Fixed: every writing verb checks the grant of the command its change is for (BUG-000050, rr-META-000011).
  `id next|next-rule`, `approve`, `propose`, `reconcile`, `repair derived` and `landing init` checked none, and
  `rename`, `edit`, `link`, `unlink` were checked as `create`. Each now needs its own §4 command's grant when the
  deployment composes one, else the command it serves (`create`; `status` for `approve`; `share` for
  `landing init`; `reconcile` for `propose` and `reconcile`). `role_check = "warn"` still warns.
- Fixed: `catalyst criterion protect` and `catalyst hook install` wait for the user's assent: without `--yes` they
  print what they would do and exit `3` (a terminal asks) (BUG-000051, fw-BEHAVIOR-000004). `share create`'s preview
  says `catalyst.toml` is staged in the project. Before, `protect` exited `0` and `hook install` wrote into `.git/`
  unasked.
- Fixed: `catalyst hook install` writes the launcher as the hook's fallback CLI for a criterion in catalyst's home,
  not a `.criterion/bin/catalyst.pyz` it does not have; the kernel's CI installs its scratch deployments into a
  scratch catalyst home instead of `init --at` (BUG-000052, rr-META-000014).
- Fixed: `catalyst --project X serve --local` serves X (`serve`'s own `--project` no longer overwrites the global
  one), and the commands that find the project themselves refuse `--working-copy` with exit `2` instead of
  ignoring it (BUG-000053, rr-META-000014).
- Fixed: the help and `CLI.md` say what the CLI does (BUG-000054, rr-META-000002, fw-IDENTITY-000007): the real
  exit-code contract (`2` is no deployment or a usage error), `id next` reserving each number, `--as` naming only the
  verified identity, `journal append --action redact`, `init --userid` and `module upgrade --cli|--commands-dir`
  documented, the whole top-level description, the home layout instead of the `.catalyst` pointer and submodule
  model. `catalyst where` exits `2` without a project, as `open`. `user …` and `role …` take anything and refuse,
  pointing to catalyst-users; their options, the code behind them and `spec/user|role.schema.json` are gone.
- Fixed: `catalyst init` fills the criterion's runtime under the vendored CLI's own label, as `open` does, so one
  build no longer fills two runtimes (BUG-000055, rr-META-000014).
- Fixed: `catalyst init` journals the install before its first commit: the entry is committed with the criterion
  and every installed file is recorded as new (BUG-000056, rr-META-000012). Before, the journal was left untracked
  and each file was recorded with before == after.
- Chores: CI's second-module fixture at its current release; `.standards/` at v0.1.2; `task lint`, `format` and
  `typecheck` stop with a message when the standards checkout is missing; `docs/adr` statuses follow the
  criterion's decisions, `PARKING.md` marked historical, the roadmap's R6 row and the feature register re-derived,
  `beta/TRIAL.md` on the current verbs; `ARTIFACT-LAYOUT.md` shows a deployed module's tree.

## 0.119.2 — 2026-10-30

No layout change.

- Fixed: `catalyst share push` never reports "nothing to publish" while the criterion holds changes (BUG-000046,
  rr-META-000013). When git cannot read the criterion, the push fails and names git's error; when a push commits
  nothing yet changes are left uncommitted, it fails and names them. Before, both printed "nothing to publish: the
  criterion matches its shared copy" and exited 0, leaving the work unshared.

## 0.119.1 — 2026-10-30

No layout change.

- Fixed: `catalyst journal adopt` signs as the verified identity, as every writing verb does (BUG-000044,
  fw-IDENTITY-000002): `--as` names only that identity, and with no verified identity nothing is adopted. The commit's
  git author is kept in the entry as `commit_author`, for information. Before, the actor was `--as` taken as given, else
  the git author, which git takes from the committer's own configuration, so an adopted change could be recorded under
  anyone's name.

## 0.119.0 — 2026-10-30

No layout change.

- Added: `catalyst unlink <ID> <field> <ID>...` stops citing IDs in a reference field and drops the back-references
  `catalyst link` wrote, journaled (REQ-000103). A required field keeps at least one ID (`link` its replacement
  first); a derived field is changed where it is cited from. Before, a citation could be added but not removed.

## 0.118.1 — 2026-10-29

No layout change.

- Fixed: `catalyst journal adopt` records as history only (`superseded`) a commit whose result the journal already went
  through and HEAD no longer holds, such as the creation of a file whose deletion was adopted first (BUG-000045). Before,
  it joined the file's chain, and the deletion's entry sorted after it, with a `time-order` warning on every later
  entry.

## 0.118.0 — 2026-10-29

No layout change; the criterion may gain `modules/declined.json`.

- Added: `catalyst migrate --decline TYPE` records that you do not want a module type's new template (REQ-000102).
  `migrate` stops offering that template and offers the module's next, different one again. `--template all` skips a
  declined template; naming its type or name in `migrate --apply --template` adds it and clears the decline.

## 0.117.3 — 2026-10-27

No layout change; `modules/modules.json` gains an optional field.

- Fixed: `catalyst migrate --since` lists the judgment steps of a module's migrations that a module move since then
  crossed, whatever kernel version they are keyed to (BUG-000043). The criterion's `modules/modules.json` keeps each
  module's `history`, every version move `{from, to, date, kernel}`, appended by `sync apply`, never rewritten.

## 0.117.2 — 2026-10-26

No layout change.

- Fixed: `catalyst sync plan` and `sync apply` list a module's migrations by the module releases the sync crosses: a
  migration naming its release ("Module `3.3.0`.") is due when the module moves past it, however little the kernel
  moves; one naming none keeps the kernel range (BUG-000042). A module upgrade (3.2.0 -> 3.4.1) with a small kernel
  move no longer skips the judgment steps of the module's own migrations.

## 0.117.1 — 2026-10-26

No layout change. Found re-running the beta quickstart, which is rewritten for the current kernel.

- Fixed: `catalyst init` signs as whoever the identity provider verifies (the logged-in person, else this machine's
  system account) unless `--user` or `--git-username` names someone: a `git config user.name` that differs from the
  provider's name no longer refuses the install (BUG-000040). The deployment records the verified identity, and a
  name the system account is not is refused saying so, not "not logged in".
- Fixed: `catalyst init` installs the `catalyst` command (`$CATALYST_HOME/bin/catalyst`) when it fills the
  criterion's runtime, as `catalyst runtime install` does (BUG-000041).
- Fixed: the commit-msg hook runs the criterion's own CLI, found through `catalyst.toml`, when no launcher is
  installed, and says the message went unchecked when it finds none, instead of letting every commit through
  silently (BUG-000039). A hook installed before keeps the old script until `catalyst hook install` rewrites it.
- Changed: `beta/QUICKSTART.md` sets up an identity provider first (catalyst-users and a throwaway Keycloak, in a
  sandboxed catalyst home), installs into catalyst's home, and creates the bug with `catalyst new`; run end to end.

## 0.117.0 — 2026-10-26

No layout change; a served criterion's database gains two tables, made on start.

- Added: the server lands what it accepted (`fw-STRUCTURE-000024`, REQ-000101, design 33 phase 2). `catalyst serve`
  holds every batch it accepts and, once connected (`serve landing connect <repository> [--forge github|git]
  [--token-command CMD] --yes`), lands it in the criterion's repository as the landing policy says: one commit on a
  topic branch per group (`change`, `session` once its signer is idle, `window`), author the server, a
  `Signed-off-by` per signer, pushed with the server's credential, and a pull request. It merges only under `review:
  none` and `merge: auto` once the check passes (GitHub's check runs, or `catalyst check` on the merge result with the
  `git` forge); otherwise the landing waits for review or an admin. It takes in what lands on the shared branch
  otherwise, and a file changed there since a batch stops its landing as a conflict, for a human (`serve landing
  list`, `retry`). `serve landing tick` runs it once; the server runs it every minute.
- Changed: INV-18 says a served criterion's non-admins land their changes through its server.

## 0.116.1 — 2026-10-26

No layout change.

- Fixed: `catalyst view` shows an item kept as a row of a table (a `naming: free-form` type, such as a roadmap's
  rows), which `catalyst list all` names but `view` refused as "no artifact or rule" (BUG-000037): its table's file
  and line, the row as written, its cells by column, its title and status, and its journal, marked `"row": true` as
  `graph` marks it. A short ID finds it. `list` gives each row its file and line. `spec/view.schema.json` and
  `spec/list.schema.json` describe them.
- Fixed: `scripts/package_release.py --publish-dir` (`task release:publish`) publishes only a tagged release, from a
  checkout at its tag: a kernel whose version has no tag, or a checkout past it, is refused, unless `--unreleased`
  says so (BUG-000038).

## 0.116.0 — 2026-10-25

A new optional journal field, no layout change; migration `0.116.0/landing.md` asks one judgment step.

- Added: every journal entry says how its change was made, `via` (`fw-STRUCTURE-000022`, REQ-000099, design 33):
  `agent` in an agent's session (`catalyst mcp` and `catalyst agent run` set `CATALYST_VIA=agent`; `AI_AGENT`,
  `CLAUDECODE`, `GEMINI_CLI`), `person` otherwise, `server` on a server's own entries. `CATALYST_VIA` says it
  outright. Earlier entries are not rewritten.
- Added: a criterion declares how its changes land, `IAM/landing.json` (`fw-STRUCTURE-000023`), with its schema and
  four kernel policies (`standard`, `open`, `reviewed`, `host`); without the file, `standard`. `catalyst landing
  init` (an admin's) writes one, journaled as the Admin's assent to every landing it allows; `catalyst landing show`
  says which applies; `catalyst check` validates it. Nothing lands through it yet (design 33's phase 2).
- Changed: onboarding's step 6 is people, roles and landing, worked together.

## 0.115.0 — 2026-10-25

No layout change.

- Added: project membership on the server (design 32, `fw-IDENTITY-000012`, `fw-IDENTITY-000013`, REQ-000097). A
  `catalyst serve` keeps a membership ledger per criterion in its database, never in the criterion: each entry
  encrypted, chained and signed. Once it is open (`serve members open`, the Admin adopting the provider's current
  members), the server fails closed: only the identity provider's tokens, and only the criterion's admins and the
  people the provider and the ledger both name. `catalyst members list|add|remove|adopt` changes members through the
  server, admins only; a criterion shared without a server has admins only.
- Added: once a day the server writes the ledger's head into `IAM/membership.fingerprints.jsonl`, journaled by its
  own batch; `serve members check` verifies the chain, the signatures, the fingerprints and the provider's drift.
- Added: `serve key init|escrow|recover`: the master key in the host's keychain or a key-management service, its
  break-glass copy split among admins, recovery recorded and the key replaced. The cryptography is pycryptodome's,
  on the server's host only; the CLI stays standard-library only.
- Changed: catalyst-users 0.7.0 vendored (a criterion's members, its `id-DIR-000006`).

## 0.114.0 — 2026-10-25

No layout change.

- Added: `catalyst edit <ID> --field NAME=VALUE --section HEADING=TEXT` changes an entity's plain fields and sections
  (design 31 phase 3, `fw-STRUCTURE-000021`, REQ-000095). No one edits its `ID`, `Name`, `Filename`, `Signed-off-by`,
  `Status` or a derived field; references stay `link`'s. An admin's edit is made; anyone else edits only an entity of
  theirs, directly when it is linked to nothing, else as a proposal an admin decides. `--preview` and `--forewarned`
  apply; `spec/change.schema.json` gains the optional `proposal`.

## 0.113.0 — 2026-10-25

No layout change.

- Added: `catalyst new` checks who may create which type (design 31 phase 2, `fw-STRUCTURE-000020`, REQ-000094): an
  admin (`cmd:*`, or the `Admin` role) creates any type; anyone else creates only a module's type the module leaves
  open (`contributors_create` in `module.yaml`, true by default), with a `cmd:create` or `create:<TYPE>` grant.
  `role_check = "warn"` warns instead.

## 0.112.0 — 2026-10-25

No layout change.

- Added: every writing verb takes `--preview` (`catalyst try` of the same change) and `--forewarned` (tried first,
  made anyway, the `check` findings it adds recorded in its journal entry) (design 31 phase 1, `fw-STRUCTURE-000019`,
  REQ-000093).

## 0.111.0 — 2026-10-25

No layout change.

- Changed: catalyst-users 0.6.0 vendored. The system account's settings and the logged-in person's credentials live
  in `users/` in catalyst's home (`~/.catalyst/users`, or `$CATALYST_HOME/users`), so moving catalyst's home moves
  them too. A `~/.catalyst-users` made before is moved there once, the first time it is used, with a link left in its
  place so a deployment still on an earlier kernel keeps signing (REQ-000092, `fw-IDENTITY-000002`).

## 0.110.1 — 2026-10-25

No layout change.

- Fixed: `catalyst module upgrade` (or `sync`) run from a deployment's own CLI with `--kernel` a catalyst checkout
  crashed building the CLI (`No module named 'package_release'`); the checkout now builds it in a subprocess
  (BUG-000036).

## 0.110.0 — 2026-10-24

No layout change.

- Fixed: a module's allowed enum value that reads as empty (`none`, `n/a`, `-`, in any case) is a value: `check` no
  longer reports a required field holding it missing, a `nonempty` guard or an `is set` condition sees it, and its
  index shows it. A type's allowed values are kept as text when loaded (YAML read `None` as a null) (BUG-000035).

## 0.109.0 — 2026-10-24

Migration `0.109.0`: `catalyst migrate --apply` adds the kernel's `Criterion Admin` to a deployment's roles template.

- Added: `catalyst serve --criterion <name>` names the criterion a server's database serves, once (another name is
  refused; `GET head` reports it). A push's signer who administers it holds every grant and reconciliation `full`
  there; the operator names it, never a push (`fw-IDENTITY-000005`, REQ-000090).
- Added: the kernel's roles template shows `Criterion Admin` (`scope: criterion`; it grants nothing by itself), and
  `catalyst migrate --apply` adds it to a deployment's roles template as its next version, once: a team that removes
  it keeps it removed (REQ-000091).

## 0.108.0 — 2026-10-24

No layout change.

- Added: a criterion's admins (`fw-IDENTITY-000011`). catalyst-users 0.5.0, now vendored, reports the criteria a
  person administers as a `criterion-admin` (`administers`). In the deployment whose `project_name` that list names,
  they hold every grant and reconciliation level `full`; elsewhere, administering a criterion grants nothing, and the
  scope is never read from a grant. `catalyst identity whoami` shows `administers` (REQ-000089).

## 0.107.0 — 2026-10-24

No layout change; `/sync-framework` brings the deployed `INVARIANTS.md` and `MODULE-SPECIFICATION.md` up to date.

- Added: modules compose (INV-30, law L9, `fw-STRUCTURE-000018`). Every module works as a deployment's only module
  and beside any other the composition rules admit, in either install order, and never requires, names or assumes
  another. INV-30 now reads "The kernel is module-agnostic, and modules compose"; L9 reads "The kernel knows no
  module; no module knows another module or an agent." CI installs the second production module alone, beside
  another module and with another beside it (REQ-000088).
- Fixed: a module whose own repository is a catalyst project shipped its `catalyst.toml` (or a legacy pointer) in
  its release, and every criterion installing it got a copy; neither ships now (BUG-000034).

## 0.106.1 — 2026-10-24

No layout change. A deployment migrated with 0.106.0: `catalyst migrate --apply` corrects its roles template.

- Fixed: migration 0.106.0 kept a deployment's roles under ids slugged from their names, so the provider's roles were
  not recognised (`Admin` under `admin`, the provider's being `catalyst-admin`). A kept role now takes the kernel
  roles template's id for its name, else its own; a deployment already migrated gets its roles template again with
  the kernel's ids, as a new version (BUG-000031).
- Fixed: reading several journal shards, an entry recording a file unchanged (as `catalyst init` records the files it
  finds) was overtaken by a source producing the same content later, so a moved deployment's journal read out of time
  order (`time-order` warnings); an entry changing a file twice waited on its own first change (BUG-000032).

## 0.106.0 — 2026-10-23

A layout change, with a migration (`migrations/0.106.0/users-outside-catalyst.md`) that has judgment steps.

- Changed: people are catalyst-users' (design 29, REQ-000087). A criterion holds no user or role registry:
  `IAM/identity.json` points at its catalyst-users configuration, and `catalyst check` reports a missing or broken
  one. `catalyst identity configure --issuer <url>` writes it; `catalyst init` without `--identity-issuer` points at
  the provider this machine's catalyst-users is set up for. The `local` mode, `catalyst.toml`'s `identity_*` keys and
  `provider_role` go.
- Changed: the signer is the identity catalyst-users verifies at each signature; with no one logged in, this
  machine's system account signs, when its settings point at the same provider, and says so. Each identity's first
  signature appends its line to the signers ledger.
- Changed: what someone may do is their grants from the provider (`cmd:<command>`, `cmd:*`, `reconcile:<level>`),
  never a role's name; `catalyst user …` and `catalyst role …` refuse and say to use catalyst-users. The users, roles
  and a new groups template only shape how people are shown.
- Added: the logged-in identity is kept per machine as a read-only snapshot with a hash of its content; an edited
  one is discarded.
- Added: `catalyst identity link <retired user>`: a person who signed before keeps their userid, once, only for
  themselves.
- Changed: the vendored identity code is `cantica-tech/catalyst-users` 0.4.1 (the provider registry, setup's
  settings, the system account).
- Changed: `spec/identity-whoami.schema.json` carries groups, grants and the reconciliation level;
  `spec/identity-status.schema.json` drops `client`.
- Fixed: reading several journal shards, an entry that only creates files keeps its place in time instead of
  overtaking an earlier entry that waits on its own shard's chain, which reported every later entry out of time
  order (BUG-000030).
- Fixed: `catalyst spec <command>` keeps a procedure's numbered or bulleted list, code block or indented text with that
  procedure even when its first line names another command; such a list was printed under the command it named, and
  the procedure it belonged to came out with no steps (BUG-000029).

## 0.105.1 — 2026-10-23

No layout change, no migration.

- Changed: the vendored identity code is `cantica-tech/catalyst-users` 0.1.1 (`Tokens.from_dict` typed, no behaviour
  change), so pyright reports nothing in it.

## 0.105.0 — 2026-10-23

Identity providers (REQ-000086, design 28, ADR-000048). A migration: `migrations/0.105.0/identity-providers.md`.

- Added: `catalyst.toml` `identity`: `local` (the default, unchanged) or `oidc` with `identity_issuer` and
  `identity_client`, set by `catalyst identity configure`. With a provider, the deployment's people are its accounts.
- Added: `catalyst identity login` (the device flow), `logout`, `whoami`, `status`; tokens owner-only in catalyst's
  home. Every writing verb signs as the verified, logged-in identity; `--as` names only it; with no verified identity
  nothing is signed, and the read verbs still work. `catalyst user …` refuses with a provider.
- Added: the signers ledger `IAM/signers.jsonl`: an identity's first signature appends its userid, issuer, subject and
  a name snapshot, journaled; never edited (`check` reports a changed or removed line); merged by union in a shared
  criterion. Its userids are registered (INV-26).
- Added: a role's `provider_role` (`catalyst role add|modify --provider-role`): a provider's signer holds the roles its
  provider gives it; an approval records them and the gate counts it with them; `check` warns of an unmapped role.
- Added: `catalyst serve --identity-issuer` also accepts the provider's access tokens by introspection; a push is
  signed by the ledger line of the token's identity and may add ledger lines for its own identity only. An `oidc`
  deployment's client sends its provider token.
- Added: the OIDC code is the standard-library core of `cantica-tech/catalyst-users` 0.1.0, vendored under
  `scripts/catalyst/identity/` with its hashes checked (`scripts/vendor_identity.py`).

## 0.104.1 — 2026-10-22

No layout change, no migration.

- Changed: the second production module's CI fixture moves to its next release, which uses workflow governance (its
  guards hold field conditions, and its sources fall due); the kernel names neither.

## 0.104.0 — 2026-10-22

Workflow governance (REQ-000084). A migration: `migrations/0.104.0/workflow-governance.md`.

- Added: conditions on an entity's fields, one line each (`Classification at least Confidential`, `Kind in Project,
  Reflective`, `Owner is set`). A module's guard `holds: <condition>` must hold to enter its state; a gate's `when`
  makes it apply only where one holds; `check` refuses one naming an unknown field or value.
- Added: a type's `due` (`Due`, or `Checked + 30 days`): an open entity past it is listed by `catalyst inbox` as
  `overdue`, with the role it escalates to, and `catalyst check` warns.
- Added: a `WORKFLOW-` that `Governs` a type and is `Active` is enforced: its `## Transitions` table (`From`, `To`,
  `Role`, `When`) is the moves the type may make; `status set` refuses any other, by a role it does not name or under
  a condition that fails, and `--force` does not pass it. `catalyst view` lists its moves; `check` reports two
  governing one type and anything a workflow names wrongly. The workflow template gains `Governs`, `Escalates to` and
  Transitions (a new template version, which `catalyst migrate --apply` adds).
- Fixed: `catalyst migrate` left out the judgment steps of a migration starting before the deployment's previous
  kernel (BUG-000028).

## 0.103.1 — 2026-10-22

No layout change, no migration.

- Changed: the second production module is catalogued and checked out in CI under its new id and repository, at its
  next release; the kernel names neither.

## 0.103.0 — 2026-10-22

The second production module changes. No layout change, no migration.

- Changed: the catalogue of production modules (`framework/modules/catalog.md`) names a new second module, which
  catalyst's CI installs at its release tag and drives end to end (`tests/test_second_module.py`); the previous second
  module leaves the catalogue for now, its repository and release kept. The kernel names neither.

## 0.102.1 — 2026-10-20

A fix and a wording change. No layout change, no migration.

- Fixed: `spec/try.schema.json` typed `try`'s `impact` only as an object; it now carries the impact schema, kept equal
  to `spec/impact.schema.json` by a test (BUG-000027).
- Changed: the messages for a legacy deployment (`open`, `unrecorded`, `runtime`, `move --name`, sharing through a
  server) point to `catalyst migrate --apply`, which moves it to the home store and catches it up in one step.

## 0.102.0 — 2026-10-20

`catalyst migrate` (R3.4, built on the owner's decision). No layout change, no migration.

- Added: `catalyst migrate` lists what a deployment is behind on and changes nothing: a legacy layout; each templates
  folder that does not hold the template the kernel or its module ships today; and the judgment steps of the
  migrations since the previous sync (or `--since <version>`), each with its qualifier and its migration.
- Added: `catalyst migrate --apply` moves a legacy layout to the home store (as `move --to-home`) and adds the
  kernel's templates as next versions, with catalog rows, journaled; a module's templates, which its migrations call
  optional, only with `--template <type>` or `all`. A template already held, even copied raw, is never added again,
  and judgment steps are never taken. `--json` prints what `spec/migrate.schema.json` describes.

## 0.101.2 — 2026-10-20

A fix. No layout change, no migration.

- Fixed: `spec/analysis.schema.json` named a reconciled finding's fields only in prose; it now describes each field of
  the findings format (title, statement, evidence, sources, verification, …), all optional (BUG-000026).

## 0.101.1 — 2026-10-20

A fix. No layout change, no migration.

- Fixed: `spec/approvals.schema.json` described a gate's `covers` only as an object; it now gives the two shapes
  `IAM/gates.json` allows, so a malformed one is refused. `spec/analysis.schema.json` names a dropped finding's
  `source` and `reason` (BUG-000025).

## 0.101.0 — 2026-10-20

Every `--json` command described (R4.4 phase 2 completed). No layout change, no migration.

- Added: a schema in `spec/` for each of the 20 `--json` commands that had none: `unrecorded`,
  `journal append|adopt|redact`, `repair derived`, `approve`, `sync plan|apply`, `module list|install|upgrade|verify`,
  `where`, `agent status`, `runtime status`, `workspace status`, `propose`, `open`, `share info|push`. Each command's
  test checks its real output against its schema. All 56 `--json` commands are now described, and the ratchet that
  listed the gaps is empty: a new `--json` command ships with its schema.
- Fixed: `catalyst share push --json` printed a plain sentence when there was nothing to publish; it now prints the
  push result with `commits` 0 (BUG-000024).

## 0.100.1 — 2026-10-20

A fix. No layout change, no migration.

- Fixed: `catalyst serve` refused some writes (a read-only server's `POST /push` and `/have`, a missing endpoint)
  before reading the request's body; on Windows the client then saw a connection abort instead of the refusal. The
  body is now read first, up to the size limit (BUG-000023).

## 0.100.0 — 2026-10-20

The kernel's reference generated from the code, phases 4 and 5 (D7, R4.4 done). No layout change, no migration.

- `SYNCHRONIZE.md`'s migrations are a table generated from `migrations/migrations.md`: the hand-written list stopped
  at 0.51.x and missed six later migrations (REQ-000080).
- `gen_docs.py --check` fails when `INVARIANTS.md`'s "enforced by" names a command the CLI lacks or a script that does
  not exist, or when the code cites an invariant `INVARIANTS.md` does not define.

## 0.99.0 — 2026-10-20

The kernel's reference generated from the code, phase 3 (D7, R4.4). No layout change, no migration.

- `FORMAT.md`'s `catalyst.toml` table is generated from one registry of the project file's keys in the code, which adds
  the two it lacked (`workspace`, `role_check`); `gen_docs.py --check` fails when the code reads a key it does not list
  (REQ-000079).
- The module manifest schema describes module format 3 (it refused every format-3 module before), and
  `MODULE-SPECIFICATION.md`'s manifest, type, field and workflow tables are generated from the kernel's schemas.

## 0.98.0 — 2026-10-20

The kernel's reference generated from the code, phase 2 (D7, R4.4). No layout change, no migration.

- `CLI.md` gains a "Machine-readable output" section: each `--json` command and the schema in `spec/` describing what
  it prints, generated from `spec/README.md` and the parser (REQ-000078).
- New schemas for the writing verbs (`new`, `rename`, `restore`, `status set`, `link`), the user and role verbs,
  `freeze`/`unfreeze` and `definition migrate`: 36 of the 56 `--json` commands are described.
- `gen_docs.py --check` fails when a new `--json` command has no schema; the list of those still without one may only
  shrink.

## 0.97.0 — 2026-10-19

The kernel's reference generated from the code, phase 1 (owner decision D7, R4.4). No layout change, no migration.

- `CLI.md` gains an "Options reference": every command's arguments and options with their help, choices and
  defaults, generated from the CLI's parser (REQ-000077).
- Every argument has help text now (105 had none), so `catalyst <command> --help` says what each is.
- `scripts/gen_docs.py --check` fails when `CLI.md`'s prose names an option no command has.

## 0.96.0 — 2026-10-19

A status line after each command. No layout change, no migration.

- On an interactive terminal, a command ends with one line on stderr: `catalyst · <project> · checked 14:08 · 0
  error(s), 3 warning(s)`, the last `catalyst check`'s result as `check` now records it in the criterion's git
  directory. It never runs a check, never reaches a pipe, never appears with `--json` or after `check`, `hook`,
  `mcp`, `serve`, `init`, `agent` or `spec`; `CATALYST_FOOTER=0` turns it off (REQ-000076).

## 0.95.0 — 2026-10-19

The last payloads described, and format 1.0 readable. No layout change, no migration.

- `spec/validate.schema.json`, `spec/journal-verify.schema.json` and `spec/report.schema.json` describe what
  `validate --json`, `journal verify --json` and `report --json` print (R5.1, REQ-000074): every machine-readable
  output now has a schema.
- `check` reads format `1.0` ahead of the release (REQ-000075): a deployment that declares it gets the release's
  strictness, with unrecorded changes as errors and legacy deployments read-only. `init` still writes `1.0-rc`.

## 0.94.0 — 2026-10-19

The deprecation window for 0.x deployments (R3.4, R7). No layout change, no migration.

- `catalyst check` warns about a deployment still on a legacy `<name>.catalyst` pointer, or with its criterion outside
  catalyst's home, and names `catalyst move --to-home`.
- Once a project declares a release format (`1.0`), every writing verb refuses on such a deployment: read-only, as
  decided for one minor version after 1.0. Under `1.0-rc` nothing changes but the warning.
- The kernel's CI installs a second published module and drives it end to end (R7, HK-000005).
- Fixed: `catalyst new` left an optional field's template hint in place, which `check` warned about; it is written
  empty (BUG-000022).

## 0.93.0 — 2026-10-19

Roles grant commands (owner decision D5, R4.6). No layout change; a migration with judgment steps
(`framework/kernel/migrations/0.93.0/roles-grant-commands.md`).

- A writing verb refuses a signer none of whose roles grants the command its change is for: a role's `actions`
  entries that start with `/` are grants, `*` grants everything, and so does the `Admin` role. A tier named as the
  command and a command the deployment does not have are not checked. The refusal names the command that would grant
  it.
- `--as` refuses a deactivated user.
- `catalyst.toml` `role_check = "warn"` turns a refusal into a warning.
- The kernel's roles template gives each role the commands its description means. INV-16, `rr-META-011`,
  `ACCESS-CONTROL.md`, `FORMAT.md` and the README say roles are enforced.

## 0.92.0 — 2026-10-19

A workspace member inherits the workspace's roles. No layout change, no migration.

- Fixed: a member of a VS Code workspace did not inherit the workspace criterion's roles. The roles list, the gates'
  role check and the reconciliation level read only the member's own; they now read the member's roles, then the
  workspace's whose names the member does not use (BUG-000021, R3.1b audit).
- Fixed: proposing a change to a rule inherited from the workspace crashed; it is refused, read-only in the member.

## 0.91.0 — 2026-10-19

Status changes in one step, intents that say why, and declared transitions enforced. No layout change, no migration.

- `catalyst status set <ID> <state> --through` reaches a state the type's declared transitions reach only through
  other states: the shortest path, each state's gates and guards checked, nothing written on a refusal, one journal
  entry naming the path. It does not go with `--force` (R4.8).
- `journal append` and every writing verb warn when an `--intent` has fewer than three words once IDs are left out
  ("work starts", "R4.8"); the change is still made (R4.8).
- Fixed: a type's `workflow.transitions` were never read, so `status set` allowed any move and `graph` showed none
  (BUG-000019). A module that declares transitions now gets the checks it asks for.
- Fixed: `catalyst new` and `catalyst link` refused a reference to an entity stored as a table row, such as a
  roadmap's `RM-` item cited by a feature (BUG-000020).

## 0.90.0 — 2026-10-18

The share status served. No layout change, no migration.

- `catalyst serve --local` answers `GET /v1/share` (`?fetch=1` asks the shared copy first): what
  `catalyst share status --json` prints, its location without credentials (`spec/share-status.schema.json`). A
  shared server refuses it.

## 0.89.0 — 2026-10-18

The three first-class agents run commands (decision B2), and changes name their tier. No layout change, no migration.

- `catalyst agent run` runs GitHub Copilot (`copilot -p`) and Gemini CLI (`gemini -p`) beside Claude Code: what they
  print is passed on as text, the run `ok` when the agent exits 0. They report no tool calls, usage or cost; their
  `end` event says `measured: false` (`spec/run-event.schema.json`).
- The writing verbs (`new`, `status set`, `link`, `rename`, `restore`) record, when given no `--tier`, the tier
  their artifact's type opens, when exactly one tier names that type (R4.8: 27% of entries had no tier).

## 0.88.0 — 2026-10-18

Journal hygiene (R4.8) and the definitions served. No layout change, no migration.

- `catalyst journal append` warns when `--command` is none of the deployment's commands (`CODE-OF-CONDUCT.md` §4
  and its aliases), a `catalyst <verb>` or a tier's name; the entry is still written.
- `catalyst definition list [--json]` and `GET /v1/definitions`: each deployed definition's slug, version and
  description (`spec/definitions.schema.json`), for a client to show what a type is without reading the criterion.

## 0.87.0 — 2026-10-18

The audit pack and a README badge. No layout change, no migration.

- `catalyst audit [--json] [--html <file>]`: what the deployment runs, the record's integrity (journal, `check`,
  gated rules lacking approvals), who signed, and each rule with everything that rests on it, transitively; as data
  (`spec/audit.schema.json`), in brief, or as a self-contained page printable to a PDF.
- `catalyst serve --local`: `GET /v1/audit`.
- `catalyst badge [--metric check|chain] [--out <file>]`: a README badge, an SVG of `check`'s result or of the rules
  something rests on, for CI to publish.
- Fixed: `catalyst serve` could hang at startup while DNS did not answer: it no longer looks its own address up.
- Rule storage (decision B7): a rule is a heading in a rule document or its own file, both checked alike; a file named
  as a rule that also holds a rule heading is `check`'s `rule-file-heading` error.
- `check` warns when a `user` or `user-list` field names someone who is not a registered user (`unknown-user`).
- `catalyst new` fills an optional `user` or `date` field only when it is given (a required one still defaults to the
  signer and today): an item is not assigned to whoever creates it.
- `catalyst serve --allow-origin <origin>` and `catalyst.toml`'s `embed_origins` (decision B8): pages of those origins
  read through `serve`, each with its reader's token; they write nothing, and no origin is allowed unless named.

## 0.86.0 — 2026-10-18

Modules as data, for a Studio to administer them. No layout change, no migration.

- `catalyst module available <id> [--json]`: the version tags at the module's recorded repository, newest first,
  each marked installed or newer (`spec/module-releases.schema.json`; the network).
- `catalyst serve --local`: `GET /v1/modules` (`module list --json`), `GET /v1/modules/<id>/available`, and
  `GET /v1/modules/<id>/plan?to=<tag>`, the plan of upgrading to one of those releases (`module upgrade --plan
  --json`; never another source). A shared server has none of them.
- `GET /v1/head` (local mode) also gives the project's name, `project`.

## 0.85.0 — 2026-10-18

An analysis as data, for a workspace to read and triage, and two fixes. No layout change, no migration.

- `catalyst analysis status <id> --json`: the full report of one analysis — its summary (phase, mode, passes, scope,
  code state, findings decided, accepted and rejected), what each pass recorded, the diff's counts, each reconciled
  finding with its decision, and what keeps it from its phase (`spec/analysis.schema.json`).
- `catalyst analysis list [--json]`: every analysis in brief, newest first (`spec/analyses.schema.json`).
- `catalyst serve`: `GET /v1/analyses` and `GET /v1/analyses/<id>`, as the verbs print them.
- Fixed: `catalyst check` rejected a rule kept in its own file (`FORMAT.md` §5.2), asking it for a rule document's
  `## Contents` and `## Linked Artifacts` headings.
- Fixed: `catalyst journal adopt` recorded the git author's name as the actor instead of the registered user's
  `git_username`, and did not ask an adopted fix or feature to name its artifact. Past entries stay as written.

## 0.84.0 — 2026-10-18

Configurable four-eyes analysis (decision B5). Migration: `framework/kernel/migrations/0.84.0/single-pass-analysis.md`.

- `catalyst analysis start --passes 1|2` chooses the number of independent passes of one analysis, and
  `catalyst.toml`'s optional `analysis_passes` the deployment's default; without either, two, as before.
- A single-pass analysis is recorded as such (`Passes`, `inventory.json`'s `passes`), refuses pass B, and every
  finding it keeps says how it was verified against the code; the user still decides each one.
- An analysis started before 0.84.0 is read as two-pass. `/run-analysis` takes `--passes 1|2`; the analysis template
  gains `Passes`.

## 0.83.0 — 2026-10-18

Rule strength (decision S): a rule says how hard it binds. Migration: `framework/kernel/migrations/0.83.0/rule-strength.md`.

- A rule states `must`, `should` or `may` on a `**Strength**` line of its text (`FORMAT.md` §5.2); one that states
  none is `must`, so no existing rule changes.
- `catalyst check` reports any other value as `rule-strength` (an error).
- `catalyst view`, `list rule` and `graph` give each rule its `strength` (`spec/view.schema.json`,
  `spec/list.schema.json`, `spec/graph.schema.json`).
- A breach is reported by the rule's strength: a violation for `must`, a warning for `should`, a note for `may`
  (`Rules-of-Rules.md` §5, `/check-rules`, `ANALYSIS-PLAYBOOK.md` step 5).
- The rule template gains the `**Strength**` line.
- `catalyst sync apply` scaffolds the folder of a type a module adds — its templates, their catalog and its index,
  as `init` does — so `catalyst new` works on it at once; until now a new type arrived with its definition only.

## 0.82.0 — 2026-10-17

Impact simulation (decision T, design 27): try a change before making it. No layout change, no migration.

- `catalyst try [--json] [--keep] <verb> <its arguments…>` makes one of catalyst's writing verbs (`status`, `new`,
  `link`, `rename`, `restore`, `approve`, `reconcile`, `propose`) on a scratch copy of the criterion — a
  `git clone --shared` under `$CATALYST_HOME/scratch/` with the criterion's current files over it — and reports
  what it would do: the files it writes, the `check` findings it adds and clears, the `impact` of the entity it
  touches and the approvals it would leave waiting. A refused change is the answer, said as the verb says it.
  Nothing in the criterion or the project changes; the copy is removed (kept with `--keep`).
- `catalyst try --proposal <case> --as <user>` tries accepting a proposal (0.81.0).
- The report is described by `spec/try.schema.json`.

## 0.81.0 — 2026-10-17

Proposals (decision P, design 26): a change offered for review before it lands. Migration
`0.81.0/proposals.md`: the reconciliation template gains the `proposal` trigger (a new template version, a judgment
step); nothing is converted.

- `catalyst propose <ID> --from <file>` opens a reconciliation case with `Trigger: proposal`: its entity, the
  entity's file as it is (`Baseline`, the base) and the proposed content, kept beside the case as
  `reconciliations/<RECON-id>.proposed`. The entity is untouched. A rule is proposed as its rule document.
- `catalyst reconcile <case> accept` on a proposal writes the proposed content to the entity, journaled by the
  acceptor with `proposal` and `proposed_by`. It is refused when the entity has changed since (revise it with
  `reconcile <case> propose --from <file>`, which re-bases it), for the proposed version's own author, and for a
  move into a gated state until the proposed version has the gate's approvals. `accept-with-edits --from <file>`
  writes the acceptor's content; the author may `close` an open proposal.
- `catalyst approve <case> --gate <gate>` approves the proposed version; once it lands those approvals count, with
  the proposer as the version's author, so a gated rule can land already approved.
- `catalyst inbox` has a sixth kind, `proposal`, listed apart from the disputes; `catalyst view <case>` gives the
  proposal with both contents; `catalyst check` reports an open proposal whose proposed file is missing or changed
  outside catalyst. `Rules-of-Rules.md` §16 says what a proposal is.

## 0.80.0 — 2026-10-17

Approval gates enforced (decision G, design 25, steps A3 and A4). A deployment without `IAM/gates.json` sees no change. No layout change, no migration.

- `catalyst status set` refuses to move an entity into a gated state until
  the gate's approvals for its current version are recorded, naming how
  many are missing and from which role. `--force` passes the module's
  guards, never a gate: a gate that must be passed is removed in
  `IAM/gates.json`, a journaled change. `catalyst new` refuses an initial
  status a gate covers, and `catalyst restore` a version that enters a
  gated state without its approvals. A malformed `IAM/gates.json` refuses
  every move until it is fixed.
- `catalyst check` reports one error (`gates unapproved`) per rule of a
  gated domain whose current text lacks its approvals.
- `catalyst inbox` has a fifth kind, `approval`: each gated rule whose text
  lacks its approvals, and each open entity one move away from a gated
  state that lacks them, settled by `catalyst approve`
  (`spec/inbox.schema.json`). `catalyst serve` answers
  `GET approvals/<id>` like `catalyst approvals <id> --json`.
- `Rules-of-Rules.md` §11 (`rr-META-011`): roles are advisory except
  reconciliation and approval gates; `ACCESS-CONTROL.md`, `INVARIANTS.md`
  INV-16 and `FORMAT.md` say the same.

## 0.79.0 — released with 0.80.0

Approval gates, opt-in (decision G, design 25, steps A1 and A2): declared and checked, approvals recorded and counted. Nothing is enforced yet; that comes with A3. No layout change, no migration.

- `IAM/gates.json` declares a deployment's approval gates; without it there
  is no gate. A gate covers the rules of one domain or an entity type
  entering one state, and asks for a number of approvals from one role.
  `catalyst check` reports a malformed gate, or one naming an unknown role,
  domain, type or state, as an error
  (`framework/kernel/schemas/gates.schema.json`).
- `catalyst approve <ID> --gate <gate> [--as] [--intent]` journals one
  approval (action `approve`, no file changed) of the entity's current
  version: its file's blob. It is refused for a gate that does not cover the
  entity, a signer who is not active or lacks the role, the author of that
  version, or a second approval of the same version by the same person.
- `catalyst approvals <ID> [--json]` lists each gate covering the entity,
  the approvals that count for its current version and how many are missing
  (`spec/approvals.schema.json`). Once the text changes, earlier approvals
  no longer count.
- Fix: `catalyst module install` no longer fails when git's background gc
  moves objects while the install takes its snapshot; the snapshot never
  enters `.git` or `.venv`.

## 0.78.0 — 2026-10-17

What a UI's read side needs from the engine: check findings with their entity, rule coverage, and this user's run log. No layout change, no migration.

- `check --json` (and `GET /v1/check`) gains `findings`: each error and
  warning with its level, its text and the entity it is about, so a client
  can show drift where it shows that entity. `errors` and `warnings` keep
  their shape.
- `backlog --json` gains `coverage`: the project's active rules (the
  handbook's meta-rules left out) and how many an artifact cites.
- `catalyst agent run` keeps a run log for this user, in catalyst's home and
  never in the criterion; `catalyst agent runs [--limit] [--json]` lists it
  with the total cost, and `serve --local` gives it at `GET /v1/runs`
  (`spec/runs.schema.json`).

## 0.77.0 — 2026-10-17

An entity's earlier version written back as a new journaled change (`catalyst restore`); the design notes, the roadmap and the decisions log move into `docs/`. No layout change, no migration.

- `catalyst restore <ID> --to <timestamp|#N>` writes an entity's earlier
  version back as a new journaled change, never a rewrite: the version after
  the last entry at or before a time, or after its `N`th change. Its derived
  fields are recomputed from their sources. A rule that shares its document,
  a version redacted or no longer held, and a file already at that version
  are refused with the reason.

## 0.76.0 — 2026-10-16

A command dispatched to the project's agent with its output streamed and its cost (R5.5), and a rule's view with the rule itself (R6.14). No layout change, no migration.

- `catalyst agent run <command> [<arguments>…]` dispatches a command to the
  project's agent, non-interactively, from the project's root, and streams
  what it does as events — text, tool calls and results — closed by `ok`,
  turns, token usage, cost and the tools the user's own agent settings
  denied (`--json`: `spec/run-event.schema.json`). catalyst widens no
  permission. Claude Code has the first adapter; no `serve` route starts a
  run (roadmap R5.5). The MCP prompts and the run share one procedure text.
- `catalyst view <rule> --json` and `GET /v1/view/<rule>` give the rule's
  `title`, `status`, `domain` and `text` — its own section, read as `graph`
  reads rules — so a rule's page can show the rule itself (roadmap R6.14;
  `spec/view.schema.json`).

## 0.75.2 — 2026-10-16

The laws brief every session loads, tightened under its target, wording only. No layout change, no migration.

- The laws brief that every session loads is tightened, wording only, from
  785 tokens to 634 (the target is 700): every law keeps its
  obligation; lists the law's own sentence already implies, and the
  intro's pointer to the format documents, are gone. The token baseline is
  rewritten to hold it.

## 0.75.1 — 2026-10-16

The install documents cut to the judgment `catalyst init` leaves to the agent. No layout change, no migration.

- The install documents keep only the judgment `catalyst init` leaves to the
  agent: `INSTANTIATION-GUIDE.md` from 21.6 KB to 5.3 KB, its checklist from
  6.1 KB to 2.0 KB, `BOOTSTRAP.md` from 7.9 KB to 3.7 KB. The install path
  measures about 3.5k tokens, from about 9.7k (target 3k). What `init`
  writes is listed in `CLI.md` (`catalyst init`); the tree stays in
  `ARTIFACT-LAYOUT.md`. BOOTSTRAP no longer sends the agent through
  `INVARIANTS.md` in full and the kernel `README.md`: the laws are loaded at
  session start and `catalyst why` explains the rest. The token baseline is
  rewritten to hold the cut.

## 0.75.0 — 2026-10-16

The commands and their specs as data, for a command palette (R6.8). No layout change, no migration.

- `catalyst spec --json`, `GET /v1/commands` and `GET /v1/spec/<command>[/<part>]`
  give the deployment's commands as data: each command's `usage`, one-line
  `summary`, `aliases` and `parts` (`spec/commands.schema.json`), and one
  command's or part's spec as `{command, part, text}`
  (`spec/command-spec.schema.json`) — so a command palette reads what
  `catalyst spec` reads, never a list of its own (roadmap R6.8). The MCP
  server's prompt descriptions come from the same code.
- A criterion without a `CODE-OF-CONDUCT.md` is said as such by
  `catalyst spec` (and lists no command on the server), not a crash.

## 0.74.0 — 2026-10-16

The local head says what the deployment runs (R6.5). No layout change, no migration.

- `GET /v1/head` of `catalyst serve --local` adds what the deployment runs:
  `kernel`, `modules` (each `id` and `version`) and `catalyst`, the version
  serving it — so a client sees a deployment behind the catalyst it is read
  with (roadmap R6.5).

## 0.73.0 — 2026-10-16

What an entity page shows: an artifact's sections and next states, a type's transitions, guards and sections (R6.7). No layout change, no migration.

- What an entity page shows (roadmap R6.7): `catalyst view <id> --json` and
  `GET /v1/view/<id>` give an artifact's `sections` (each heading and its
  text) and `next`, the states it may move to from its own, each with what
  its guards say blocks it now; `catalyst graph --json` gives each type's
  `transitions`, `guards` and `sections`. `spec/view.schema.json` and
  `spec/graph.schema.json` describe them.

## 0.72.0 — 2026-10-16

The plugin system is removed from the kernel (R4.7, ADR-022). No layout change, no migration.

- The plugin system is removed from the kernel (roadmap R4.7, ADR-022):
  `framework/kernel/plugins/` (the catalog, the activation checklist, the
  working-contract template, the work-item prototypes), the `catalyst-git`
  submodule, the plugin check scripts and their CI workflow. The plugin
  invariants (INV-10 to INV-13, INV-22) and meta-rules (§8, §17) are
  retired in place, their numbers never reused. New capability comes as a
  module; work items are a module's types. `catalyst-git` remains an
  optional extension in its own repository. No CLI verb read any of it: no
  layout change, no migration. A deployment that copied a plugin catalog
  keeps it as a file nothing reads.

## 0.71.0 — 2026-10-16

Four steps an agent did by hand move into the CLI (R2's exit): `catalyst rename`, `id next --count`, a default `journal restore` directory, and a tier that needs an artifact names one. No layout change, no migration.

Four steps an agent did by hand move into the CLI (roadmap R2's exit:
at least 80% of command steps in code).

- `catalyst rename <ID> --title "<title>"`: a new title; the heading,
  `Name`, `Filename` and the file name follow, the ID never changes, the
  indexes are regenerated and the move journaled.
- `catalyst id next <PREFIX> --count N`: N consecutive IDs, each reserved,
  for a batch of rows.
- `catalyst journal restore <timestamp>` without a directory restores into
  `journal-restore-<timestamp>` in the system's temporary directory,
  outside the project.
- `catalyst journal append` refuses a change whose tier needs an artifact
  (`fix`, `feature`) when it names none: an `--artifact` ID or a
  `--target`, as `trace` already asks of a commit.

## 0.70.0 — 2026-10-16

Section 4 is the one command registry: the Taskfile is generated from it (R2). No layout change, no migration: `catalyst sync apply` rewrites the Taskfile.

- The deployed `CODE-OF-CONDUCT.md` §4 is the one command registry (roadmap
  R2): the criterion's `Taskfile.common.yml` is generated from it, one task
  per command, kernel and modules alike, its description the bullet's first
  phrase. A module ships no task, and a `Taskfile.module.yml` is no longer
  read. `sync apply` and `recompose` write the Taskfile as composed, unless
  it is frozen.
- A module's commands, for the collision check, are every name in its
  bullets' heads, aliases included; a part of `/create` brings its alias,
  not `/create`, so two modules with create parts no longer collide.

## 0.69.0 — 2026-10-15

One `/create <type>`, a command with parts; meta-tags dropped (R2, ADR-021). Migration `0.69.0/one-create-command.md`.

- One `/create <type> <title>` (roadmap R2, ADR-021): each type a module
  declares is a part of it (`/create item <title>`, alias `/create-item`).
  `catalyst spec create <type>`, `catalyst spec create-<type>` and the MCP
  prompt `/create <type> …` read the shared text and that part alone;
  `catalyst spec create` lists the parts; `spec --budget` checks each part.
  One `create` task replaces the per-type tasks, generated ones included.
- Meta-tags are dropped (decision B4): no `/meta-tag`, no meta-tag type,
  definition or template. `catalyst sync apply` removes a deployment's
  `development/meta-tags/` and `definitions/meta-tag.md` when the folder
  holds no tag, and keeps them when it holds some. On a shared criterion it
  waits until the gate runs 0.69.0: the older checker requires the type.
- `catalyst sync apply` and `recompose` merge what catalyst itself
  generates (a module type's catalogue entry, its old task) from the form
  the deployment holds, so a change to the generator reaches the deployment;
  before, the three-way merge saw no change and kept the old form.
- Migration `0.69.0/one-create-command.md`.

## 0.68.1 — 2026-10-15

The kernel purity check stops flagging a module command's plain-word name in prose (BUG-000014). No layout change, no migration.

- The kernel purity check denies a module command whose name is one plain
  word only in its slash form: a module's `/board` in kernel text is
  flagged, the word "board" in prose is not. A hyphenated name is still
  denied as a word.

## 0.68.0 — 2026-10-15

Fewer slash commands: `/user`, `/role`, and `/check-rules`, `/help` and `/journal` absorbing `/audit`, `/commands` and `/journal-restore`, the old names kept as aliases (R2, ADR-020). No layout change, no migration.

- Fewer slash commands, with the old names kept as aliases (roadmap R2,
  ADR-020). `/user add|remove|modify|assign-role|list` replaces the five
  `/user-*` commands, `/role add|modify` the two `/role-*`, `/check-rules
  <file>` absorbs `/audit`, `/help` absorbs `/commands`, and `/journal
  restore` absorbs `/journal-restore`. The kernel goes from 23 commands to
  15, and its command specs from 8,494 tokens to 6,958. `catalyst spec
  <old name>` still resolves. The common tasks follow: `catalyst task user
  -- add <name> <role>` replaces `catalyst task user-add`, and the task
  names of the absorbed commands are gone. The parity check counts the
  command a §4 bullet defines; its aliases need no task.
- `catalyst new` no longer names a file `check` rejects: a name never ends
  in `-<digits>`, which INV-7 reads as a bare ID. `catalyst journal append`
  refuses an empty `--file` and a directory.

## 0.67.0 — 2026-10-15

`catalyst journal redact`: content journaled by mistake redacted as an auditable tombstone (R3.7, decision A5). No layout change, no migration.

- `catalyst journal redact <blob>... --intent <why>`: content journaled by
  mistake (a secret) is redacted as an auditable tombstone (roadmap R3.7,
  decision A5). One `redact` entry names the blobs; they leave the pins of
  the criterion and the product repository, whose pin ref is rewritten
  without history. No entry, hash or commit changes. `journal verify`,
  `check`, pinning, the pin merge, the history and `journal restore` treat
  the content as redacted from then on. A commit holding the file still
  holds the blob: rotate the secret; purging history is the owner's call.
- The history payload (`spec/history.schema.json`) gains `redacted`.

## 0.66.1 — 2026-10-15

Generated sections in the reference documents (R4.4, first step). No layout change, no migration.

- `CLI.md` opens its command reference with an index of every command and
  its options, and `FORMAT.md` §10 with the kernel's entity types, both
  generated from the code by `scripts/gen_docs.py` between markers; a test
  fails when either is stale (run `python3 scripts/gen_docs.py` after
  changing a command, an option or a kernel type).
- `catalyst hook start`'s help says it also records the session's baseline.

## 0.66.0 — 2026-10-15

A session's Stop hook blocks on what that session broke, not on what it found (ADR-002, R0.5). No layout change, no migration: run `catalyst agent install claude-code` again to get the new session-start hook.

- A session's Stop hook blocks on what that session broke, not on what it
  found (ADR-002, roadmap R0.5). `catalyst hook start` records what
  `catalyst check` fails on as the session starts, keyed by the agent's
  session id, in the criterion's git directory; `catalyst hook stop`
  reports those failures without blocking and blocks on the new ones.
  Without a session id or a baseline, every failure blocks, as before.
- `catalyst hook start --quiet` records the baseline and prints nothing.
  `catalyst agent install claude-code` (and the Claude Code plugin)
  registers it as the session-start hook: run `agent install` again to
  get it.

## 0.65.2 — 2026-10-15

Python consolidation (R3.8): one git runner, catalyst's own YAML reader on every machine, the legacy Stop hook script gone. No layout change, no migration.

- A module file is read by catalyst's own YAML reader on every machine. It
  used PyYAML when installed, which keeps the final newline of a block
  text where catalyst's reader drops it; neither CI nor a deployment's
  runtime has PyYAML, so this is what they already read.
- `scripts/stop_hook.py`, the Stop hook before `catalyst hook stop`, is
  gone with its tests; nothing ran it. The 1,000-word budget per command
  it checked is a test on fresh installs.
- One way to run git (`proc.git`): the text-mode git calls decode UTF-8 and
  line endings the same on every platform, and `catalyst check` hands
  `cat-file --batch-check` its paths as bytes (a text pipe on Windows sends
  `\r\n`).

## 0.65.1 — 2026-10-14

`catalyst view` takes an ID as `impact` and the history do. No layout change, no migration.

- `catalyst view` takes a short ID (`REQ-000030`) and a meta-rule as the
  handbook writes it (`rr-META-015`), as `impact` and the history already
  did (BUG-000012). The three verbs resolve an ID with the same code, and a
  short form two artifacts share is refused with both IDs.

## 0.65.0 — 2026-10-14

Schemas for every read payload. No layout change, no migration, no change
of behaviour.

- `spec/` describes every read payload: `list`, `view`, `backlog`, `graph`,
  `journal show` and `check` join `impact`, the history and `inbox`. A
  test checks each verb's output against its schema; the schemas allow a
  module's own fields without naming them.
- The three earlier schemas state that they allow no property beyond those
  they describe, as their tests already required.

## 0.64.0 — 2026-10-14

`catalyst serve --local --static`: a page served beside the local API. No
layout change, no migration.

- `catalyst serve --local --static <dir>`: the local server also serves a
  directory's files outside `/v1` (`/` is its `index.html`), so a browser
  page reads the criterion from the same origin. The kernel ships no page.
  The files need no token; the start line gives the page's URL with the
  token in its fragment; in this mode an API request from another origin
  is refused.

## 0.63.0 — 2026-10-14

`catalyst inbox`: what waits for a person. No layout change, no migration.

- `catalyst inbox`: what waits for a person, each item with its evidence
  and the commands that settle it. Commits made outside catalyst, changed
  files not journaled yet, reconciliation cases that are not closed, and
  analyses to decide. It lists and settles nothing.
- `catalyst serve` answers `GET /v1/inbox`; a server has no project
  history, so its inbox holds the cases and the analyses only.
- `spec/inbox.schema.json` describes the payload.

## 0.62.0 — 2026-10-13

The history of one entity, with its content before and after each change.
No layout change, no migration.

- `catalyst journal show --artifact <id> --content`: the history of one
  entity. Every journal entry that changed its file, whatever it is
  labelled with, each with the file's content before and after; as text,
  a unified diff per change. Read-only.
- `catalyst serve` answers `GET /v1/history/<id>` with the same payload;
  a served criterion takes the content from the blobs the server holds.
- `spec/history.schema.json` describes that payload.

## 0.61.0 — 2026-10-13

`catalyst impact`: what an entity rests on and what rests on it. No layout
change, no migration.

- `catalyst impact <id>`: what an entity rests on and what rests on it,
  transitively, each entry with its depth and the link that reached it
  (`--up`, `--down`, `--depth`, `--json`). IDs cited in prose only are
  listed apart and not followed. Read-only.
- `catalyst serve` answers `GET /v1/impact/<id>` with the same payload.
- `spec/impact.schema.json` describes that payload: the first of the
  schemas a client can generate its types from.

## 0.60.0 — 2026-10-13

Module install, step N3: several modules in one deployment. No migration:
a deployment with one module is unchanged, and its composed documents are
the same.

- A deployment holds several modules. `catalyst module install` adds one
  beside those already there; each module's types, tiers, aliases,
  namespace, commands, meta-rules and laws are loaded and composed, in
  install order, under its own `From module <id>` heading.
- What two modules must not share is refused before anything is written:
  an id, an entity type or folder, a definition, a namespace, a meta-rule
  ID, a command, a tier with another meaning, or a different grounding
  type.
- `catalyst sync --module` and `catalyst module upgrade` move the one
  module the source names and leave the others; a kernel-only sync
  recomposes with every module. A source naming a module that is not
  installed is refused (it replaced the installed one's tree).
- `catalyst check` reports its scope as `modules <id>, <id>` when there are
  several, and checks each module's kernel range.

## 0.59.0 — 2026-10-13

Module install, step N2: a module installed into a deployment that has
none, and upgraded, by its own verbs. No migration.

- `catalyst module install <source>[@<ref>]` installs a module into a
  deployment that has none: from a directory, a release zip or a git
  repository (a branch, a tag or a commit). It seeds the module as `init`
  does, merges its part into the governing documents and journals one
  entry; every refusal comes before anything is written.
- `catalyst init --no-module` installs the kernel's types only. `init`
  without `--module` or `--no-module` still refuses and lists the modules
  it finds.
- `catalyst module upgrade <id> [<source>]` moves the installed module to
  another release through `sync` (`--plan` only plans); without a source
  it fetches the repository the record names.
- `catalyst sync --module` takes a git repository with an optional `@<ref>`.
- A module reaches a criterion with the line endings its repository
  stores: a clone ignores the machine's conversion on checkout, and `sync`
  takes a file whose line endings alone differ as unchanged, as the
  journal does.

## 0.58.0 — 2026-10-13

Module install, step N1: one way to seed a module, and a record of what a
criterion holds. No migration: a sync writes the record for a deployment
that has none.

- `catalyst init` and `catalyst sync apply` seed a module the same way: what
  its release ships, with the manifest a release carries. `init` copied the
  checkout minus a few folders and wrote no manifest.
- A criterion records the modules it holds in `modules/modules.json`: id,
  version, source (never a path), commit and the sha256 of the deployed
  tree. `init` writes it; `sync apply` updates it, and writes it for a
  deployment that has none.
- `catalyst module list` prints that record; `catalyst module verify`
  recomputes each tree's hash and exits `1` on a difference, which
  `catalyst check` reports as an error.
- `catalyst sync` with a module checkout no longer needs catalyst's
  packaging script, which the shipped CLI does not carry.

## 0.57.1 — 2026-10-13

Three fixes found while releasing 0.57.0. No layout change, no migration.

- `catalyst sync plan|apply` refuse a module that needs a kernel newer than
  the one the shared criterion's gate runs, and say what to do: sync the
  kernel alone, publish and merge it, pull, then sync the module. The gate
  checks a pull request with the CLI of its base branch.
- `catalyst sync apply` brings the criterion's own runtime to the vendored
  CLI. The launcher and the Stop hook kept running the old version, which
  could misread what the sync had deployed.
- `catalyst share push` says when the branch is pushed but no pull request
  was opened, and why. It printed nothing, so the publish looked finished.

## 0.57.0 — 2026-10-12

Module v3, steps M3 to M5: module format 3, a module's own namespace, and a
second module run in CI. No layout change, no migration: a sync recomposes
the handbook and the catalogue, and deployed templates and definitions stay
as they are. The release notes name the module release it pairs with.

Upgrade order for a criterion shared on git: sync this kernel alone,
publish and merge, then sync a format 3 module and publish again. The
criterion's gate runs the CLI of its base branch, and an older one cannot
read a format 3 module. After the sync, `catalyst runtime install` brings
the criterion's runtime to this version.

- Module format 3: `module.yaml` with `format: 3` declares its types under
  `entities:`; catalyst generates each type's template, definition and
  `/create-<type>` command (catalogue and Taskfile). A shipped file still
  wins; format 2 stays readable until 1.0. The YAML reader takes flow lists
  and maps and folded or literal blocks.
- A module's own namespace (ADR-019): `namespace:` gives its meta-rules
  `rr-<NS>-NNN` and its invariants `INV-<NS>-n`; `aliases:` maps old IDs to
  new ones for `catalyst why`. The kernel handbook drops the four numbers it
  lent the module (9, 10, 21, 22), never to reuse them.
- `catalyst why rr-META-n` finds the meta-rule on a deployment, whose
  handbook carries widened, signed IDs.
- An old meta-rule ID a module lists under `aliases:` keeps resolving where
  artifacts cite it, short or widened and signed: `validate` and `view` take
  it as the rule it now is, and `why` explains it (IDs are permanent, L7).
- Format 3 fields take a `hint:` (and a type a `status_hint:`) for what the
  generated template's cell tells the author; section hints may be literal
  blocks. A generated template always carries `Signed-off-by`; a shipped
  `<folder>.template.md` is a generated type's index template; a catalogue
  entry with arguments (`/create-x <id>`) counts as the type's own command,
  and a type kept as rows gets none.
- The in-repo `sample-process` module is in format 3 with its own
  namespace; CI installs it and runs its work cycle.
- `catalyst share push` and `catalyst criterion integrity` take a rule a
  module renamed into its own namespace as kept when the module's
  `aliases:` name the ID it now has; they reported it as lost, which
  refused the publish after such a sync.

## 0.56.0 — 2026-10-11

Module v3, step M2: derived fields kept by catalyst, and guards on entering
a state. No layout change, no migration. The release notes name the module
release it pairs with.

- Derived fields are catalyst's: a field another type names as its
  `backref` is derived from its sources; `catalyst check` reports one that
  disagrees as the `derived` error (it was the `backref` warning), and
  `catalyst repair derived` rewrites it, journaled.
- Guards on entering a state: a type's `workflow.guards` maps a state to
  `children_closed`, `nonempty` or `section_written` conditions;
  `catalyst status set` refuses to enter it while one fails (`--force`
  overrides, journaled), and `catalyst check` warns about an artifact
  already past one.

## 0.55.0 — 2026-10-11

Module v3, step M1: a module declares its tiers, and the kernel range it
states is enforced. No layout change, no migration. The release notes name
the module release it pairs with.

- A module declares its ceremony tiers (`module.yaml` `tiers:`, each with
  the artifact it opens, or `none`, and a commit prefix for a tier with no
  artifact); without them, `chore`, `fix` and `feature` as before. Every
  `--tier`, journal entry and adoption is checked against the active
  module's tiers, and `catalyst trace` accepts as ID-less only commits with
  a no-artifact tier's prefix.
- A module's `kernel_version` is enforced: `catalyst init` and
  `catalyst sync` refuse a kernel outside it, `catalyst check` reports a
  deployment outside it.

## 0.54.0 — 2026-10-10

The server's read side, `catalyst graph` and a local read-only server, so a
client reads every criterion through one API; no layout change (no
migration).

- `catalyst serve` answers the read commands (roadmap R3.9, S3): `GET
  /v1/list`, `/v1/view/<id>`, `/v1/backlog` and `/v1/journal` return what
  `catalyst list|view|backlog|journal show --json` return, computed by the
  CLI's own code over the server's current files, with the batch they are
  for in `X-Catalyst-Batch`; `GET /v1/events` streams each new batch
  (server-sent events). A client no longer needs a parser of its own.
- `catalyst graph [--json]`: every rule, domain and artifact with its links,
  and each entity type's definition, in one answer; `GET /v1/graph` serves
  it. Items kept as table rows (`row: true`, with their cells) are
  included; rules carry their title and status line, domains their document
  and title; every rule and artifact carries `mentions`, the IDs its text
  cites apart from its field links.
- `catalyst serve --local`: a project's own criterion, read-only, on
  127.0.0.1 with a token made for the run (printed as one JSON line), with
  the read endpoints, `events` (a change counter) and `GET /v1/check`
  (`catalyst check --json`). A client reads every criterion the same way,
  served or not.

## 0.53.0 — 2026-10-10

`catalyst serve`, a server several people share a criterion through, and a fix;
no layout change (no migration). A sync brings the handbook's and
`ACCESS-CONTROL.md`'s served-criterion wording to a deployment.

- `catalyst serve`: a server several people share a criterion through,
  with a `serve` share driver (`catalyst.toml`: `share = "serve"`,
  `share_url`). Each person's criterion stays in catalyst's home and works
  offline. A push applies all or nothing and is refused when a file moved on
  the server since, when a change is not journaled, when an entry is signed
  by anyone but the token's user, when an artifact ID is taken, or when a
  reconciliation decision exceeds the signer's role. New: `catalyst share
  login`, `share create --driver serve`, `serve token issue|list|revoke`;
  `catalyst open` joins a served criterion. Standard library only.

- `catalyst journal append --file <path>` refuses a path that does not
  exist and was never journaled or committed, and names it so. It used to
  call it "unchanged". When the criterion has that file, the error suggests
  the `.criterion/<path>` spelling.

## 0.52.1 — 2026-10-10

A fix; no layout change, no migration.

- Both rule shapes real deployments use are recognised: a heading in a rule
  document, or one file per rule, `<ID>-<slug>.md`, that a rule document
  lists. A citation of `<ID>-<slug>` resolves to its rule.
- Domain codes may carry one sub-domain level (`CORE.INGEST`), in rule IDs
  too (`cor-CORE.INGEST-000001-…`): headings, the `rules.md` index, criterion
  integrity and `trace` all read them.
- The structure check no longer errors on a pre-CLI journal entry's malformed
  hashes: such an entry is immutable, and `journal verify` warns about it.
- The handbook (§3, §7), INV-8 and `FORMAT.md` §5 document both rule shapes
  and sub-domains (the 0.52.0 handbook wrongly said sub-domains were
  unsupported).
- The token budgets measure every command spec again (composed from the
  kernel's catalogue, not a deployment), and catalyst and its module are
  referenced under `cantica-tech`.

## 0.52.0 — 2026-10-10

The ten laws and the handbook (migration `0.52.0/the-handbook.md`; ADR-018). Pairs with
the module releases that require kernel `>=0.52.0` (see the release notes).

- The ten laws (roadmap R4.1): `INVARIANTS.md` opens with ten laws an agent
  must judge — what a session loads (about 0.8k tokens instead of 4.8k) —
  then every invariant, its law and what enforces it. INV-19 (project
  lifecycle) is retired, INV-10 to INV-13 and INV-22 (plugins) parked; every
  number stays resolvable. A module adds at most three laws (software
  engineering: SE-L1, the tier decides the artifact).
- `catalyst why <L1…L10|INV-n|rr-META-n|ID>` explains a law, an invariant, a
  meta-rule or an ID. `hook start` and the MCP server's instructions carry the
  laws only; `BOOTSTRAP.md` points to them instead of restating nine hard
  rules.
- The handbook (roadmap R4.2, ADR-018; migration `0.52.0/the-handbook.md`):
  `Rules-of-Rules.md` holds every judgment rule, deduplicated (66 KB → 10 KB,
  with the module's part 13 KB); `CODE-OF-CONDUCT.md` is the command catalogue
  (51 KB → 22 KB). Obsolete text (the pointer, symlink and submodule model,
  `/project`), plugin text (parked) and catalyst-development-only text
  (`/dogfood`, now `docs/dogfood.md`) left the deployed documents; ten
  contradictions fixed (rules are headings in rule documents, `domains.md` is
  the domain registry, files may be renamed but IDs never, no "sync before
  work", sub-domains marked unsupported, …).
- Commands: `/share` replaces `/criterion`; `/project …` and `/switch-agent`
  removed; `/catalyzer` parked.
- `catalyst reconcile <RECON-id> accept|accept-with-edits|reject|propose|close`
  enforces the reconciliation role gate (INV-21).
- `FORMAT.md`, `CLI.md` and the invariants describe the home store, not the
  pointer and `.criterion`; the unused pointer template is removed.

## 0.51.0 — 2026-10-10

`catalyst open`, a faster end-of-turn check; no layout change (no migration).

- `catalyst open` (roadmap R3.5): the one step after `git clone` and the start
  of every session — clones a criterion missing on this machine from the
  repository `catalyst.toml` names (with the product's journal pins), fills
  the criterion's runtime from its vendored CLI, installs the launcher, and
  reports versions, the shared copy and what is left to do. `catalyst hook
  start` leads with the same report, changing nothing.
- The agent is each user's choice: `catalyst open --agent <id>` records it in
  catalyst's home, never in `catalyst.toml`; `catalyst task` dispatches to it.
  The agent switching procedure and `/switch-agent` reduce to that command;
  `catalyst where` replaces the memory note.
- A faster end-of-turn check (part of roadmap R3.8): the journal is read and
  its blobs looked up once per run, legacy paths are normalised once, and
  files committed as journaled are compared with HEAD in one batch — `catalyst
  check` takes about 1 s instead of 2 s (catalyst-ui) and 10 s (a deployment
  with a long legacy journal).
- Fixed: in a project below its repository's top level (a monorepo), the
  journal read every product file as deleted (`git hash-object --stdin-paths`
  resolves paths from the top level).
- Migration 0.50.0 now says the upgrade's own pull request fails the
  criterion's base-branch gate once: review it and merge it by hand.

## 0.50.0 — 2026-10-09

The journal in shards (migration `0.50.0/journal-shards.md`; roadmap R3.3).

- Journal shards: each actor on each machine appends to its own
  `development/journal/<actor>@<machine>/<YYYY-MM>.jsonl`, so a shared
  criterion merges without conflicts; `development/journal.jsonl` is read,
  never written. `init` and `workspace init` no longer create it.
- Appends and adoptions run under the criterion's journal lock (the ID lock's
  mechanism, now `catalyst.lock`).
- The shards read in causal order: each file's chain decides, timestamps only
  break ties. Issues and `journal show --json` name an entry `<source>:<line>`
  (`at`).
- Unrecorded changes are decided by content hashes, never by clocks:
  committing before journaling, rebases and skewed machines no longer produce
  false reports.
- The criterion's store (roadmap R3.2): its working form (read, list, append,
  lock; driver `home`) and its sharing (`catalyst share info|status|pull|push`;
  drivers `local` and `git`, chosen by `share` in `catalyst.toml` or by the
  criterion's remote). The journal reads, appends and locks through it.
- Teams on git (roadmap R3.6): `catalyst share create <url> [--protect]` and
  `share join` (a second machine); publishing needs the user's assent —
  `share push|create`, `criterion push`, `criterion create <url>` print what
  they would publish (the batch: added to the open pull request, or a new
  one) and exit `3` unless given `--yes` (INV-4); `catalyst check` runs the
  integrity check whenever the criterion's HEAD is a merge.

## 0.49.0 — 2026-10-09

Agents at user level, nothing in a project but `catalyst.toml` (migration
`0.49.0/agents-at-user-level.md`). Process modules drop their command files with it (see the release notes).

- VS Code workspaces (roadmap R3.1b): `catalyst workspace init|status
  <name>.code-workspace` creates the meta criterion
  `$CATALYST_HOME/workspaces/<name>/criterion` (shared rules, domains, users
  and roles) and registers the member projects (`workspace = "<name>"` in
  their `catalyst.toml`); a member sees the workspace's rules and users,
  read-only. `catalyst where` names the workspace.
- catalyst touches no project file but `catalyst.toml` (owner requirement,
  2026-10-09; INV-6): no root `Taskfile.yml` include any more. The criterion's
  `Taskfile.common.yml` runs on its own with `catalyst task <command> -- <args>`;
  each task runs from the caller's directory.
- Any agent, at user level (roadmap R3.1c): `catalyst mcp` serves the
  project's commands as MCP prompts (and a `command` tool), the CLI as a tool
  and the invariants as instructions; `catalyst agent install|uninstall|status
  <agent>` registers it, with the end-of-turn check, for Claude Code, Copilot
  (CLI and VS Code), Cursor, Codex and Gemini CLI. `hook stop|start --format`
  speak each agent's hook format.

## 0.48.0 — 2026-10-09

The criterion in catalyst's home store (migration `0.48.0/criterion-in-catalyst-home.md`).

- `catalyst sync plan|apply` (roadmap R2 W4): the mechanical half of
  `/sync-framework` from a checkout or a release zip — CLI, invariants,
  module tree, recompose, changed command files (local edits reported, never
  overwritten), definitions of new types, versions, one journal entry — and
  the migrations to run, in order. `/sync-framework` runs it.
- Kernel release archives carry the command files and `agents/`, so an
  install or sync from a release has them.
- The criterion's place (roadmap R3.1, ADR-010): `catalyst.toml` at the
  project root (a legacy `<name>.catalyst` is still read) and
  `$CATALYST_HOME/projects/<name>/criterion` (default `$HOME/.catalyst`),
  else a legacy `.criterion`; `catalyst where` reports which.
- A runtime per criterion: `catalyst runtime install|status` builds a runtime
  per catalyst version once, copies it into the criterion's `.venv`, and
  installs the `catalyst` launcher, which runs the project's own runtime.
- **Python 3.11 or later** (was 3.9): the criterion's runtime brings it.
- `init` installs into the home store: the criterion at
  `$CATALYST_HOME/projects/<name>/criterion` with its runtime, `catalyst.toml`
  the only file added to the project (no symlink, no `.gitignore` entry); a
  name already used on the machine is refused. `--at` (agent-owned space and
  a `.criterion` symlink) remains for one minor; the in-project fallback is
  gone. Hooks call the launcher (`agents/claude-code/settings.template.json`).
  INV-6 and the install docs say so.
- `catalyst move --to-home` moves a legacy deployment (symlink, in-project
  directory or shared submodule) into the home store, keeping its history,
  branches and remote; `catalyst move --name <new>` renames a project
  (roadmap R2 W5).
- Sharing in the home store (R3.1 stage F): `catalyst criterion create <url>`
  pushes the criterion and records its remote in `catalyst.toml` (no
  submodule); `catalyst criterion join` clones it into the collaborator's own
  home store and fills its runtime; product CI clones it into its own
  `$CATALYST_HOME`. The commit-msg hook runs each project's own runtime
  through the launcher. The submodule model stays for one minor.
- Windows: `catalyst move` removes the product's old submodule git data even
  though git writes its object files read-only.

## 0.47.0 — 2026-10-08

Verbs replace procedures (migration `0.47.0/verbs-replace-procedures.md`).

- Read-only views (roadmap R2 W1): `catalyst list <type|all>` (artifacts of
  any entity type, rules, users, roles, templates; `--filter KEY=VALUE`),
  `catalyst view <ID>` (fields, links both ways, journal history),
  `catalyst backlog` (open work by type and status, missing links, rules no
  open work targets) and `catalyst journal show` (filtered entries), each
  with `--json`. `/list`, `/user-list` and `/journal` now run them instead
  of having the agent read the files.
- Writing verbs (roadmap R2 W2): `catalyst new <type> --title … --field …`
  (next ID, latest template filled and signed, references checked,
  back-references kept), `catalyst status set <ID> <status> [--force]`
  (statuses and transitions from the ETD; a `RECON-` case is refused) and
  `catalyst link <ID> <field> <ID>…`; each regenerates the indexes and
  journals. `/status` runs `catalyst status set`.
- Administration verbs (roadmap R2 W3): `catalyst user add|remove|modify|assign-role`,
  `catalyst role add|modify`, `catalyst freeze|unfreeze`, `catalyst definition
  migrate`, each with the refusals of its slash command and one journal entry.
  `/user-*`, `/role-*`, `/freeze` and `/migrate-definition` run them.

## 0.46.1 — 2026-10-08

- `init` asks less: `--user` defaults to the project's `git config user.name`,
  `--commands-dir` to the agent's (`.claude/commands` for `claude-code`), and
  without `--module` it installs nothing and lists the modules it finds (there
  is still no default module). No layout change, no migration.
- Migration 0.46.0, step 6 corrected: the criterion pull request that
  rewrites the CI workflow is not checked; check it locally before merging.
- Windows: parallel `id next` callers wait while the ID lock is being
  released (a "delete pending" file reads as permission denied) instead of
  failing.

## 0.46.0 — 2026-10-08

Grounded sessions and safe gates (migration
`0.46.0/grounded-sessions-and-safe-gates.md`).

- Deployed sessions start grounded: `init` copies `INVARIANTS.md` (and the
  module's `INVARIANTS.module.md`) into the working copy, and
  `catalyst hook start` prints them from the agent's session-start hook.
- Gates hold: `catalyst hook stop` fails closed (exit `2`) on any error;
  the criterion repository's CI runs the base branch's checker, verified
  by `bin/catalyst.pyz.sha256`, on the pull request as data; this
  repository's CI checks fail when there is nothing to check (`--require`)
  and run against freshly installed deployments; Python 3.9–3.13 on Linux,
  macOS and Windows, all enforced.
- Install: `--at` takes the `.criterion` directory or its parent; a
  `.criterion` holding only `.ledger/` is adopted; a failed `init` restores
  a pre-existing target.
- IDs: `id next` and `id next-rule` reserve under a cross-platform lock;
  `next-rule` never reuses a number cited in prose or the journal.
- Commands: `/user-*` and `/role-*` journal their writes; roles carry
  `reconciliation` (`/role-add` defaults to `propose`); `/status` refuses
  `RECON-` cases; `/reconcile <id> close` is the only way to `Closed`.
- `catalyst spec` keeps module procedures written `/name: ...`.
- `check` honours `.catalystignore` and nested deployments for uncommitted
  files and never reports `.DS_Store`, `Thumbs.db`, `desktop.ini`.
- Security: revisions, URLs and branches that look like git options are
  refused; `criterion sync`/`push` fetch the product's journal pins;
  `init` and `journal append` announce the `refs/catalyst/journal` they
  write into the product repository.
- `catalyst --version` carries the build (`X.Y.Z+g<sha>[.dirty]`).
- Windows: git's standard input is fed as bytes (no `\r\n` in `mktree`,
  `hash-object`, `cat-file`); every file and subprocess is read and written
  as UTF-8; the CLI writes UTF-8 whatever the console code page; reported
  paths use `/`.
- Documentation: one `--at` meaning everywhere, `SYNCHRONIZE.md` lists the
  0.42.0–0.46.0 migrations, stale references and contradictions fixed.

## 0.45.0 — 2026-10-01

What a deployment governs (migration `0.45.0/workspace-scope.md`).

- A deployment governs the files under it, minus nested directories with
  their own pointer — separate, isolated deployments; the inner one wins —
  and minus what a `.catalystignore` opts out: empty, its whole directory;
  with lines, those paths. Changes outside catalyst, `journal adopt`,
  `trace` and `analysis start` read only those files; `catalyst init`
  refuses an opted-out directory, `catalyst check` reports a pointer in one.
- The commit-msg hook routes: every deployment owning a staged file checks
  the message and its staged files with its own CLI, so projects sharing a
  repository stay apart. Reinstall it (`catalyst hook install`) after
  re-vendoring the CLI.
- `criterion create`, `join` and the submodule detection work for a
  project in a repository subfolder.

## 0.44.1 — 2026-09-30

- A process module declares the kernel versions it works with
  (`module.yaml` `kernel_version`, `MODULE-SPECIFICATION.md` §3.1). Its
  release manifest's `kernelVersion` is that declaration, no longer the
  version of the kernel packaging it — so publishing an unchanged module
  with a newer kernel no longer re-commits its archive or overstates what
  it needs. Without a declaration the packaging kernel is assumed, with a
  warning.
- `/criterion`'s command file numbers its items 1–5 again.
- No layout change, no migration.

## 0.44.0 — 2026-09-30

Four-eyes analysis of existing code (migration `0.44.0/four-eyes-analysis.md`).

- `/run-analysis [<path>...] [--bootstrap|--incremental]` infers domains,
  rules and the defects where the code breaks a rule. Two independent,
  blind passes over the same scope and commit; a reconciliation that
  accounts for every finding of both, verifying against the code whatever
  only one pass found or the two disagree on; then the user's decision on
  each finding before any artifact is written.
- The `ANALYSIS-` kernel entity (`analyses/`) records each run and its
  reports; `catalyst analysis start|record|diff|reconcile|decide|close|
  abandon|status` moves it phase by phase and refuses to skip one, and
  `catalyst check` rejects a record whose reports do not support its phase.
- `ANALYSIS-PLAYBOOK.md` is rewritten as the deployed playbook (phases,
  pass and reconciliation prompts, findings format) and deployed at
  `.criterion/ANALYSIS-PLAYBOOK.md` by `catalyst init` and `/sync-framework`;
  before, no deployment had it, so `/run-analysis` could not run.

## 0.43.0 — 2026-09-30

- `catalyst criterion create` takes the criterion repository's URL as
  optional. Without it the working copy is versioned strictly locally (a
  git repository on the shared branch, with its merge attributes and CI
  workflow) and stays behind the `.criterion` symlink; nothing leaves the
  machine. The first `push`, `sync` or `join` (`/criterion get`) that
  needs the repository takes `--url <url>`, or asks for it on a terminal,
  publishes as `create <url>` does, then carries on; `join` in a product
  with no submodule yet adds the given repository as the submodule.
- No layout change, no migration: `/sync-framework` recomposes the
  `/criterion` text and re-vendors the CLI.

## 0.42.2 — 2026-09-30

- Release archives are reproducible: the module zip, the kernel zip and
  `catalyst.pyz` use fixed entry timestamps, sorted entries and normalised
  permissions, so rebuilding an unchanged release yields the same bytes and
  `task release:publish` no longer re-commits an unchanged module archive.
- No layout change, no migration.

## 0.42.1 — 2026-09-29

- `task release:publish` commits a module's release archive onto the
  module repository's `origin/main` through a temporary worktree, whatever
  branch its checkout is on; it no longer commits on the checked-out
  branch and pushes a stale local `main`.
- No layout change, no migration.

## 0.42.0 — 2026-09-29

Changes made outside catalyst (roadmap manual-changes, items 30–33;
migration `0.42.0/changes-outside-catalyst.md`).

- A product commit after the pointer's new `journal_since` baseline that
  changes a file to a blob no journal entry records is an *unrecorded
  change*: `catalyst unrecorded [range] [--json]` lists them, and `check`,
  `trace` and the commit-msg hook report them. Warnings during the beta
  (format 1.0-rc), errors from format 1.0 or with `"strict_journal":
  true`. Merges and the working copy are skipped.
- `catalyst journal adopt <commit...|A..B>` records each commit as one
  entry (`origin: manual`, `commit: <sha>`, the git author as actor),
  oldest first; `/adopt` drives accept, reject (revert, with assent) or a
  `RECON-` case (Trigger `unrecorded-change`).
- `catalyst init` writes `journal_since`; `catalyst report` counts
  commits with changes outside catalyst, unrecorded and adopted.
- The reference module (2.3.0) says what an adopted fix or feature
  requires; the catalyst-git plugin (0.4.0) triggers the kernel's
  detection on each new commit.

## 0.41.0 — released with 0.42.0

Beta-readiness Phase 4: the beta gate's tooling (migration
`0.41.0/traced-commits-and-format.md`).

- Every commit traces to the chain: `catalyst hook commit-msg` (installed
  with `catalyst hook install`) and `catalyst trace <range>` in CI require
  a commit to cite an artifact or rule ID that resolves (an ambiguous short
  ID must be written in full) or to be a `chore:`; merges are exempt.
- `framework/kernel/FORMAT.md`: the on-disk format, 1.0-rc; pointers declare
  `format`, and `catalyst check` reads only formats it supports. 1.0 is
  declared after the multi-user trial.
- `catalyst report`: actors, tiers, traced commits, artifacts, validate
  totals — the trial's measurements.
- `beta/`: the multi-user trial protocol, a timed newcomer quickstart and a
  feedback template.
- From a two-contributor dry run: `criterion push` fetches the others'
  journal pins before checking; `criterion create` journals the product
  files it changes; `join` fetches the product's pins; `journal pin
  --share` shares both repositories' pins; `sync` removes merged topic
  branches; merged concurrent edits are notes, not warnings.
- From a newcomer dry run: `journal restore` rebuilds a file first
  journaled after the timestamp from that entry's `before` (the content it
  had until then); the quickstart commits the working copy and clones the
  beta branch.

## 0.40.0 — released with 0.42.0

Beta-readiness Phase 3: product shape (migration
`0.40.0/explicit-install-and-tiers.md`).

- `catalyst init` installs catalyst deterministically — every entity
  folder with its index, templates and README, the composed
  CODE-OF-CONDUCT and Rules-of-Rules, definitions, the first user, the
  journal, the vendored CLI, the pointer — and a fresh install passes
  `catalyst check`. Installing is only ever an explicit request (INV-2).
- Three ceremony tiers (reference module 2.2.0): a chore is one journal
  entry (`--tier chore`), a fix is a bug report, a feature a requirement
  with steps —
  enforced by the new ETD field flag `required_when_closed`
  (`closed-incomplete`).
- `catalyst spec <command>` prints only what one command needs from
  CODE-OF-CONDUCT §4 (at most ~1,300 tokens, against ~32k for the full
  documents); catalyst holds every command to a 1,000-word budget.
- `framework/kernel/GLOSSARY.md`; name collisions explained.
- ETDs can declare `location` (a folder's parent, e.g. `development`).
- The portability claim is narrowed: Claude Code is supported and tested;
  other agents are untested.
- README leads with what catalyst is for.

## 0.39.0 — released with 0.42.0

Beta-readiness Phase 2: shared deployments on git (`catalyst criterion`,
INV-6/INV-18 revised, migration `0.39.0/criterion-on-git.md`).

- A shared deployment's working copy is a git submodule of the product
  repository at `.criterion`, so every product commit pins the rules in
  force; a local-only deployment keeps the agent-owned working copy.
- Contributors land changes through pull requests: `catalyst criterion
  push` commits, rebases on the shared branch (the journal and regenerated
  indexes merge by union, the merged state is journaled), runs `catalyst
  check` and an integrity check, pushes a topic branch with a lease and
  opens a pull request. The criterion repository's CI runs the same checks
  (`catalyst --working-copy .`); `catalyst criterion protect` makes them
  required on GitHub.
- A real conflict stops the push with nothing pushed; the agent never
  applies a merge — it may propose a resolution as a RECON case.
- `catalyst criterion integrity` fails any merge that loses an ID, an index
  row or a journal line; `catalyst criterion sync` refuses while local work
  is uncommitted or unpushed.
- ID numbers are unique per entity type and signer: two contributors may
  hold the same number under different userids; nothing is renumbered.
- `journal verify` treats merge forks as concurrent edits (warnings).
- The feature freeze recorded in `CONTRIBUTING.md` is lifted.

## 0.38.0 — released with 0.42.0

Beta-readiness Phase 1: the `catalyst` CLI (`framework/kernel/CLI.md`).
Python, stdlib only, shipped as the single-file zipapp `catalyst.pyz`
(kernel release `bin/catalyst.pyz`), vendored into `.criterion/bin/`.

- `catalyst validate`: the traceability chain checked against the entity
  type definitions — structural breaks are errors, shape mismatches
  warnings (`--strict` promotes).
- `catalyst id next` / `id next-rule` / `userid gen`: ID and userid
  allocation, never reused, never guessed.
- `catalyst journal append|verify|restore|pin`: real hashes and time,
  hash-chain and unjournaled-edit detection, point-in-time restore, and
  blobs pinned under `refs/catalyst/journal` so `git gc` keeps them.
  Journal paths are now relative to the project root (`.criterion/...` for
  the working copy); older entries are read as written.
- `catalyst index regen [--check]`: indexes rebuilt from the artifacts;
  rows whose file is gone and hand-written cells are kept, so no ID is
  ever freed for reuse.
- `catalyst check` / `catalyst hook stop`: every check in one pass, and
  the same pass as an end-of-turn hook (Claude Code template in
  `agents/claude-code/`). catalyst's own Stop hook now runs it, so an
  unjournaled edit blocks the end of a turn.
- Command procedures (the kernel's, and the reference process module's
  from its 2.1.0) call the CLI instead of describing its mechanics; the signer is never
  guessed from git config.
- Migration `0.38.0/catalyst-cli.md`.

## 0.37.0 — released with 0.42.0

Beta-readiness Phase 0.

- Licensed under Apache-2.0; added `CONTRIBUTING.md`, `SECURITY.md` and this
  changelog.
- `scripts/package_release.py` no longer commits or pushes anything unless
  given `--push`; the distribution target is a `--publish-dir` argument
  instead of a hardcoded sibling checkout, and the kernel zip now carries
  `LICENSE`. `task release` packages only; `task release:publish
  PUBLISH_DIR=<checkout>` packages, publishes, commits and pushes.
- Removed stale files: `SUBMODULE-NOTE.txt`, `PROPOSAL-generic-framework.md`
  (shipped as the kernel/module split) and the 2026-08-04 audit report.
- **Working copy location is computed, never committed** (migration
  `0.37.0/computed-working-copy-location.md`, INV-6 revised). The
  `<app-name>.catalyst` pointer no longer stores `agent-source`; each
  machine computes its agent-owned location, and a gitignored `.criterion`
  symlink at the project root is the single access path. The root
  `Taskfile.yml` includes `.criterion/Taskfile.common.yml` as optional, so
  fresh clones and CI work. Tools resolve `.criterion` first and honor a
  legacy `agent-source` until migrated.
- The Claude Code Stop hook now actually enforces: `scripts/stop_hook.py`
  runs every checker and, on failure, writes the output to stderr and exits
  2, so the agent sees the failures and keeps working (a second consecutive
  block lets the stop through, to avoid loops).
- `check_deployment.py` reports version drift between the working copy's
  `version.txt`, the pointer's `kernel_version` (or legacy
  `framework_version`) and, in catalyst's own repository, the kernel's
  `version.txt`.
- Feature freeze recorded in `CONTRIBUTING.md`: no new invariants,
  meta-rules or entity types until criterion is rebuilt on git.
