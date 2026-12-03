# 0.130.0 — each role belongs to its owner: the kernel's are overarching, a module declares its own

From `0.129.0` to `0.130.0` (REQ-000134, fw-IDENTITY-000020).

## What changes

- **The kernel's roles are overarching only.** Its roles template holds Contributor (`contributor`), Rule Steward
  (`rule-steward`), Release Manager (`release-manager`), Observer (`observer`), Admin (`catalyst-admin`) and
  Criterion Admin (`criterion-admin`). They are in every criterion whatever its modules, grant only the kernel's
  commands, and take precedence over a module's roles unless a rule says otherwise. The rule grant (`cmd:rule`) is
  the Rule Steward's by default (fw-IDENTITY-000017).
- **The roles a module used to borrow are gone from the kernel.** `kernel-roles-before-0.130.0.json`, next to this
  file, is the template as `0.129.0` shipped it. Its roles that are not the kernel's any more belong to the module
  that now declares them, under the same provider ids.
- **A module declares its own roles.** `module.yaml` `roles` entries carry `id`, `name`, `actions` (only the module's
  own commands) and `reconciliation`. The old form, an `id` and `actions` added to a kernel role, declares nothing:
  `catalyst role document` reports it and leaves it out.
- **`catalyst role document`** prints the kernel's roles, then each installed module's, each with its `owner`. An id
  declared twice is refused, and `module install` refuses such a module.
- **The audit is standard.** `catalyst module audit <module checkout>` is a module's role-ownership audit, and
  `scripts/check_kernel_purity.py` reports a module's role named in the kernel. `catalyst check` warns when a role in
  a criterion's roles template is held outside its owner.

## Steps

1. **Mechanical, by `catalyst sync apply`:** the roles template's next version holds the kernel's roles, then the
   installed modules' roles, each tagged with its `owner`, then the roles the criterion added itself, as they are. A
   role the kernel held before `0.130.0` that no installed module declares is dropped. While an installed module
   still uses the old form, those roles are kept until the module is upgraded.
2. **Judgment, with the user's assent:** upgrade the modules to releases that declare their roles (`catalyst module
   available <id>`), with the same sync or `catalyst module upgrade`. Each module's own migration says what its
   roles grant now.
3. **Judgment, with the provider's admin and the user's assent:** provision the roles again (`catalyst role document
   > roles.json`, then `catalyst-users roles provision roles.json`). This adds the kernel's new roles and the
   modules' grants, and deletes nothing.
4. **Judgment, with the provider's admin and the user's assent:** give each person a kernel role. Before `0.130.0`,
   the roles a module now owns also held kernel commands (`/create`, `/status`, `/adopt`, `/journal`,
   `/run-analysis`, `/rule`, `/freeze`, `/migrate-definition`, `/reconcile`). Give a person who writes artifacts the
   Contributor role, one who changes rules the Rule Steward role, and one who syncs and shares the Release Manager
   role. Then remove those kernel grants from the module roles in the provider. Provisioning never removes them.
5. **Judgment:** if `IAM/gates.json`, `IAM/landing.json` or a `WORKFLOW-` names a role dropped in step 1, `catalyst
   check` fails on it. Rename the role there, or add it back as the criterion's own role.
