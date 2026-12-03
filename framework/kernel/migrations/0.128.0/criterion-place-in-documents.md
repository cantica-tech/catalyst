# 0.128.0 — a criterion's documents name its place, never `.criterion`

From `0.127.0` to `0.128.0` (REQ-000131, REQ-000133).

## What changes

- **`.criterion/` paths rewritten** (fw-STRUCTURE-000037): every `catalyst migrate` run, whatever the kernel, looks
  for the paths under `.criterion/` that a criterion's living documents still name, and `--apply` rewrites them to
  `$HOME/.catalyst/projects/<name>/criterion/`, journaled with the run. History is left as written: the journal, the
  ledger, migration notes, DEPLOYMENT.md's dated lines, entities in a closed state, superseded template versions and
  templates catalogs. The files a sync owns and the generated indexes are not edited in place.
- **Listed for a person, never rewritten**: any other mention of `.criterion` (the folder alone, the
  `.criterion/<path>` notation, a bare `.criterion` naming the old layout), any in a rule document, and any in a
  deployed definition, which is frozen (INV-23).
- **The kernel's documents** name the criterion's place: `ACCESS-CONTROL.md`, `ANALYSIS-PLAYBOOK.md` and
  `definitions/README.md`, brought by the sync; the ledger definition is at v2 (`DEFINITION-LEDGER-v2.md`), which a
  deployment made now gets. `.criterion/<path>` stays the journal's and the CLI output's notation.
- **More agents** (REQ-000133): `catalyst agent install` wires twelve more agents (Vibe, Qwen Code, Junie, Grok
  Build, Devin, Kimi Code; Kiro, Antigravity, Amp, Cline, Augment and Zed with the MCP server only). It is per
  machine: nothing changes in a project or a criterion.

## Steps

Mechanical, by `catalyst sync apply`: the kernel documents above. By `catalyst migrate --apply`: the `.criterion/`
paths of the criterion's living documents, rewritten and journaled.

1. **Judgment:** run `catalyst migrate` and read its `judgment` steps sourced "catalyst: the criterion's old place":
   reword each mention to the criterion's place, or keep it where it describes the old layout. A rule document's
   words change only through the rule's own process.
2. **Judgment, optional:** move the deployed ledger definition to v2 with `catalyst definition migrate ledger 2`
   (its only change is the ledger's place).
