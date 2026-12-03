# 0.129.0 — a module's guides, served only for the files they match

From `0.128.0` to `0.129.0` (REQ-000132).

## What changes

- **Guides** (fw-STRUCTURE-000039): a module may declare guides in its `module.yaml` under `guides:` (a `version`,
  the `applies_to` globs, optionally the module's `command`) and ship each as versioned templates,
  `guides/<name>/TEMPLATE-GUIDE-<NAME>-v<N>.md`, with the placeholders `{{agent}}`, `{{project}}`, `{{guide}}` and
  `{{version}}`.
- **Rendered once**: `catalyst sync apply` renders a guide the deployment does not have yet into the criterion's
  `guides/<name>.md`, journaled; a deployed guide is frozen and never overwritten by a sync.
- **Served by path**: `catalyst guide for <path>` prints the guides whose globs match the path, and nothing for any
  other file; `catalyst guide list` and `catalyst guide show <name>` read them. The session start and the `catalyst
  mcp` server's instructions name each guide's globs.
- **Moved only by migration**: `catalyst guide migrate <name> <version>` moves a deployed guide to another version
  its module ships, journaled.
- **Refused at install**: a module whose guides are wrong (no template for the declared version, no glob, an unknown
  placeholder), or that shares a guide name with an installed module.

## Steps

Mechanical, by `catalyst sync apply`: the guides the active module declares, rendered into the criterion. Nothing
else changes in a project or a criterion.

1. **Judgment, optional:** run `catalyst guide list` to see the guides the deployment now has; a newer version a
   module ships is taken only with `catalyst guide migrate`.
