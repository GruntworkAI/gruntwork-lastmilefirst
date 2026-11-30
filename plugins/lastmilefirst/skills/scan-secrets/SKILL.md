---
name: scan-secrets
description: Scan repositories for secrets, credentials, and sensitive data. Includes pre-commit and pre-push hooks, repo auditing, public repo awareness, and custom secret format libraries.
---

# Scan Secrets

Detect secrets and credentials in git repositories before they become incidents. Combines gitleaks with custom format libraries and public repo awareness.

## Prerequisites

| Tool | Required | Install |
|------|----------|---------|
| **gitleaks** | Yes (v8.19.0+) | `brew install gitleaks` |
| **gh CLI** | For audit/visibility | `brew install gh && gh auth login` |
| **Python 3.9+** | Yes | Ships with macOS |

Check prerequisites before first use:
```bash
gitleaks version && gh auth status && python3 --version
```

## Usage

| Command | Mode | What It Does |
|---------|------|--------------|
| `/run-scan-secrets` | Scan current repo | Full git history scan with merged format rules |
| `/run-scan-secrets --all` | Scan workspace | Walk ~/Code finding all git repos, scan each |
| `/run-scan-secrets --audit` | Audit current repo | .gitignore gaps, dangerous files, visibility check |
| `/run-scan-secrets --audit --github` | Audit GitHub account | List all public repos, flag suspicious names |
| `/run-scan-secrets --audit --github --deep` | Audit GitHub account, per repo | Adds the per-call checks on every listed repo (about eight API calls per repo) |
| `/run-scan-secrets --audit --skip-pull-refs` | Audit without the pull request check | The same audit, without fetching a public repo's pull request refs |
| `/run-scan-secrets --audit --propose` | Audit plus proposed changes | Itemized list of GitHub setting changes and local changes (such as `.gitignore` patterns) with a consequence each; applies nothing |
| `/run-scan-secrets --apply <id> [<id>...]` | Apply named changes | Fresh audit, applies exactly the named items, re-reads, prints before and after |
| `/run-scan-secrets --install-hooks` | Install hooks | Global pre-commit and pre-push hooks via core.hooksPath |
| `/run-scan-secrets --uninstall-hooks` | Remove hooks | Remove both hooks and restore the previous hook config |
| `/run-scan-secrets --add-format` | Add custom format | Interactive: add org-specific secret pattern |
| `/run-scan-secrets --list-formats` | List format rules | Show all active rules with source |
| `/run-scan-secrets --update-formats` | Update common rules | Refresh plugin-shipped rules (preserves org rules) |

`--pre-commit` and `--pre-push` are the modes the installed hooks call. They are not meant to be run by hand.

## Mode Details

### Default: Scan Current Repo

Scans full git history of the current repository using gitleaks' built-in default rules plus merged custom format rules.

**Steps:**
1. Check repo visibility: the declared value (`git config lastmilefirst.visibility`) first, then `gh repo view`
2. If PUBLIC: show warning banner, bump all finding severities
3. Load merged config: gitleaks default rules (`useDefault`) + custom rules (common + org)
4. Run `gitleaks git` with `--redact` on full history
5. Apply the visibility policy (see [Rule kinds and what blocks](#rule-kinds-and-what-blocks))
6. Display findings, blocking ones first and WARNING rows last
7. Update overwatch `last_secret_scan` timestamp

Exit code 1 means at least one blocking finding. Warnings alone exit 0.

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py
```

### `--all`: Scan All Workspace Repos

Walks `~/Code/<org>/<repo>` finding git repos, and one level further inside a
client directory (`~/Code/<org>/<client>/<repo>`), then scans each. A client
directory is one marked `type: client`; see
[Workspace Markers](../organize-orgs/SKILL.md#workspace-markers). Each repo's
scan is recorded under its path relative to `~/Code/`, which is the key
Overwatch reads. A client directory that is itself a repo (a layout mistake
Overwatch warns about) is still scanned, as `<org>/<client>`. If the workspace
layout loader cannot be imported, the walk falls back to `~/Code/<org>/<repo>`
only and prints a line saying client directories are not being descended.

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --all
```

### `--audit`: Repo Hygiene Audit

Checks a single repo for:
- **Visibility**: Public vs private (via gh CLI)
- **GitHub protections**: whether GitHub's own secret scanning and push protection are enabled
- **Per-call checks**: rulesets on the default branch and release tags, Dependabot alerts, Actions policy, workflow token, webhooks, deploy keys (see the posture section below)
- **.gitignore coverage**: Checks for the 14 secret-file patterns: `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.keystore`, `*.tfstate`, `*.tfstate.*`, `terraform.tfvars`, `terraform.tfvars.*`, `*.credentials`, `credentials.json`, `service-account*.json`. `--apply gitignore-patterns` adds the missing ones.
- **Dangerous committed files**: Searches git history for files matching the same 14 patterns at any depth. Placeholder files whose name ends in `.example`, `.sample`, or `.template` (e.g. `.env.example`) are committed on purpose and never listed
- **Pull request refs** (public repos only): the commits GitHub still serves through old pull requests, scanned for secrets (see below)

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --audit
python3 ${SKILL_DIR}/scripts/scan_secrets.py --audit --skip-pull-refs   # without the pull request check
```

### Pull request refs

GitHub keeps a copy of every pull request's commits (a ref named `refs/pull/<number>/head`), and a clone does not download them. So a scan of the clone never sees those commits, and rewriting history to remove a secret from every branch does not remove it from them. A push cannot change them; only GitHub Support can delete them.

In a public repo, `--audit` fetches these copies, along with the repository's own branches and tags on GitHub, into a temporary place (`refs/lmf-audit/`), scans only the commits that no branch or tag of the remote holds, and deletes the temporary copies again, so the clone ends as it started, even when the check fails. GitHub's branches and tags are the reference rather than the clone's, because a clone can hold branches or tags GitHub no longer serves, and those must not hide anything. It never runs in the hooks, in `--all`, or at session start, because it downloads and can be slow. A private or internal repo prints "not checked (repo is not public)" and fetches nothing; unknown visibility prints "not checked (visibility could not be determined)".

The block starts with a counts line: how many pull request refs were fetched, how many commits are on no branch or tag of the remote, and the seconds taken. When something is found, it lists each pull request by number with its commit count and the rule ids that fired. It never prints the matched text, a file path or a line, because the file name of a rewritten commit can itself carry the term. Then it prints the text of a support request to send to GitHub, naming only the refs, and the command to record the request once filed:

```bash
git config --local lastmilefirst.pull-refs-ticket "<date or reference>"
```

With a request recorded, the rows still print (GitHub still serves those commits) and the request text is replaced by a line saying it was recorded. Clear the record with `git config --local --unset lastmilefirst.pull-refs-ticket` after GitHub confirms the deletion. `--skip-pull-refs` leaves the check out. The audit's exit code stays 0 either way.

### `--audit --github`: GitHub Account Audit

Scans your entire GitHub account (personal + orgs):
- Lists all public repos with last push date
- Flags repos with suspicious names (containing "internal", "private", "secret", "config", etc.)
- Shows org repos separately

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --audit --github
python3 ${SKILL_DIR}/scripts/scan_secrets.py --audit --github --deep   # plus per-call checks per repo
```

`--deep` runs the seven per-call checks on every listed repo. That is about eight API calls per repo (the repo read plus seven checks), plus one more per ruleset and one for the selected-actions list where it applies. A running count prints to stderr. On an account with many repos, mind the API rate limit (5,000 calls an hour for an authenticated user).

### `--install-hooks`: Pre-commit and Pre-push Hooks

Installs two global hooks. The pre-commit hook scans staged changes before every commit. The pre-push hook scans the commits being pushed, and on a branch's first push it audits every commit not already on a remote (see the next section). `--uninstall-hooks` removes both. If you installed the hooks before 0.37.0, run `--install-hooks` again: an older install has the pre-commit hook only.

**How it works:**
- Sets `git config --global core.hooksPath` to `~/.claude/lastmilefirst/git-hooks/`, where both hook files live
- The pre-commit hook calls `scan_secrets.py --pre-commit`, which runs `gitleaks git --pre-commit --staged`
- The pre-push hook calls `scan_secrets.py --pre-push`, which reads the refs git passes the hook on stdin
- A blocking finding stops the commit or push and shows the findings; warnings are shown and let it through
- If the repo is public, each commit and push prints a reminder line
- Detects and warns about an existing `core.hooksPath` before overriding, and backs up a hook file it did not write to `<name>.backup`
- If the plugin cannot be found, either hook warns and lets the commit or push through; if the plugin is found but its check scripts are not, the hook says the install looks incomplete

`git commit --no-verify` and `git push --no-verify` skip the hooks. GitHub's push protection (see the posture section below) is the server-side check that cannot be skipped.

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --install-hooks
```

### `--pre-push`: What a Push Scans

Git hands the pre-push hook one line per ref being pushed. What gets scanned depends on whether the remote already has that branch:

| Ref being pushed | What is scanned |
|---|---|
| A branch the remote already has | Only the new commits (`<remote sha>..<local sha>`). If this clone lacks the remote commit (e.g. after a force push over commits never fetched), the scan widens to every local commit not already on a remote rather than scanning nothing |
| A branch the remote does not have yet (a first push) | Every commit reachable from the pushed one that is not already on a remote (on a repo's first push, its whole history), plus the first-push audit below |
| A deleted branch | Nothing |

The scan is `gitleaks git --log-opts <range>` with the same merged rules and the same [visibility policy](#rule-kinds-and-what-blocks) as every other mode. It needs gitleaks 8.19.0 or later, the same minimum as the rest of the skill.

**The first-push audit** runs once per push when any pushed ref is new, which in practice means a new repo's first push after `gh repo create`, or a new branch. On top of that scan it reports:

- gitignore gaps and dangerous committed files (the same checks as `--audit`), as warnings
- the declared visibility against what GitHub reports (table below)
- when GitHub reports the repo as public, its secret-scanning and push-protection posture, as a warning that does not block

| Declared (`lastmilefirst.visibility`) | GitHub reports | Result |
|---|---|---|
| PRIVATE or INTERNAL | PUBLIC | Blocks the push. The scan applied private-repo rules to content that would be public |
| PUBLIC | PRIVATE or INTERNAL | Warning. Public-repo rules were applied, which is stricter than needed |
| PRIVATE | INTERNAL, or the reverse | Warning |
| Declared | `gh` cannot answer | Warning that the declaration was not verified, with the reason |
| Not declared | anything | Not a finding |

The blocked push prints both ways out:

```bash
gh repo edit --visibility private --accept-visibility-change-consequences   # make the repo private
git config lastmilefirst.visibility public                                  # or declare it public and push again
```

On a first push GitHub is asked about the remote being pushed to (falling back to the clone's default repo when that remote is not a GitHub URL or gets no answer). If the pushed remote is public, public-repo rules apply whatever the declaration says. Otherwise the declared value decides the policy, and GitHub's answer is used when nothing is declared. Later pushes resolve visibility the same way the other modes do.

**People findings in a repo marked approvable** are shown grouped by the matched term and asked about on each push, the same way the commit asks, and a public remote ignores the marker. See [Marking a repo approvable](#marking-a-repo-approvable).

**Fails closed.** Hook input that is not four fields per line, a gitleaks run that ends without writing its report, and the five-minute scan timeout all block the push with the reason.

### `--add-format`: Add Custom Format (Interactive)

When user runs this mode, Claude guides them through adding a custom secret format:

1. Ask what kind of secret they want to detect
2. If it is a name, ask whether it names an organization or a person (see below)
3. Help them write the regex pattern
4. Generate the gitleaks TOML rule
5. Write it to `~/.claude/lastmilefirst/secret-formats/org_secret_formats.toml`
6. Verify it works with a test string

**Example interaction:**
```
User: /run-scan-secrets --add-format
Claude: What kind of secret do you want to detect?
User: Our internal API tokens start with "gw_live_" followed by 40 hex chars
Claude: I'll add this rule to your org formats:

[[rules]]
id = "gruntwork-api-token"
description = "Gruntwork internal API token"
regex = '''gw_live_[0-9a-f]{40}'''
tags = ["org", "api-token"]
keywords = ["gw_live_"]
```

**Names: organization or person.** A name is never shipped in the plugin; it
goes in your org rules file, in one of two rules, and which one decides where
it blocks (see [Rule kinds and what blocks](#rule-kinds-and-what-blocks)).
Ask which kind the term is before writing anything:

| The term names | Rule id | Tags | Blocks |
|---|---|---|---|
| An organization (a client's company, a product codename) | `lmf-private-names` | `org`, `public-only`, `private-name` | In public repos only; allowed in private and internal ones |
| A person (a client's staff member, a private individual) | `lmf-private-people` | `org`, `private-name` | In every repo |

Add the term to that rule's regex alternation and keywords. If the rule does
not exist yet, create it in the shape below. (A new org rules file carries
both as commented examples; a file created before 0.37.0 does not, because
the plugin never rewrites it.) With placeholder terms:

```
User: Flag the name Example Org, and also Jane Placeholder who works there
Claude: Example Org is an organization and Jane Placeholder is a person, so
they go in different rules:

[[rules]]
id = "lmf-private-names"
description = "Organization name (allowed in private repos)"
regex = '''(?i)\b(example org)\b'''
tags = ["org", "public-only", "private-name"]
keywords = ["example org"]

[[rules]]
id = "lmf-private-people"
description = "Person's name (blocked in every repo)"
regex = '''(?i)\b(jane placeholder)\b'''
tags = ["org", "private-name"]
keywords = ["jane placeholder"]
```

**Declaring a severity.** gitleaks reports no severity of its own, so a rule
declares one with a `severity-<level>` tag (`severity-low`, `severity-medium`,
`severity-high`, `severity-critical`). A rule without the tag reads MEDIUM.
The public-repo bump still applies on top.

Read the org formats file, append the new rule, and write it back:
```bash
ORG_FILE="$HOME/.claude/lastmilefirst/secret-formats/org_secret_formats.toml"
```

### `--list-formats`: List Format Rules

Shows all active rules from both tiers with source indicator (common vs org).

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --list-formats
```

### `--update-formats`: Refresh Common Rules

Copies the latest `common_secret_formats.toml` from the plugin to the user's format directory. Never touches org rules.

**Run:**
```bash
python3 ${SKILL_DIR}/scripts/scan_secrets.py --update-formats
```

## GitHub Protections (Posture Check)

The content scan asks *"is there a secret in this repo?"*. This asks *"is GitHub's own safety net switched on?"* — a different layer, and one this plugin cannot substitute for:

| Protection | What it does |
|---|---|
| **Secret scanning** | GitHub detects branded credentials and notifies the issuing vendor through the partner program. For many providers that means automatic revocation. |
| **Push protection** | Blocks the push server-side, before the secret reaches the remote. Unlike the pre-commit hook, `--no-verify` cannot get past it. |

Both are **free on public repositories**, and both can be off — repository-level push protection is **disabled by default**.

**Where it appears:**

| Surface | Behavior |
|---|---|
| `--audit` | Full posture block beside the visibility line, including tier-gated fields, then the per-call checks below |
| `--all` | Account-wide pass over every public repo, including ones never cloned |
| Session start | ACTION REQUIRED when the current public repo is missing a protection |

**Repository settings, read from the same API call.** The response that carries the two protections also carries the settings below. They are cached with the posture at session start and printed in `--audit`, but they are policy choices rather than faults, so none of them is alerted on. Each reads **unknown** when the field is absent from the response.

| Setting | Source field(s) | Where it appears |
|---|---|---|
| Merge methods allowed | `allow_squash_merge`, `allow_merge_commit`, `allow_rebase_merge` | `--audit` only, not alerted |
| Auto-merge | `allow_auto_merge` | `--audit` only, not alerted |
| Delete branch on merge | `delete_branch_on_merge` | `--audit` only, not alerted |
| Forking | `allow_forking` | `--audit` only, not alerted |
| Wiki, Discussions, Projects | `has_wiki`, `has_discussions`, `has_projects` | `--audit` only, not alerted |
| Dependabot security updates | `security_and_analysis.dependabot_security_updates` (admin only) | `--audit` only, not alerted |
| Web commit sign-off required | `web_commit_signoff_required` | `--audit` only, not alerted |

These are readable without admin and are shown for private repos too; only the two protections above are skipped on private repos.

**Three states, not two.** GitHub omits the `security_and_analysis` block entirely for callers without admin on a repo. Absence is treated as **unknown**, never as *disabled* — otherwise the check would fire on every contributor for every repo they do not own. Unknown is always silent.

**What is deliberately not checked:**

- **Private repos** — secret scanning there requires paid GitHub Secret Protection, so an alert would be permanently unfixable. They short-circuit after the one `gh api` call (visibility and posture arrive together).
- **Forks and repos without admin access** — you cannot change those settings, so they are not your finding.
- **`non_provider_patterns` and `validity_checks`** — tier-gated, so they read `disabled` forever on a free public repo. Shown in `--audit`, never alerted on. Generic-pattern detection is what this plugin's own `lmf-*` rules cover.

**Fixing a finding.** The alert carries the command; nothing is changed for you. Secret scanning must be enabled for push protection to be accepted, and one PATCH carrying both keys works:

```bash
gh api -X PATCH repos/OWNER/REPO \
  -F 'security_and_analysis[secret_scanning][status]=enabled' \
  -F 'security_and_analysis[secret_scanning_push_protection][status]=enabled'
```

**Accounts** for the `--all` pass are derived from each org's identity contract (`<org>/.claude/org.json` → `identity.github_account`), so a new org is picked up automatically. Listing another account's *public* repos works from any authenticated identity, so this never calls `gh auth switch` — which is machine-global and would silently repoint every other shell.

### Per-call checks (`--audit` only)

Each of these costs its own API call, so they run when you ask (`--audit`) and never at session start. Every line is a measurement; none is alerted on.

| Check | Endpoint(s) | Printed |
|---|---|---|
| Default-branch rulesets | `repos/{r}/rulesets`, then `rulesets/{id}` per ruleset; `branches/{default}/protection` | active rulesets targeting the default branch; whether they block force pushes, block deletion, require a pull request; classic protection on or none |
| Release-tag rulesets | same listing, tag targets | active rulesets whose pattern covers `refs/tags/v*` (or `~ALL`); whether they block updates and deletion. When the repo ships `.claude-plugin/marketplace.json`, one clause adds that consumer installs resolve from this tag |
| Dependabot alerts | `repos/{r}/vulnerability-alerts` | on (204) or off (404) |
| Actions policy | `repos/{r}/actions/permissions` (+ `selected-actions`) | enabled; allowed actions class; GitHub-owned, verified, pattern count when selected |
| Workflow token | `repos/{r}/actions/permissions/workflow` | default permissions; can approve pull requests |
| Webhooks | `repos/{r}/hooks` | count; count with no secret; count with SSL verification off |
| Deploy keys | `repos/{r}/keys` | count; count writable |

Any other non-2xx reads as **unknown** and prints one line saying so, never a finding. Two 404s carry meaning by API contract: `vulnerability-alerts` 404 is "off", and a branch-protection 404 whose message is "Branch not protected" is "none" (any other 404 there is a permissions answer, so unknown). A 403 whose message asks for an upgrade prints **not available on this plan** (rulesets and branch protection on a private repo owned by a personal account on a free plan), so it is not read as a gap.

### Proposing and applying changes (`--propose`, `--apply`)

`--audit --propose` adds an itemized list after the per-call block. Each item has an id, the setting, the current value, the value it would take, the reason, and the consequence. Items already in place are left out. Nothing is written.

Some items change this checkout rather than GitHub. They print in their own block, headed "Local proposal (this checkout; nothing is applied without --apply <id>):", and need no GitHub access, no remote, and no admin rights, so a repo with no remote still gets them. `--apply` takes both kinds of id in one call; every id is checked before anything is written, GitHub items are applied first, then local ones, and local results print in the same before and after form.

`--apply <id> [<id>...]` runs a fresh audit, applies exactly the named items, re-reads each one through the same GET the audit uses, and prints before and after. An unknown id is an error and nothing is applied. `--apply` with no ids prints the proposal and applies nothing. Applying an item that is already in place is a no-op that says "already set". A repo your account does not administer gets no proposal and nothing is applied. None of this runs at session start.

**Default items** (the baseline; none changes who can push or merge):

| Id | Change | Consequence |
|---|---|---|
| `ruleset-main` | Ruleset "protect main" on `~DEFAULT_BRANCH`: `deletion`, `non_fast_forward` (no pull request rule) | Blocks force pushes to and deletion of the default branch; direct pushes still work |
| `ruleset-tags` | Ruleset "protect release tags" on `refs/tags/v*`: `update`, `deletion` | Existing `v*` tags cannot be moved or deleted; new tags can still be created |
| `dependabot-alerts` | `PUT vulnerability-alerts` | Alerts on known-vulnerable dependencies; no code changes |
| `dependabot-updates` | `PUT automated-security-fixes` | Dependabot opens fix pull requests; nothing merges without a person |
| `actions-selected` | Allowed actions `selected`, GitHub-owned and verified allowed (existing patterns kept) | Workflows using an action outside that set stop running until it is allowed |
| `delete-branch-on-merge` | `delete_branch_on_merge: true` | Head branches are deleted after merge (restorable) |
| `wiki-off` | `has_wiki: false` | Wiki tab hidden; content is kept |
| `gitignore-patterns` (local) | Appends the missing secret-file patterns to `.gitignore` under one comment line, creating the file if needed | When `.env.*` is written, `!.env.example` follows it so the placeholder stays committable. A file git already tracks that matches is reported with the `git rm --cached` command, not untracked; check its history too |

**Consider items** (change who can push or merge, or how; applied only when named, never part of the default set):

| Id | Change | Consequence |
|---|---|---|
| `ruleset-main-pr` | Ruleset "require pull request on main": `pull_request` rule, 0 approvals | Direct pushes to the default branch are blocked, including doc commits |
| `merge-commit-only` | Merge commits only; squash and rebase off | Keeps the original author line on fork pull requests; squash and rebase merges no longer offered |
| `forking-off` | `allow_forking: false` (private repos only; GitHub does not allow it on public repos) | No new forks |

A setting whose current value cannot be read (unknown, or not available on this plan) is listed under "Not proposed" and is not applied if named.

**Beyond these checks:** [GitHub hygiene for shared repositories](../../docs/github-hygiene-for-shared-repos.md) covers what this posture check measures for you and what only a person can set (email privacy and two-factor are not readable through the API).

## Secret Format Libraries

Two-tier system for custom gitleaks rules:

| Tier | File | Location | Updated By |
|------|------|----------|------------|
| Common | `common_secret_formats.toml` | `~/.claude/lastmilefirst/secret-formats/` | Plugin (via `--update-formats`) |
| Org | `org_secret_formats.toml` | `~/.claude/lastmilefirst/secret-formats/` | User (via `--add-format`) |

**Merge order:** Common loads first, then Org. Rules with the same `id` — org wins (last writer).

**Format:** Native gitleaks TOML. No translation layer needed.

**Coverage:** The merged config sets `[extend] useDefault = true`, so scans run gitleaks' full built-in ruleset (AWS keys, GitHub PATs, Stripe/Google keys, etc.) *in addition to* the custom formats below. The custom rules supplement the defaults — they do not replace them.

### Common Rules (Plugin-Shipped)

Cover gaps in gitleaks defaults:
- Database connection strings (postgres, mysql, mongodb, redis)
- High-entropy env var values
- Committed .env files
- Terraform tfvars with secret-like values
- Committed Terraform state files (flagged once per file, not per line)
- Hardcoded password assignments
- Bearer token headers in code
- Webhook URLs (Slack, Discord)
- Private key files (PEM, PKCS8)
- JWT secret assignments
- Personal data, tagged `pii` and declared low severity: personal-mailbox email addresses (GitHub noreply addresses are allowed), phone numbers next to a phone label or in `+` international form, US Social Security numbers next to an SSN or tax-id label, AWS account ids next to an account label or inside an ARN, and IBAN or card numbers next to a banking label. Each regex requires its label within a few characters of the value, so a bare ten-digit order id or a twelve-digit invoice number does not match. Run `--update-formats` after upgrading to get them

### Org Rules (User-Managed)

Add patterns specific to your organization:
- Internal token formats (`myorg_live_[a-z0-9]{32}`)
- Custom API key prefixes
- Internal service URLs with embedded tokens
- Proprietary secret formats

### Rule kinds and what blocks

Every mode that reports findings (the default scan, `--pre-commit`,
`--pre-push`, and `--all` for each repo) runs them through one policy, which
decides per finding whether it is kept and whether it blocks. The decision
depends on the rule's tags and the repo's visibility.

| Kind | Tags | What it is for | Where it lives |
|---|---|---|---|
| Ordinary | none of the below | Secrets and credentials | Common rules, gitleaks defaults, your org rules |
| Organization | `public-only` | A name that is fine in a private repo and a finding in a public one | Your org rules (`lmf-private-names`) |
| PII | `pii` | Generic personal data: personal emails, phone numbers, SSNs, AWS account ids, bank identifiers | Common rules |
| Person | `private-name` without `public-only` | A person's name, which should not be committed anywhere | Your org rules (`lmf-private-people`) |

| Kind | PUBLIC repo | PRIVATE or INTERNAL repo | Visibility unknown |
|---|---|---|---|
| Ordinary | Kept, blocks | Kept, blocks | Kept, blocks |
| Organization | Kept, blocks | Dropped, with one summary line | Kept, blocks, with a line saying why |
| PII | Kept, blocks | Kept as a WARNING, does not block | Kept, blocks |
| Person | Kept, blocks | Kept, blocks | Kept, blocks |

A line that matches both a PII rule and a person rule is reported once, as
the person, and blocks. The summary line for dropped organization findings
reads "N finding(s) from public-only rules suppressed in a private repo" (or
"an internal repo"). A person finding blocks in every repo; when the repo's
subject is on the people list, see
[Marking a repo approvable](#marking-a-repo-approvable), which shows the match
and asks instead of leaving `--no-verify` as the only way through. Unknown
visibility means no GitHub remote, or `gh`
missing or not logged in; the line printed then says to push the repo or run
`gh auth login`.

Visibility comes from the repo's own git config first, then from what `gh`
reports for the active account:

```bash
git config lastmilefirst.visibility private   # or public, internal
```

Declare it in any repo owned by an account other than the one `gh` usually
has active. The `gh` active account is machine-global, and a private repo it
cannot see reads as unknown, which applies the public rules. The declared
value is a local claim and settles it without a network call. Because the
policy trusts it, a declaration that disagrees with GitHub is checked on a
first push (see [`--pre-push`](#--pre-push-what-a-push-scans)) and at session
start (see [Overwatch Integration](#overwatch-integration)).

**What the report shows.** The summary header reads "Found N blocking
finding(s)", with "and M warning(s)" when there are warnings. Non-blocking
findings show `WARNING` in the severity column, sort after the blocking ones,
and carry a footnote: "WARNING rows are personal data in a private repo:
reported, not blocking." The exit code is 1 only when at least one finding
blocks, so a commit or push with warnings alone goes through. Under `--all`, a
repo with no blocking findings reads `clean`, with the suppression line or
`(N warning(s))` beside it, and a repo with warnings has its report printed
below so the warnings can be read.

### Splitting an existing names list

Before 0.37.0 there was one names rule, tagged `public-only`, so every name on
it (people included) was suppressed in private repos. The plugin cannot tell
which of your terms are people, so the split is a one-time edit by hand. Until
you make it, people on the old list are still treated as organizations.

1. Open `~/.claude/lastmilefirst/secret-formats/org_secret_formats.toml` and find the rule tagged `public-only` and `private-name` (usually `lmf-private-names`).
2. Add a second rule, `lmf-private-people`, with tags `["org", "private-name"]` and no `public-only`.
3. Move each term that names a person out of the first rule's regex and keywords and into the second's. Leave organization names where they are.
4. Run `/run-scan-secrets --list-formats` to confirm both rules load, then test a person term in a scratch private repo: the commit should be blocked.

With placeholder terms, a list of `example-org|jane placeholder|another-org`
becomes `example-org|another-org` in `lmf-private-names` and
`jane placeholder` in `lmf-private-people`.

### Marking a repo approvable

A people rule blocks in every repo, which is right until the repo's subject is
a person on the list (a site about one person, say). Then most commits
name that person, and the only way through is `--no-verify`, which also skips the
identity check and every other rule. Taking the name off the list weakens it
everywhere else. Marking the repo approvable is the third option, and it is not
an exemption: the finding still prints, now with the text it matched, and each
commit and each push needs its own approval.

```bash
git config --add lastmilefirst.approvable lmf-private-people
```

The marker is local git config, so it is never committed and a fresh clone (or
a second machine) starts unmarked. It applies only while the repo's visibility
resolves to private or internal (see
[Rule kinds and what blocks](#rule-kinds-and-what-blocks)). Only people rules
can be marked; a marker naming any other rule prints
`lastmilefirst.approvable names <rule>, which is not a people rule; ignored`
and changes nothing.

In a marked repo, a commit whose only blocking findings come from the marked
rule prints them grouped by the matched term, in the clear. With invented
terms:

```
lmf-private-people in 3 files (25 lines)
  examplesurname    24×  docs/copy/home-page.md (12)
                         docs/copy/home-page.docx -> word/document.xml (9)
                         notes/session-log.md (3)
  jane placeholder  1×   notes/session-log.md (1)
```

A term is what the rule's name pattern caught. Different casings of one name
share a row, and the row shows the casing first seen. A second name from the same rule gets its own
row, which is how a stray name shows up beside the expected one. Each term
lists up to five files, most lines first, then `... and N more files`.

There are two ways to answer:

- **In a terminal**, the hook asks `Approve these for this commit? [y/N]`.
  `y` or `yes` lets the commit through; anything else blocks it.
- **Without a terminal** (Claude Code, CI, an editor's git client), the hook
  blocks and prints the exact re-run, with the terms it showed:
  `to approve these terms, re-run: LMF_APPROVE='examplesurname,jane placeholder' git commit <your arguments>`.
  The variable must name every term shown. One left out blocks with the block
  printed again and `LMF_APPROVE does not name every term shown above; nothing
  was approved`, so a name staged after the block was read cannot slip through.
  A bare `1` (or `0`, or empty) approves nothing. A term that contains a
  comma is approved by pasting the re-run line as printed.

Set the variable on the single command, as in the re-run line. Never export it.

An approved commit prints the block and then a line such as
`approved: lmf-private-people, terms: examplesurname, jane placeholder (25 findings) [tty]`,
where the bracket says how it was answered (`tty` or `env`). That line, beside
the terms, is the record; nothing is logged. A blocked commit also prints
`--no-verify would also skip the identity check`.

**The push asks the same way.** The pre-push hook shows the same block for the
pushed commits and asks again, even for commits approved at commit time, so a
commit made with `--no-verify` or approved on another machine is never pushed
unseen. Its question reads `Approve these for this push? [y/N]` and its re-run
line ends `git push <your arguments>`.

**When the marker does not apply:**

| Situation | What happens |
|---|---|
| A real secret (or any other blocking finding) beside the people finding | Blocks with no question. The other findings print first, then the grouped block and `the lmf-private-people findings above could be approved once the blocking findings are fixed` |
| The repo is public, or its visibility is unknown | The marker is ignored and the finding blocks as usual, with `this repo is marked approvable for lmf-private-people, but it is public or unconfirmed; the marker applies to private repos only` |
| A push to a remote GitHub reports as public | Checked on every push that has a people finding, not only a first push. Blocks with no question and `... but the remote is public; the marker applies to private remotes only`. If GitHub gives no answer, the declared visibility is used and the could-not-confirm warning prints |
| The matched text could not be fetched | Blocks with no question and `could not fetch the matched text for lmf-private-people; nothing was approved`. An approval is never taken against a blank term |
| The repo is private and not marked | Blocks as usual, with a line giving the marker command: `if this repo's subject is on the list, mark it approvable: git config --add lastmilefirst.approvable lmf-private-people (the match is then shown and asked about on each commit)` |

**Under Claude Code.** Claude never sets `LMF_APPROVE` or the
`lastmilefirst.approvable` marker unless the user confirmed in the conversation
after the block was shown. The hook's re-run line says so when it runs under
Claude Code (`show the user the terms above and get their confirmation, then
re-run: LMF_APPROVE='...' git commit <your arguments>`), and an approval run
that way ends with `agent: claude-code`, so it reads differently from one a
person typed.

## Severity Classification

| Level | Examples | Action |
|-------|----------|--------|
| **CRITICAL** | AWS keys, private keys, database URLs with creds | Immediate rotation required |
| **HIGH** | API tokens, webhook URLs, JWT secrets | Rotate and review access |
| **MEDIUM** | Hardcoded passwords (test excluded), env var secrets | Review and remediate |
| **LOW** | Generic high-entropy strings, possible false positives | Investigate |

**Public repo bump:** In public repos, all severities are bumped one level (LOW→MEDIUM, MEDIUM→HIGH, HIGH→CRITICAL).

A rule's level comes from its `severity-<level>` tag; an untagged rule reads MEDIUM. The PII rules are LOW, so they sort below any secret. In a private repo they show as WARNING instead of a level.

## Public Repo Awareness

This skill is designed to protect unsophisticated users from accidentally exposing secrets in public repos.

**Every scan** checks visibility first:
- PUBLIC repos get a prominent warning banner
- All findings get severity bumped
- Recommendations include making repo private

**Pre-commit and pre-push hooks** on public repos:
- Print "Reminder: you are committing to a PUBLIC repository" on every commit, and "Reminder: you are pushing to a PUBLIC repository" on every push

**Overwatch integration** (session start):
- Shows "You're working in a PUBLIC repo (owner/name)" at session start

## Output

All output uses `--redact` to avoid the scan report itself becoming a secondary leak. Secrets are shown as `REDACTED` in findings. The one exception is a people finding in a repo marked approvable, which shows the matched name so the approval is given against it (see [Marking a repo approvable](#marking-a-repo-approvable)); that pass runs only the marked people rules, so no secret is ever shown unredacted.

## Overwatch Integration

The scan-secrets skill integrates with Overwatch:

| Check | Trigger | Alert |
|-------|---------|-------|
| Scan freshness | Every session start | "Never scanned" or "N days since last scan" |
| Repo visibility | Every session start | "You're working in a PUBLIC repo" |
| GitHub protections | Every session start (cached 24h) | "PUBLIC repo has push protection disabled" + the enable command |
| Visibility drift | Every session start in a git repo with a remote and a declared visibility (one GitHub answer per session start, shared with the public-repo check and cached 24h per project, or per repo root outside a project; an answer that disagrees with the declaration is not cached, so the next session asks again) | `ACTION REQUIRED: this repo is declared <x> but GitHub reports <y>; run /run-scan-secrets --audit` |
| Scan timestamp | After scan completes | Updates `last_secret_scan` in overwatch state |

## Related Skills

- `/run-review-project` — Broader project quality review
- `/run-overwatch` — Check all monitoring status
