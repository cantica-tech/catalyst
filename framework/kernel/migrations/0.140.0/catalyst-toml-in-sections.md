# 0.140.0 — `catalyst.toml` in sections

From `0.139.0` to `0.140.0` (REQ-000143).

## What changes

- **New projects** (fw-STRUCTURE-000042): `catalyst init` and `catalyst move --to-home` write `catalyst.toml` with one
  section per subject: `[project]`, `[catalyst]`, `[criterion]`, `[product]`, `[journal]`, `[policy]` and `[serve]`.
  `FORMAT.md` §1 gives each key's place.
- **Existing projects** stay flat, and a flat file reads the same as before. `catalyst migrate` offers to convert it;
  only `catalyst migrate --apply --sections` does.
- **What a conversion does**: every value stays the same, `repoed` and `catalyst_repo` are dropped, and tables catalyst
  does not know are kept. Comments are not kept. The change is journaled and left for you to commit.

## Update first

A tool that reads only the flat keys finds no project in a sectioned file. Before converting, on every machine and CI
that opens the project, update:

- catalyst, to 0.139.0 or later, and the criterion with it (`catalyst sync`): its `bin/catalyst.pyz` reads the file too;
- catalyst-ui, to a release after 0.96.0;
- catalyst-kb-engine, to a release after 0.18.0;
- catalyst-mcp, to a release after 0.5.0;
- any script or CI job of your own that reads `catalyst.toml` (`CLI.md`'s product CI example reads both layouts).

## Steps

Nothing is taken by `catalyst sync apply` or by a plain `catalyst migrate --apply`.

1. **Judgment, optional:** once the tools above are updated, run `catalyst migrate --apply --sections`, check the
   change with `git diff`, and commit it. If it reports a contradiction, such as `repoed = true` with no URL, server or
   git remote, correct `catalyst.toml` first: catalyst does not guess which side is right.
