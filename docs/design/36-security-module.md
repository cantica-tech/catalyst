# 36 — A security module that runs existing scanners (2026-12-30)

A process module, `catalyst-security`, whose only purpose is to have existing
tools check what a project produces: its code, what it publishes, and the AI
models it uses. catalyst writes no scanner. It decides what is scanned and when,
records the findings, and leaves the decisions to people.

> **Status: proposed (2026-12-30); nothing is built.** The owner approved the
> direction, the four choices in §9 and a trial, reported in §8. §10 lists what
> is still to decide. Builds on designs `25` (approval gates), `33` (landing) and
> `35` (pull requests as gates).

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

| Area | Tool | Licence | Notes |
| --- | --- | --- | --- |
| Running the scanners | Automated Security Helper (ASH) | Apache-2.0 | Runs the code, secret, infrastructure and workflow scanners below, merges their reports, works offline |
| Code | Opengrep | LGPL-2.1 | The engine is sound; the choice of rules matters most (§8) |
| Secrets | detect-secrets or Gitleaks through ASH; Betterleaks beside it | Apache-2.0, MIT, MIT | Must read the whole git history |
| Dependencies | Grype through ASH, or OSV-Scanner beside it | Apache-2.0 | Both can use a downloaded vulnerability list |
| Container images | Trivy, or Grype with Syft | Apache-2.0 | See §5; not part of the trial |
| Build workflows | zizmor through ASH | MIT | |
| Infrastructure files | Checkov through ASH | Apache-2.0 | Only where a project has such files |
| Publications | Ferret Scan | Apache-2.0 | Personal data, secrets, confidentiality markings, document and image metadata; offline, hides the values it finds |
| House terms, names | Presidio | MIT | Only with a list of the project's own terms (§8) |
| File metadata | ExifTool | GPL-3.0 or Artistic | Author, location and software left in documents and images |
| Models | ai-bom, then conftest (Open Policy Agent) | Apache-2.0 | One lists the models, the other compares the list with the policy |

Left out: Snyk Agent Scan (sends content to its vendor), and TruffleHog and
MegaLinter (AGPL-3.0, to be reviewed before any use). Scanners that need a
language model as judge may advise but never block, and may use only an
authorized model (§6).

ASH's Ferret Scan plugin accepts versions from 2.4.5 to before 2.6, older than
the current 2.9. Until that changes, the module runs Ferret Scan beside ASH.

### One interface for every tool

`catalyst security` never calls a tool by name. It works through one interface,
and a short YAML file, the **tool definition**, says how a given tool fulfils it.

| The interface asks | The definition answers |
| --- | --- |
| What can you check? | `checks`: `code`, `secrets`, `dependencies`, `workflows`, `infrastructure`, `images`, `publication`, `metadata`, `models` |
| Are you installed, and are you the right one? | `version`, and one `sha256` per system |
| Scan this | `run`: the command, with `{target}` and `{report}` filled in |
| Did you finish? | `exit`: what each exit code means; an unlisted code means "did not finish" |
| What did you find? | `report`: the format, always turned into SARIF before anything reads it |
| How serious is it? | `severity`: the tool's own words mapped to critical, high, medium, low |

```yaml
# tools/osv-scanner.yaml, shipped with the module
tool: osv-scanner
checks: [dependencies]
version: 2.8.1
sha256: { darwin-amd64: "…", linux-amd64: "…" }
run: [osv-scanner, scan, source, --offline, --format, sarif, "{target}"]
exit: { 0: clean, 1: findings, 128: nothing-to-scan }
report: { format: sarif, from: stdout }
severity: { from: security-severity }
data: { name: osv, max_age: 24h }
```

The project's own setting, kept in the criterion, only chooses:

```yaml
# security.yaml
use:
  code: [opengrep]
  secrets: [betterleaks]
  dependencies: [osv-scanner]   # or [grype]: nothing else changes
  publication: [ferret-scan, presidio]
  metadata: [exiftool]
  models: [ai-bom]
block: { new: high, secrets: always }
```

- **Swapping a tool is one line.** Findings, commands, the gate and the lists stay
  the same. Several tools may serve one check; results that name the same place
  and problem become one finding.
- **Adding a tool is one definition**, tested against a sample with a known
  problem and one without. A definition that misses the first, or reports the
  second, is refused.
- **A tool may be a bundle.** ASH runs several scanners and merges their reports,
  so it is one definition serving several checks, not the interface itself. This
  keeps it replaceable too.
- **A tool that cannot write SARIF names a converter.** This is the only code a
  tool may need: it changes the format and judges nothing.

The interface has to do this work, because the tools agree on the format and on
little else. In the trial, with SARIF output, zizmor and Ferret Scan exited `0`
with findings and OSV-Scanner exited `1`; Ferret Scan marked all 87 results
`error`, whatever its confidence; and only OSV-Scanner and Ferret Scan gave a
result a stable fingerprint. Opengrep, zizmor, OSV-Scanner, Ferret Scan, ai-bom
and conftest wrote valid SARIF; Betterleaks, Presidio and
ExifTool need a converter.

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
  unlisted: red                  # black makes the authorized list the only way in
  black: ["*-preview"]
  red: ["ollama:*"]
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
  `red` for models once some list of authorized models exists (§6).
- **Lists can be stacked**: organization, then project. A project can add entries
  or make one stricter, never remove or relax the organization's.
- **Every change is journaled**, with who and why. Only the Security Officer
  changes the lists; an agent may propose an entry.
- **Existing tools do the matching**: conftest for models, packages, licences,
  tools and destinations; Presidio for terms.

## 4. The commands

| Command | What it does |
| --- | --- |
| `catalyst security setup` | Proposes tools and targets for this project, then installs the pinned tools once agreed |
| `catalyst security scan [path] [--changed]` | Scans the project, one path, or only what changed |
| `catalyst security publish-check <path>` | Checks the exact files about to be published (§5) |
| `catalyst security models` | Lists the models in use against those authorized (§6) |
| `catalyst security tools` | Lists the tools chosen for each check, their versions, and whether each one works here |
| `catalyst security lists` | Shows the red and black lists; `lists add` and `lists remove` change them |
| `catalyst security findings` | Lists open findings, most severe first |
| `catalyst security triage <id>` | Records a person's decision on a finding |
| `catalyst security gate` | Scans for a pull request and gives the result the host requires |
| `catalyst security watch` | The daily scan, with a fresh vulnerability list |

Exit codes: `0` complete, nothing to block on; `1` the scan did not complete;
`2` blocking findings; `3` catalyst is asking, as everywhere. ASH uses `3` for a
configuration error, which the module reports as `1`.

### The kernel feature this needs

`catalyst <group> …` cannot be added by a module today: the commands are fixed in
the kernel, and a module has no field for one. The kernel may not name a module,
so the feature is general:

- A module's manifest declares a **command group** and the program behind it: one
  file the module ships.
- `catalyst <group> …` starts that program from the project's root and passes on
  its exit code. A group may not reuse the name of a kernel command or of another
  module's group.
- This lets a module run code on the user's machine, which none does today, and a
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
- **Each publication has an audience**: public, named customers, or internal. The
  audience sets what blocks.

| Concern | Checked by | Blocks for the public |
| --- | --- | --- |
| Personal data | Ferret Scan | Yes, unless the person or address is on the project's list of public contacts |
| Customer names and data | Presidio with the red and black lists of terms (§3) | Yes |
| Trade secrets, unreleased work | The same lists; Ferret Scan's confidentiality markings | Yes |
| Secrets | The secret scanners | Always, for every audience |
| Hidden metadata | ExifTool, Ferret Scan | Author and location: yes; software: listed |

**The lists of confidential terms are themselves confidential.** They live in the
criterion, never in the project, and no log or report prints a matched term.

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
5. **Record** the report and the list of what the image contains (SBOM).
6. **Check released images again** every day, against the fresh vulnerability list.

- **It works without a pipeline.** `publish-check` takes an image as its path, so a
  project that releases from a person's machine has the same check.
- **How an image is built is its own check.** A base image named by tag only, a
  download without a checksum, a process running as root and build tools left in
  the image match no vulnerability list.
- **Tools:** Trivy covers all of it in one; Grype with Syft covers the packages and
  the SBOM. Neither has been tried on an image yet.

## 6. Authorized models

The module does not decide which models are allowed: it reads what the environment
already authorizes, and lets the project restrict it further.

1. **Read** the lists that exist: the agent's managed settings (for Claude Code,
   `availableModels` and `deniedModels`), the organization's model gateway, and
   the project's policy in the criterion.
2. **Intersect** them: a model is authorized only if every list present allows it,
   and the black list (§3) never does.
   With no list at all, the answer is "not known", never "all allowed".
3. **Compare** with what is used, in three places:

| Where a model is used | How it is seen |
| --- | --- |
| The project's code and settings | ai-bom's inventory, checked by conftest |
| Agent sessions started by catalyst | `catalyst agent run` already receives the model's name for each session |
| The security tools themselves | Any tool with a language-model judge; none is on by default |

This reports and blocks changes; it does not stop a call as it happens. Only the
gateway or the agent's managed settings can, so `setup` says when neither is
present.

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
  propose a fix or call a finding false; it never accepts one.
- **Blocking starts with what is new.** New critical and high findings and any
  secret block a pull request. Older ones are listed with a due date.
- **Findings stay private.** A public repository's build log shows counts only;
  the details go to the criterion.
- **Nothing is uploaded.** The tools run without network access. Vulnerability
  lists are downloaded whole, beforehand, so no request says what a project uses.
  Asking a provider whether a leaked secret still works is off by default.
- **Tools are pinned by checksum.** They read everything a project has, and a
  widely used scanner's releases were compromised in March 2026. A new version
  is a reviewed change.

The pull-request gate is a build job of its own, required by the host. The
kernel's gate rules only check citations and states, and need no change for this.

## 8. What the trial showed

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

Lessons, each reflected above:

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
   The conftest policy correctly refused the model that was not authorized.
6. **Cut the network, do not trust an "offline" option.** Presidio tried to
   download a list of domain names on its own.

## 9. Agreed

1. New critical and high findings, and any secret, block; older ones are listed.
2. Public build logs show counts only.
3. The first version scans on demand, on pull requests and daily. Scanning while
   an agent writes comes later, and needs a second kernel feature.
4. A trial comes before the record formats.

## 10. To decide

| Question | Proposal |
| --- | --- |
| Where does the module live? | Its own public repository, `catalyst-security`, like the other modules |
| Who is the first Security Officer? | The owner, until someone else is named |
| How long before an older finding is due? | Critical 7 days, high 30, medium 90, low none |
| What blocks when no model list exists? | Nothing; the report says "not known" and `setup` asks for a list |
| May an accepted risk be renewed? | Yes, by a person, for at most 90 days each time |
| Which released images are checked again? | The latest, and every version still supported |
| Does a flaw with no fix available block an image? | No: it is listed, with a due date |

## 11. Steps

1. **Kernel:** command groups declared by a module, with the question at install.
2. **Module:** the tool interface and its first definitions, the red and black
   lists, entities, role and rules; `setup`, `tools`, `lists`, `scan`, `findings`,
   `triage`.
3. **Pull requests and the daily scan:** `gate` and `watch`, first on catalyst's
   own repositories, reporting without blocking until the noise is acceptable.
4. **Publications:** container images, audiences, the list of terms, `publish-check`.
5. **Models:** the lists read from the environment, `models`.
6. **Later:** scanning while an agent writes.

Steps 4 and 5 do not depend on each other.
