# spec

JSON Schemas of what every catalyst command prints with `--json` and its
server returns, one file per payload. A client generates its types from
them; `tests/test_spec.py` and each verb's own tests check its output
against its schema, with the checker in `tests/schema_check.py`.

| Schema | Verb | Route |
|---|---|---|
| `impact.schema.json` | `catalyst impact <id> --json` | `GET /v1/impact/<id>` |
| `brief.schema.json` | `catalyst brief <file> --json` | none |
| `history.schema.json` | `catalyst journal show --artifact <id> --content --json` | `GET /v1/history/<id>` |
| `inbox.schema.json` | `catalyst inbox --json` | `GET /v1/inbox` |
| `list.schema.json` | `catalyst list <type> --json` | `GET /v1/list?type=<type>` |
| `view.schema.json` | `catalyst view <id> --json` (several IDs: a JSON array of these) | `GET /v1/view/<id>` |
| `backlog.schema.json` | `catalyst backlog --json` | `GET /v1/backlog` |
| `graph.schema.json` | `catalyst graph --json` | `GET /v1/graph` |
| `journal.schema.json` | `catalyst journal show --json` | `GET /v1/journal` |
| `check.schema.json` | `catalyst check --json` | `GET /v1/check` (local mode) |
| `commands.schema.json` | `catalyst spec --json` | `GET /v1/commands` |
| `command-spec.schema.json` | `catalyst spec <command> [<part>] --json` | `GET /v1/spec/<command>[/<part>]` |
| `run-event.schema.json` | `catalyst agent run <command> --json` (one per line) | — (no route starts a run) |
| `runs.schema.json` | `catalyst agent runs --json` | `GET /v1/runs` (local mode) |
| `approvals.schema.json` | `catalyst approvals <id> --json` | `GET /v1/approvals/<id>` |
| `identity-whoami.schema.json` | `catalyst identity whoami --json`, `catalyst identity login --json` | — (a user's own login) |
| `identity-status.schema.json` | `catalyst identity status --json` | — (a user's own login) |
| `landing-init.schema.json` | `catalyst landing init --json` | — (an admin's choice) |
| `landing-show.schema.json` | `catalyst landing show --json` | — |
| `merge-report.schema.json` | `catalyst merge report --json` | — |
| `merge-table.schema.json` | `catalyst merge table --json` | — |
| `merge-switch.schema.json` | `catalyst merge on --json` | — |
| `merge-switch.schema.json` | `catalyst merge off --json` | — |
| `try.schema.json` | `catalyst try <verb …> --json` | — (the host runs it, design 27) |
| `query.schema.json` | `catalyst query <source> --json` | — |
| `gate.schema.json` | `catalyst gate [<range>] --json` | — (CI runs it as a required check) |
| `gate-list.schema.json` | `catalyst gate --list --json` | — |
| `gate-rules.schema.json` | `catalyst gate --rules --json` | — |
| `gate-proposals.schema.json` | `catalyst gate --proposals --json` | — (a person settles each) |
| `analyses.schema.json` | `catalyst analysis list --json` | `GET /v1/analyses` |
| `analysis.schema.json` | `catalyst analysis status <id> --json` | `GET /v1/analyses/<id>` |
| `analysis-change.schema.json` | `catalyst analysis start --json`, `catalyst analysis record --json`, `catalyst analysis diff --json`, `catalyst analysis reconcile --json`, `catalyst analysis decide --json`, `catalyst analysis close --json`, `catalyst analysis abandon --json` | — (the host runs the verb, decision W1) |
| `module-releases.schema.json` | `catalyst module available <id> --json` | `GET /v1/modules/<id>/available` (local mode) |
| `audit.schema.json` | `catalyst audit --json` | `GET /v1/audit` (local mode) |
| `definitions.schema.json` | `catalyst definition list --json` | `GET /v1/definitions` |
| `share-status.schema.json` | `catalyst share status --json` | `GET /v1/share` (local mode) |
| `validate.schema.json` | `catalyst validate --json` | — |
| `journal-verify.schema.json` | `catalyst journal verify --json` | — |
| `report.schema.json` | `catalyst report --json` | — |
| `change.schema.json` | `catalyst new --json`, `catalyst edit --json`, `catalyst rename --json`, `catalyst restore --json`, `catalyst status set --json`, `catalyst link --json`, `catalyst unlink --json` | — |
| `freeze.schema.json` | `catalyst freeze --json`, `catalyst unfreeze --json` | — |
| `definition-migrate.schema.json` | `catalyst definition migrate --json` | — |
| `guide-list.schema.json` | `catalyst guide list --json` | — |
| `guide-show.schema.json` | `catalyst guide show --json` | — |
| `guide-for.schema.json` | `catalyst guide for --json` | — |
| `guide-migrate.schema.json` | `catalyst guide migrate --json` | — |
| `monitor.schema.json` | `catalyst monitor --json` | — |
| `signals.schema.json` | `catalyst signal list --json` | — |
| `review.schema.json` | `catalyst review --json` | — |
| `id-next.schema.json` | `catalyst id next --json`, `catalyst id next-rule --json` (`--peek`: `reserved` is false) | — |
| `settings-show.schema.json` | `catalyst settings show --json` | — |
| `settings-set.schema.json` | `catalyst settings set --json`, `catalyst settings reset --json` | — |
| `members.schema.json` | `catalyst members <action> --json` | `GET /v1/members`, `POST /v1/members` |
| `members-check.schema.json` | `catalyst serve members <check> --json` | — (the server's host) |
| `serve-landing.schema.json` | `catalyst serve landing <action> --json` | — (the server's host) |
| `journal-entry.schema.json` | `catalyst journal append --json`, `catalyst journal adopt --json`, `catalyst journal redact --json` | — |
| `approve.schema.json` | `catalyst approve <id> --json` | — |
| `repair-derived.schema.json` | `catalyst repair derived --json` | — |
| `unrecorded.schema.json` | `catalyst unrecorded --json` | — |
| `sync-plan.schema.json` | `catalyst sync plan --json`, `catalyst module upgrade <id> --plan --json` | — |
| `sync-apply.schema.json` | `catalyst sync apply --json`, `catalyst module upgrade <id> --json` | — |
| `module-audit.schema.json` | `catalyst module audit --json` | — |
| `module-list.schema.json` | `catalyst module list --json`, `catalyst module verify --json` | `GET /v1/modules` (under `modules`, local mode) |
| `module-install.schema.json` | `catalyst module install <source> --json` | — |
| `where.schema.json` | `catalyst where --json` | — |
| `agent-status.schema.json` | `catalyst agent status --json` | — |
| `runtime-prune.schema.json` | `catalyst runtime prune --json` | — |
| `runtime-status.schema.json` | `catalyst runtime status --json` | — |
| `workspace-status.schema.json` | `catalyst workspace status <file> --json` | — |
| `propose.schema.json` | `catalyst propose <id> --from <file> --json` | — |
| `open.schema.json` | `catalyst open --json` | — |
| `share-info.schema.json` | `catalyst share info --json` | — |
| `criterion-combined.schema.json` | `catalyst criterion combined --json` | — |
| `share-push.schema.json` | `catalyst share push --yes --json` | — |
| `migrate.schema.json` | `catalyst migrate [--apply] --json` | — |

The schemas of a module's own files are with the kernel
(`framework/kernel/schemas/`), with the schema of a deployment's approval
gates (`gates.schema.json`, for `IAM/gates.json`).
