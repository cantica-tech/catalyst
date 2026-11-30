# 0.127.0 — catalyst-users started and its starts logged; the monitor reads a named branch

From `0.126.0` to `0.127.0` (REQ-000130, REQ-000129).

## What changes

- **Starting catalyst-users** (fw-IDENTITY-000018): `catalyst identity start [--dir <checkout>] [--issuer <url>]
  [--wait <s>] [--last]` runs catalyst-users' `docker compose up -d` in its checkout, waits for its realm, and logs
  every start in `$CATALYST_HOME/services/catalyst-users/logs/runs.log`, one JSON line each, the last the latest. A
  start made by hand is logged as observed (its command null) by `identity start` and `identity status`. It needs no
  deployment, and writes nothing into a criterion or a project.
- **The monitor reads a named branch** (STEP-000170): `catalyst monitor` requires `--branch <b>`, fetches it first
  (`--no-fetch` reads it as it is on this machine), and onboards that branch's new commits.

## Steps

Mechanical, by `catalyst sync apply`: nothing. No file in a project or a criterion changes.

1. **Judgment:** a scheduled or scripted `catalyst monitor` without `--branch` now stops with a usage error: name the
   branch the source is monitored on (`catalyst monitor --branch development`, for example).
2. **Judgment:** whoever starts catalyst-users on a machine may use `catalyst identity start --dir <checkout>` once;
   later starts find the checkout in the runs log. A start by hand is still logged, as observed.
