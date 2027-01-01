# 36 — A security module that runs existing scanners (2026-12-30)

A process module, `catalyst-security`, whose only purpose is to have existing
tools check what a project produces: its code, what it publishes, and the AI
models it uses. catalyst writes no scanner. It decides what is scanned and when,
records the findings, and leaves the decisions to people.

> **Status: built (2026-12-30), not released.** The module is in
> [`catalyst-security`](https://github.com/cantica-tech/catalyst-security); it
> waits for kernel 0.143.0, the first with command groups. This document says
> what was built, and why where that differs from the proposal; §11 lists what is
> left. §8 reports the trial as it was run. Builds on designs `25` (approval
> gates), `33` (landing) and `35` (pull requests as gates).

## 1. The request

- A module that only uses existing tools to analyse outputs, code or anything
  else, continuously, for vulnerabilities and security problems.
- Commands of the form `catalyst security …`.
- Published data counts as much as code: privacy, customer protection, trade
  secrets.
- No scanner of our own: use what exists, open source first.
- Check that the models in use are authorized where the project runs.
- One interface: tools are chosen in a simple YAML setting, and every tool
  follows the same interface, whichever is chosen.
- Red and black lists.

## 2. What exists, and what is ours

| Existing tools do | catalyst does |
| --- | --- |
| Detect: every rule, pattern and vulnerability list | Say what is scanned, by which tools, and when |
| Run several scanners and merge their reports | Turn a report into findings, matching those already known |
| Compare an inventory with a policy | Hold the policy, and who may change it |
| Report in SARIF, the common format | Block a pull request or a publication; record who accepted a risk, and until when |

A tool can join only if it fits the interface of §3, runs without sending content
away, and has a licence that lets every catalyst user run it. Replacing a tool
then changes a setting, not the module's code.

## 3. The tools

| Check | Tool | Licence | Notes |
| --- | --- | --- | --- |
| Code | Opengrep | LGPL-2.1 | Two MIT-licensed rules to start with; the choice of rules matters most (§8) |
| Secrets | Betterleaks | MIT | The files and the whole git history |
| Dependencies | OSV-Scanner | Apache-2.0 | Uses a downloaded vulnerability list |
| Build workflows | zizmor | MIT | |
| AI models | Opengrep, with the module's list of model names | LGPL-2.1 | §6 |
| Listed terms | Betterleaks, with rules made from the project's list | MIT | |
| Personal data, hidden metadata | Ferret Scan | Apache-2.0 | Also reads the text of documents for the other tools, and can check secrets |
| Container images | Trivy | Apache-2.0 | Packages, and how the image is built (§5) |

Every tool is one pinned program, checked by its SHA-256.

Proposed, then left out:

| Tool | Why |
| --- | --- |
| Automated Security Helper (ASH) | The module starts the scanners itself: one interface, not two, and no older Ferret Scan |
| detect-secrets, Gitleaks, Grype with Syft | Another tool already does it |
| Presidio | Betterleaks finds listed terms without a Python installation |
| ExifTool | Ferret Scan reads the metadata |
| ai-bom | It named no model in the trial's repositories (§6) |
| conftest | The module compares names with its own lists |
| Checkov | No check of infrastructure files yet |
| Snyk Agent Scan | Sends content to its vendor |
| TruffleHog, MegaLinter | AGPL-3.0, to be reviewed before any use |

Scanners that need a language model as judge may advise but never block, and may
use only an authorized model (§6). None is used.

### One interface for every tool

`catalyst security` never calls a tool by name. It works through one interface,
and a short YAML file, the **tool definition**, says how a given tool fulfils it.

| The interface asks | The definition answers |
| --- | --- |
| What can you check? | `checks`: `code`, `secrets`, `dependencies`, `workflows`, `models`, `terms`, `personal-data`, `metadata`, `image-packages`, `image-build` |
| Are you installed, and are you the right one? | `version`, and one `sha256` per system |
| Scan this | `run`: the command, with `{target}` and `{report}` filled in |
| Did you finish? | `exit`: what each exit code means; an unlisted code means "did not finish" |
| What did you find? | `report`: the format, always turned into SARIF before anything reads it |
| How serious is it? | `severity`: the tool's own words mapped to critical, high, medium, low |

```yaml
# tools/osv-scanner.yaml, inside the module's program (shortened)
tool: osv-scanner
checks: [dependencies]
version: 2.8.1
sha256: { darwin-amd64: "…", linux-amd64: "…" }
run: [osv-scanner, scan, source, --offline, --format, sarif, "{target}"]
exit: { 0: done, 1: done, 128: nothing }   # findings are read from the report
report: { format: sarif, from: stdout }
severity: { from: security-severity }
data: { name: osv, max_age: 24h }
```

The definitions are part of the program, not files beside it: they say what runs
on a person's machine, so trusting the program covers them, and no shared setting
can add a command. The project's own setting, kept in the criterion, only
chooses:

```yaml
# security/security.yaml
use:
  code: [opengrep]
  secrets: [betterleaks]        # or [ferret-scan], or both: nothing else changes
  dependencies: [osv-scanner]
  workflows: [zizmor]
  models: [opengrep]
  terms: [betterleaks]
  personal-data: [ferret-scan]
  metadata: [ferret-scan]
  image-packages: [trivy]
  image-build: [trivy]
block: { new: high, secrets: always }
```

- **Swapping a tool is one line.** Findings, commands, the gate and the lists stay
  the same. Several tools may serve one check; results that name the same place
  and problem become one finding.
- **Adding a tool is one definition**, tested against a sample with a known
  problem and one without.
- **A tool that cannot write SARIF names a converter.** This is the only code a
  tool may need: it changes the format and judges nothing.

The interface has to do this work, because the tools agree on the format and on
little else. In the trial (§8), with SARIF output, zizmor and Ferret Scan exited `0`
with findings and OSV-Scanner exited `1`; Ferret Scan marked all 87 results
`error`, whatever its confidence; and only OSV-Scanner and Ferret Scan gave a
result a stable fingerprint. Opengrep, zizmor, OSV-Scanner, Ferret Scan, ai-bom
and conftest wrote valid SARIF; Betterleaks did not. Betterleaks, Ferret Scan and
Trivy have a converter: the last two write SARIF that leaves out what the module
needs.

### Red and black lists

The lists say what the project refuses, whichever tool notices it.

| List | Meaning | Effect | Who can let it through |
| --- | --- | --- | --- |
| **Black** | Never | Always blocks | Nobody: the entry itself must be changed |
| **Red** | Not without a person's decision | Blocks until accepted | The Security Officer, with a reason and an end date |
| *On neither* | The usual rules apply | By severity | As in §7 |

```yaml
# lists.yaml, in the criterion
models:
  allowed: ["claude-*"]          # any other model is then red
  black: ["*-preview"]
packages:
  black: ["npm:event-stream@3.3.6"]
licences:
  red: ["AGPL-3.0-*"]
terms:                           # checked in publications, never printed
  black: ["<customer name>"]
  red: ["<unreleased product>"]
destinations:                    # where a publication may go
  black: ["pastebin.com"]
tools:
  black: ["snyk-agent-scan"]
```

- **Black wins** over red, over an accepted risk and over an environment that
  allows the thing.
- **`unlisted`** sets what happens to something on no list: `allow` by default,
  `red` for models once `allowed` has an entry (§6).
- **A refusal is decided on in the list itself**, under `accepted`, with a reason
  and an end date at most a year away; a later one does not count. It may be
  renewed. It never becomes a finding.
- **Every change is journaled**, with who and why. Only the Security Officer
  changes the lists; an agent may propose an entry.
- **Applied today:** `tools`, `models`, `terms` and `destinations`. While
  `packages` or `licences` has an entry, a scan says it is incomplete.
- **Not built:** lists shared by an organization and stacked under the project's.

## 4. The commands

| Command | What it does |
| --- | --- |
| `catalyst security setup` | Shows every download, then installs the pinned tools once agreed |
| `catalyst security scan [path] [--changed]` | Scans the project, one path, or only what changed; `--record` keeps the findings |
| `catalyst security publish-check <path>` | Checks the exact files about to be published (§5) |
| `catalyst security gate [<base>..<head>]` | Checks a pull request, and stops it for what it brings (§7) |
| `catalyst security watch` | The daily check of the project and the released images, with today's lists |
| `catalyst security released` | Lists the released images `watch` checks; `--end` stops one that is no longer supported |
| `catalyst security models` | Lists the models in use, and whether each is authorized (§6) |
| `catalyst security tools` | Lists the tools chosen for each check, their versions, and whether each one works here |
| `catalyst security lists` | Shows the red and black lists |
| `catalyst security findings` | Lists open findings, most severe first |
| `catalyst security triage <id>` | Records a person's decision on a finding |

Exit codes: `0` complete, nothing to block on; `1` the scan did not complete;
`2` blocking findings; `3` catalyst is asking, as everywhere.

### The kernel feature this needed

A module could not add `catalyst <group> …`: the commands were fixed in the
kernel. The kernel may not name a module, so the feature, built as REQ-000152, is
general:

- A module's manifest declares a **command group** and the program behind it: one
  file the module ships.
- `catalyst <group> …` starts that program from the project's root and passes on
  its exit code. A group may not reuse the name of a kernel command or of another
  module's group.
- This lets a module run code on the user's machine, which none did before, and a
  colleague receives that code through a shared criterion without installing
  anything. So each machine is asked once before the program first runs, and again
  whenever its checksum changes (`catalyst module trust`).

The program behind `catalyst security` is thin: it starts the tools, reads their
reports, and records findings through the catalyst CLI. It detects nothing.

## 5. What is published

Code scanners do not see a leaked customer name or an unreleased plan. The
publication check looks for them where they leave.

- **It checks the output, not the source**: the built site, the PDF, the package,
  the release archive. Metadata and generated pages exist only there.
- **Each publication has an audience**: public, customers, or internal. The
  audience sets what blocks.
- **It opens what it is given**: archives inside archives, and Word, Excel,
  PowerPoint and PDF documents. A file no tool can read makes the check
  incomplete, unless the settings name its kind.

| Concern | Checked by | Blocks for the public |
| --- | --- | --- |
| Personal data | Ferret Scan | Yes, unless the person or address is on the project's list of public contacts (`contacts`) |
| Customer names | Betterleaks with the red and black lists of terms (§3) | Yes |
| Trade secrets, unreleased work | The same lists; Ferret Scan's confidentiality markings | Yes |
| Secrets | The secret scanners | Always, for every audience |
| Hidden metadata | Ferret Scan | Author and location: yes; software: listed |

**The lists of confidential terms are themselves confidential.** They live in the
criterion, never in the project, and no log or report prints a matched term: a
message gives its number.

No tool recognizes a trade secret nobody has listed. A clean result means "none
of the known terms or patterns", and the command says so. For the public, a
person still approves the first publication of each kind.

### Container images

An image is a publication too, and one that goes stale: a flaw found next month
is in the image released today.

1. **Build** every architecture that ships, without pushing.
2. **Check** each one: system and language packages, secrets, and how the image is
   built.
3. **Decide**, and stop here when something blocks.
4. **Push the bytes that were checked**, named by digest. Building again could give
   a different image. Images attached to a release as files count as well.
5. **Keep** the list of what the image contains (SBOM) in the criterion:
   `publish-check --release <version>`.
6. **Check released images again** every day (`watch`), from that list. The image
   is not needed: on a real one, both gave the same 469 flaws.

- **It works without a pipeline.** `publish-check` takes an image as its path, so a
  project that releases from a person's machine has the same check.
- **Every layer is read.** A file that a later layer deletes still reaches whoever
  pulls the image.
- **What blocks:** a critical or high flaw that a newer version fixes, and a system
  that no longer gets fixes. A flaw without a fix is listed, with no due date: its
  days start when a fix appears, and `watch` then says `fix available`.
- **How an image is built is its own check**, listed and not blocking unless the
  project says so: a process running as root, for example. A base image named
  without its digest and a download without a checksum are not reported: the image
  does not say it.
- **The system's own files** gave many false secrets. There, only a secret of a
  known shape blocks; a word like `password` beside a value is counted.
- **Tool:** Trivy. On the same image OSV-Scanner was slower, did not say what is
  fixed, and wrote a report that looked whole after it stopped for a missing list.
  Trivy's releases were tampered with in March 2026: the pinned version is later,
  and the signed build statement of its macOS file was verified.

## 6. Authorized models

The module does not decide which models are allowed: it reads what the environment
already authorizes, and lets the project restrict it further.

1. **Read** the lists that exist: the project's `models` in `lists.yaml`, and
   Claude Code's managed settings on the machine (`availableModels`,
   `availableModelsMatch`, `deniedModels`), by Claude Code's own matching rules.
2. **Both must agree**: a model is authorized only if every list that speaks about
   it allows it, and the black list (§3) never does. The managed settings speak
   about Claude models only, and the project cannot let through what they refuse.
   With no list at all, the answer is "not known", never "all allowed".
3. **Compare** with the models the project's files name: in code, settings, build
   files and agent files. One entry covers a model's name at every provider.

| Where a model is used | How it is seen |
| --- | --- |
| The project's code and settings | Opengrep, with the module's list of model names |
| The project's agent files (`.claude/`, agents, skills, commands) | The same, short names such as `opus` included |
| The security tools themselves | None uses a model |
| Agent sessions started by catalyst | Not checked yet: `catalyst agent run` receives the model's name |

**Why not ai-bom.** It named no model in the eleven repositories of the trial.
Opengrep, already pinned, named nine there in under 5 seconds, with no false one
seen. AIROM, a newer inventory tool, has one main author and is little known, so
it was not tried.

**What it cannot see:** a model chosen while the program runs, or a family missing
from the module's list of names; names in documents are left out on purpose.
Settings that Anthropic's servers deliver to Claude Code, a model gateway's list
and other agents' settings are not read. A build machine usually has no managed
settings, so there only the project's list decides.

This reports and blocks changes; it does not stop a call as it happens. Only the
gateway or the agent's managed settings can.

## 7. Records and rules

| Entity | Holds |
| --- | --- |
| Scan target | What is scanned, by which tools, when, and for which audience |
| Finding | Tool, rule, severity, place, first seen, state, due date; never a secret's value |
| Role: Security Officer | Accepts risks, and changes the tools, the terms and the model policy |

- **A scan that did not finish is never clean.** A missing tool, an unreadable
  file or an outdated vulnerability list gives `1` and names what was not checked.
- **One finding, one record.** A repeated result updates the finding it matches. A
  finding that disappears is closed by a complete scan only.
- **Only a person accepts a risk**, with a reason and an end date. An agent may
  propose a fix or call a finding false; it never accepts one. The end is at most
  90 days away for a critical or high finding, a year for the others; a later date
  does not count, however it was written.
- **Blocking starts with what is new.** New critical and high findings block.
  Older ones are listed with a due date, and block nothing when it passes. A secret nobody has decided on always
  blocks.
- **Findings stay private.** A public repository's build log shows counts only;
  the details go to the criterion.
- **Nothing is uploaded.** The tools run without network access on macOS, and on
  Linux where the system allows it; elsewhere they are told to stay offline, and
  the scan says so. Vulnerability lists are downloaded whole, beforehand, so no request says what a project uses.
  No provider is asked whether a leaked secret still works.
- **Tools are pinned by checksum.** They read everything a project has, and a
  widely used scanner's releases were compromised in March 2026. A new version
  is a reviewed change.

### A pull request, and every day

`gate` reads the files of the pull request's last commit from git, never from
someone's folder, and every commit it adds. It compares what it finds with the
commit the pull request starts from: what was there before is listed and stops
nothing, except an undecided secret and a black-listed model. It records nothing.
The settings, lists and decisions come from the criterion, so a pull request
cannot change how it is judged.

`watch` checks the project, its whole history and the released images. It says
what changed, what is overdue, and which decisions end within 14 days.

The module's `docs/github-actions.yml` runs both on GitHub, as a build job of its
own that the host can require. Its log shows counts only. The kernel's gate rules
only check citations and states, and needed no change for this.

## 8. What the trial showed

This is the trial as it was run, before the tools of §3 were settled.

On 2026-12-30 the tools ran on local copies of the eleven catalyst repositories,
without network access. Nothing was uploaded. This repository is public, so only
counts are given.

| Tool | Reported | What it means |
| --- | --- | --- |
| OSV-Scanner | 181 advisories in 30 packages | Matches by version are reliable, but most concern development tools |
| Betterleaks | 32 possible secrets in the complete history | On review, none is a real secret: test values, checksums, setting names |
| zizmor | 6 | One cause for five of them: a shared workflow pinned by tag, not by commit |
| Opengrep, all community rules | 1,115 | About half only note that a file mentions an AI product; 313 are about translation |
| Ferret Scan | 59 high-confidence results out of 1,880 | A few real contact addresses; the rest are examples, checksums and code |
| Presidio, all detectors | Thousands, in 40 documents | Unusable on technical text: version numbers read as places, products as people |
| ExifTool | 5 documents with creator data | Names the software only, no author |
| ai-bom | 28 components | See below |

Lessons:

1. **Choose rules, not just tools.** With every rule on, real findings disappear.
   Start with a short list and add to it. The community Opengrep rules are also no
   longer maintained and their licence forbids selling a product built on them, so
   each rule set needs its own licence check. ASH's bundled rules, with a small
   MIT-licensed set, reported nothing on the two repositories tried.
2. **Presidio is for listed terms.** Its general detection of names stays off.
3. **An unfinished scan can look clean.** Betterleaks first reported no leaks on
   two repositories whose history it had not fully read. ASH does this well: it
   refused to pass while scanners were missing.
4. **"Development only" does not mean "not shipped".** A desktop application's
   runtime can be declared as a development dependency and still reach every user.
   Each target must say what it ships.
5. **The model inventory is partial.** In a small test ai-bom found the two hosted
   models and missed a local embedding model. It also cannot see a model chosen
   when the program runs, and it named frameworks that a project only mentions.
   The conftest policy correctly refused the model that was not authorized. In the
   eleven repositories themselves, ai-bom named no model.
6. **Cut the network, do not trust an "offline" option.** Presidio tried to
   download a list of domain names on its own.

## 9. Agreed

1. New critical and high findings, and any secret, block; older ones are listed.
2. Public build logs show counts only.
3. The first version scans on demand, on pull requests and daily. Scanning while
   an agent writes comes later, and needs a second kernel feature.
4. A trial comes before the record formats.

## 10. Decided by the owner on 2026-12-31

| Question | Decision |
| --- | --- |
| Who is the first Security Officer? | The owner, until someone else is named |
| How long before an older finding is due? | Critical 7 days, high 30, medium 90, low none; overdue is reported and blocks nothing |
| What blocks when no model list exists? | Nothing; every scan says "not known" |
| May an accepted risk be renewed? | Yes, by a person, any number of times; each time for at most 90 days when critical or high, a year otherwise |
| How long may a red entry be let through? | At most a year at once, any number of times |
| Which released images are checked again? | Every version kept, until a person ends its support |
| Does a flaw with no fix available block an image? | No: it is listed, and is due only once a fix exists |

## 11. Steps

| Step | State |
| --- | --- |
| Kernel: command groups declared by a module | Built; ships with kernel 0.143.0 |
| The tool interface, lists, records, `setup`, `scan`, `findings`, `triage` | Built |
| Publications: audiences, terms, personal data, metadata, container images | Built |
| Pull requests and the daily check: `gate`, `watch`, `released` | Built, not in use yet; first on catalyst's own repositories, reporting without blocking until the noise is acceptable |
| AI models: `models` | Built |
| The lists of packages and licences | Not built |
| Release the module, once kernel 0.143.0 is out | Not done |
| Later: scanning while an agent writes; infrastructure files; the model of each agent session | Not built |
