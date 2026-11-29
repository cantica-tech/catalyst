# 0.126.0 — Hand-made source changes onboarded, commit signals, single-user mode, repository providers

From `0.125.1` to `0.126.0` (REQ-000125, REQ-000128, REQ-000129; ADR-000050, ADR-000051).

## What changes

- **Hand-made source changes** (fw-STRUCTURE-000035, 000036): the commit hook writes catalyst's signals into every
  source commit's message as trailers — `Catalyst-Note: -1` always, `Catalyst-Warning: 0`, `Catalyst-Break: 1` — and no
  longer needs an ID or `chore:`. A break stops the commit only for a holder of the rule grant, who may acknowledge it
  (`Catalyst-Ack:`). `catalyst monitor` onboards the source's new commits for a Criterion Admin, an Admin or the jōshi;
  `--review` has the agent review each (`/review-changes`). `catalyst signal list|add|settle`. The inbox gains
  `commit-warning`, `commit-break` (for holders of the rule grant) and `criterion-behind`.
- **The rule grant** (fw-IDENTITY-000017): the kernel's `/rule` command (create, amend, retire), `cmd:rule`, the Tech
  Lead's in the roles template.
- **Single-user mode** (fw-IDENTITY-000016): `IAM/identity.json` may name the provider `jōshi`; `catalyst init --mode
  duke|duchess|jōshi`, `catalyst identity single|multi|rebind`.
- **Repository providers and pull requests as gates** (REQ-000125, design 35): GitHub, GitLab and Forgejo through one
  interface; `catalyst gate` (block rules, proposals, `--decline`, `--protect`, `--from-provider`); a criterion may land
  without pull requests (`IAM/landing.json` `pull_requests: false`).
- Laws L1, L2 and L4 reworded for the above.

## Steps

Mechanical, by `catalyst sync apply`: the governing documents are recomposed (the §4 commands gain `/rule` and
`/review-changes`). No file in a project changes, and an existing `IAM/identity.json` stays as it is.

1. **Judgment:** provision the roles again (`catalyst role document`, then `catalyst-users roles provision`), so the
   Tech Lead holds `cmd:rule`; until then only admins settle a break by a rule.
2. **Judgment:** reinstall the commit hook where it is installed (`catalyst hook install --yes`) only if it predates
   0.38; the hook calls the project's catalyst, so its new behaviour comes with the sync.
3. **Judgment:** a Criterion Admin decides when the source is monitored (`catalyst monitor`, by hand or on a
   schedule), and whether with the agent's review (`--review`, an agent configured for the project).
4. **Judgment:** a CI job that relied on `catalyst trace` refusing a commit with no ID: a commit carrying a commit-note
   now traces; `catalyst gate` is the pull request's required check.
