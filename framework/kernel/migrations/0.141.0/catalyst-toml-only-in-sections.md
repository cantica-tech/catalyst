# 0.141.0 — the flat `catalyst.toml` is no longer read

From `0.140.0` to `0.141.0` (REQ-000147, fw-STRUCTURE-000042).

## What changes

- **One layout.** `catalyst.toml` has one section per subject (`FORMAT.md` §1). The flat one, `project_name = "…"` with
  no section, is no longer read: every command stops with exit `4` (`check` with `1`) and names the one that converts
  the file.
- **What still reads it:** `catalyst migrate` and `catalyst sync`, to convert it; the launcher and `catalyst mcp`, which
  hand each project to its own catalyst. A project whose criterion runs an older catalyst works as before until it is
  synced.
- **`catalyst migrate --apply` converts it**, without `--sections`, which is still accepted and changes nothing.
  `catalyst sync apply` run by this release converts it too, and says so in its plan.

## Update first

A tool that reads only the flat keys finds no project in the converted file. On every machine and CI that opens the
project, first update catalyst-ui to 0.97.0, catalyst-kb-engine to 0.19.0 and catalyst-mcp to 0.6.0, or later, and any
script or CI job of your own that reads `catalyst.toml` (`CLI.md` has a product CI example).

## Steps

1. **Mechanical:** `catalyst migrate --apply` writes a flat `catalyst.toml` in sections. Every value stays the same;
   `repoed` and `catalyst_repo` are dropped, and comments are not kept. The change is journaled and left for you to
   commit.
2. **Judgment, only if it reports a contradiction,** such as `repoed = true` with no URL, server or git remote: correct
   `catalyst.toml` first, then run it again. Until then it takes no step: catalyst does not guess which side is right.
