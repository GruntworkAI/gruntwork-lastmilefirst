#!/usr/bin/env python3
"""
Repository auditing for secret hygiene.

Checks:
- .gitignore gap analysis against required patterns, and the writer that
  closes the gap (ensure_gitignore_patterns, the gitignore-patterns item)
- Dangerous committed files detection
- Repo visibility via gh CLI
- Pull request refs of a public repo (scanner.scan_pull_refs)
- Full GitHub account audit (public repo inventory)
"""
from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# File types that hold credentials. One list, two uses: every pattern must be
# in .gitignore (check_gitignore, ensure_gitignore_patterns), and git history
# is searched for each (check_dangerous_committed_files).
SECRET_FILE_PATTERNS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.tfstate",
    "*.tfstate.*",
    "terraform.tfvars",
    "terraform.tfvars.*",
    "*.credentials",
    "credentials.json",
    "service-account*.json",
]

# The two names the list had before it was unified, kept as aliases for one
# release so code that imports them keeps working.
REQUIRED_GITIGNORE_PATTERNS = SECRET_FILE_PATTERNS
DANGEROUS_FILE_PATTERNS = SECRET_FILE_PATTERNS

# The comment line ensure_gitignore_patterns() writes above the block it appends.
GITIGNORE_BLOCK_HEADER = "# Secret-bearing file types (lastmilefirst scan-secrets)"

# Placeholder files are committed on purpose (.env.example and the like):
# a final name with one of these suffixes is never a finding or a match.
PLACEHOLDER_SUFFIXES = (".example", ".sample", ".template")

# Written on the line after a pattern, only when that pattern is written, so
# the placeholder stays committable. Not one of the required patterns.
GITIGNORE_NEGATIONS = {".env.*": "!.env.example"}

# Repo name patterns that suggest private content
SUSPICIOUS_PUBLIC_NAMES = [
    "internal",
    "private",
    "secret",
    "config",
    "credentials",
    "keys",
    "tokens",
    "env",
    "infra",
    "infrastructure",
]


def check_gitignore(repo_path: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """
    Check .gitignore for required secret-related patterns.
    Returns (missing_patterns, present_patterns).
    """
    path = (repo_path or Path.cwd()) / ".gitignore"
    if not path.exists():
        return list(SECRET_FILE_PATTERNS), []

    content = path.read_text(encoding="utf-8")
    lines = {line.strip() for line in content.splitlines() if line.strip() and not line.startswith("#")}

    missing = []
    present = []
    for pattern in SECRET_FILE_PATTERNS:
        if pattern in lines:
            present.append(pattern)
        else:
            missing.append(pattern)

    return missing, present


def _tracked_files(repo_path: Path) -> List[str]:
    """Paths git tracks in this checkout; empty outside a git repo."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(repo_path),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    if result.returncode != 0:
        return []
    return [f for f in result.stdout.split("\0") if f]


def _matches(pattern: str, path: str) -> bool:
    """gitignore-style match for the patterns in SECRET_FILE_PATTERNS.

    A pattern with no slash matches the file name at any depth (the way
    .gitignore reads it); one with a slash matches the whole path.
    """
    if "/" in pattern:
        return fnmatch.fnmatchcase(path, pattern)
    return fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pattern)


def ensure_gitignore_patterns(repo_path: Optional[Path] = None, write: bool = True) -> Dict[str, Any]:
    """Append the missing SECRET_FILE_PATTERNS to .gitignore as one block.

    Creates .gitignore when absent. Idempotent: with nothing missing it
    writes nothing. `write=False` is the dry run and touches nothing.

    `.env.*` is followed by `!.env.example` (GITIGNORE_NEGATIONS) so the
    placeholder stays committable.

    Tracked files that match a pattern about to be added are returned in
    `tracked_matches`, never hidden: an ignore pattern does not untrack a
    file git already tracks, so the caller must report them. Placeholder
    files are not matches.

    Returns {missing_before, written, present_after, tracked_matches, path}.
    """
    root = repo_path or Path.cwd()
    path = root / ".gitignore"
    missing, present = check_gitignore(root)

    tracked = _tracked_files(root) if missing else []
    tracked_matches = sorted({f for f in tracked for p in missing
                              if _matches(p, f) and not _is_placeholder(f)})

    written: List[str] = []
    if missing and write:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        prefix = ""
        if existing:
            prefix = "\n" if existing.endswith("\n") else "\n\n"
        body = "".join(
            f"{p}\n" + (f"{GITIGNORE_NEGATIONS[p]}\n" if p in GITIGNORE_NEGATIONS else "")
            for p in missing
        )
        block = prefix + GITIGNORE_BLOCK_HEADER + "\n" + body
        with path.open("a", encoding="utf-8") as handle:
            handle.write(block)
        written = list(missing)
        _missing_after, present = check_gitignore(root)

    return {
        "missing_before": missing,
        "written": written,
        "present_after": present,
        "tracked_matches": tracked_matches,
        "path": path,
    }


def tracked_match_lines(paths: List[str], indent: str = "  ") -> List[str]:
    """One line per tracked file that a newly added pattern matches."""
    return [
        f"{indent}{p}: already tracked; the pattern does not untrack it."
        f" Remove with `git rm --cached {p}` and check history."
        for p in paths
    ]


def _is_placeholder(path: str) -> bool:
    """True for a committed placeholder such as `.env.example`."""
    return path.rsplit("/", 1)[-1].endswith(PLACEHOLDER_SUFFIXES)


def _history_pathspec(pattern: str) -> str:
    """A pathspec that matches `pattern` the way .gitignore does.

    A plain pathspec only matches at the repo root, so a slash-free pattern
    becomes `:(glob)**/<pattern>`, which matches at any depth. A pattern
    with a slash stays as is.
    """
    return pattern if "/" in pattern else f":(glob)**/{pattern}"


def check_dangerous_committed_files(repo_path: Optional[Path] = None) -> List[str]:
    """
    Check git history for files that should not have been committed.
    Returns list of dangerous file paths found in history, at any depth.
    Placeholder files (PLACEHOLDER_SUFFIXES) are skipped.
    """
    cwd = str(repo_path) if repo_path else None
    dangerous = []

    for pattern in SECRET_FILE_PATTERNS:
        try:
            result = subprocess.run(
                ["git", "log", "--all", "--name-only", "--pretty=format:", "--",
                 _history_pathspec(pattern)],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=cwd,
            )
            if result.returncode == 0:
                files = {f.strip() for f in result.stdout.strip().split("\n") if f.strip()}
                dangerous.extend(sorted(f for f in files if not _is_placeholder(f)))
        except (subprocess.TimeoutExpired, FileNotFoundError):
            continue

    return list(set(dangerous))


def _load_github_protections():
    """Lazy-import the shared posture module from hooks/scripts.

    Soft failure: auditing still works without it, matching how scanner.py
    reaches `overwatch`.
    """
    try:
        hooks_scripts = Path(__file__).parent.parent.parent.parent / "hooks" / "scripts"
        sys.path.insert(0, str(hooks_scripts))
        import github_protections  # type: ignore
        return github_protections
    except Exception:
        return None


def _fetch_posture(cwd: Path, repo: Optional[str] = None):
    gp = _load_github_protections()
    if gp is None:
        return None
    if repo:
        return gp.fetch_posture(repo_path=cwd, repo=repo)
    return gp.fetch_posture(repo_path=cwd)


def _describe_posture(posture) -> str:
    gp = _load_github_protections()
    return gp.describe(posture) if gp else ""


# ---------------------------------------------------------------------------
# Local proposal items: changes to this checkout rather than to GitHub.
#
# Same item shape as github_protections._item() and the same apply outcomes,
# but a separate layer: they need no GitHub access, no remote, and no admin
# rights, and github_protections.propose() stays GitHub-only.
# ---------------------------------------------------------------------------

LOCAL_ITEM_IDS = ("gitignore-patterns",)

_LOCAL_HEADER = "Local proposal (this checkout; nothing is applied without --apply <id>):"


def _gitignore_current(present: List[str]) -> str:
    return f"{len(present)}/{len(SECRET_FILE_PATTERNS)} present"


def propose_local(cwd: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every local item, including those already in place (`in_place`).

    Unlike github_protections.propose(), items in place are returned so
    apply can report "already set"; describe_local_proposal() hides them.
    """
    root = cwd or Path.cwd()
    missing, present = check_gitignore(root)
    return [{
        "id": "gitignore-patterns",
        "group": "default",
        "setting": ".gitignore secret-file patterns",
        "current": _gitignore_current(present),
        "proposed": f"{len(SECRET_FILE_PATTERNS)}/{len(SECRET_FILE_PATTERNS)}",
        "reason": "files of these kinds hold credentials and are never meant to be staged",
        "consequence": "appends the missing patterns under one comment line; a tracked file"
                       " that matches is reported, not untracked",
        "in_place": not missing,
        "unreadable": None,
    }]


def describe_local_proposal(items: List[Dict[str, Any]]) -> str:
    lines = [_LOCAL_HEADER, "", "  Default:"]
    chosen = [i for i in items if not i["in_place"]]
    if not chosen:
        lines.append("    (none; already in place)")
    for i in chosen:
        lines.append(f"    {i['id']}: {i['setting']}: {i['current']} -> {i['proposed']}")
        lines.append(f"      why: {i['reason']}")
        lines.append(f"      consequence: {i['consequence']}")
    return "\n".join(lines)


def apply_local(ids: List[str], repo_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Apply the named local items in LOCAL_ITEM_IDS order.

    Each result is {id, outcome, before, after, message}, outcome one of
    "applied", "already set", "not applied", as in github_protections.apply().
    The caller validates ids first.
    """
    root = repo_path or Path.cwd()
    results = []
    for item_id in [i for i in LOCAL_ITEM_IDS if i in ids]:
        item = {i["id"]: i for i in propose_local(root)}[item_id]
        before = item["current"]
        if item["in_place"]:
            results.append({"id": item_id, "outcome": "already set", "before": before,
                            "after": before, "message": "already set; no change made"})
            continue
        try:
            done = ensure_gitignore_patterns(root, write=True)
        except OSError as exc:
            results.append({"id": item_id, "outcome": "not applied", "before": before,
                            "after": before,
                            "message": f"could not write {root / '.gitignore'}: {exc}"})
            continue
        after = _gitignore_current(check_gitignore(root)[1])
        message = f"appended {len(done['written'])} pattern(s) to {done['path']}"
        if done["tracked_matches"]:
            message += "\n" + "\n".join(tracked_match_lines(done["tracked_matches"], indent=""))
        results.append({"id": item_id, "outcome": "applied", "before": before,
                        "after": after, "message": message})
    return results


def describe_local_apply(results: List[Dict[str, Any]], repo_path: Optional[Path] = None) -> str:
    root = repo_path or Path.cwd()
    lines = [f"Apply to this checkout ({root}):"]
    for r in results:
        lines.append(f"  {r['id']}: {r['outcome']}")
        lines.append(f"    before: {r['before']}")
        lines.append(f"    after:  {r['after']}")
        for message_line in r["message"].splitlines():
            lines.append(f"    {message_line}")
    return "\n".join(lines)


def _load_scanner():
    """The scanner module, or None if it cannot load."""
    try:
        import scanner
        return scanner
    except Exception:
        return None


def _pull_refs_block(cwd: Path, posture, skip: bool) -> str:
    """Section 4: the pull request refs check, for a public repo only.

    GitHub's answer decides visibility; the declared visibility is used when
    GitHub gives none. Fetching and scanning happen in scanner.scan_pull_refs.
    """
    scanner = _load_scanner()
    if scanner is None:
        return "Pull request refs: not checked (scanner unavailable)"
    if skip:
        return scanner.describe_pull_refs({"status": "skipped"})
    visibility = (posture or {}).get("visibility")
    if visibility is None:
        try:
            visibility = scanner.declared_visibility(cwd)
        except Exception:
            visibility = None
    if visibility is None:
        return scanner.describe_pull_refs({"status": "visibility-unknown"})
    if str(visibility).upper() != "PUBLIC":
        return scanner.describe_pull_refs({"status": "not-public"})
    try:
        result = scanner.scan_pull_refs(cwd)
    except Exception as exc:  # the audit is a report; one failed check must not end it
        return f"Pull request refs: check failed ({type(exc).__name__}: {exc})"
    return scanner.describe_pull_refs(result)


def audit_repo(repo_path: Optional[Path] = None, propose: bool = False,
               skip_pull_refs: bool = False) -> str:
    """Run full audit on a single repo. Returns formatted report.

    `propose` adds the itemized delta from github_protections.propose()
    and the local items from propose_local(); it reads only, and nothing
    is written without --apply.

    In a public repo, section 4 fetches the pull request refs and scans the
    commits only they keep (scanner.scan_pull_refs); `skip_pull_refs`
    leaves it out.
    """
    cwd = repo_path or Path.cwd()
    lines = [f"Audit: {cwd.name}", "=" * 50]

    # 1. Visibility and GitHub's own protections.
    #
    # One `gh api` call returns both, replacing the `gh repo view` this used
    # to make. See hooks/scripts/github_protections.py for why absent posture
    # is UNKNOWN rather than DISABLED.
    posture = _fetch_posture(cwd)
    if posture is None:
        lines.append("\nVisibility: Could not determine (github_protections unavailable)")
    elif posture.get("visibility") is None:
        lines.append(f"\nVisibility: Could not determine ({posture.get('reason')})")
    else:
        lines.append(f"\nVisibility: {posture['visibility']}  ({posture.get('repo')})")
        if posture["visibility"] == "PUBLIC":
            lines.append("  WARNING: This repo is publicly accessible!")
        lines.append("")
        lines.append(_describe_posture(posture))

        # Per-call checks (plan 2026-09-26-001, U3): about eight more calls,
        # so they run here and never at session start.
        gp = _load_github_protections()
        if gp is not None:
            audit = gp.audit_posture(repo_path=cwd)
            lines.append("")
            lines.append(gp.describe_audit(audit))
            if propose:
                lines.append("")
                lines.append(gp.describe_proposal(audit, gp.propose(audit)))

    # Local items need no GitHub answer, so they print even when the repo
    # has no remote or the GitHub proposal could not be built.
    if propose:
        lines.append("")
        lines.append(describe_local_proposal(propose_local(cwd)))

    # 2. .gitignore gaps
    missing, present = check_gitignore(cwd)
    lines.append(f"\n.gitignore coverage: {len(present)}/{len(SECRET_FILE_PATTERNS)} required patterns")
    if missing:
        lines.append("  Missing patterns (add these to .gitignore, or run --apply gitignore-patterns):")
        for p in missing:
            lines.append(f"    - {p}")
    else:
        lines.append("  All required patterns present.")

    # 3. Dangerous committed files
    dangerous = check_dangerous_committed_files(cwd)
    if dangerous:
        lines.append(f"\nDangerous files found in git history ({len(dangerous)}):")
        for f in dangerous[:20]:  # Cap display
            lines.append(f"  - {f}")
        if len(dangerous) > 20:
            lines.append(f"  ... and {len(dangerous) - 20} more")
        lines.append(
            "\n  To remove from history: git filter-branch or BFG Repo-Cleaner"
        )
    else:
        lines.append("\nNo dangerous files found in git history.")

    # 4. Pull request refs (public repos only; fetches, so never in a hook)
    lines.append("")
    lines.append(_pull_refs_block(cwd, posture, skip_pull_refs))

    return "\n".join(lines)


def apply_to_repo(ids: List[str], repo_path: Optional[Path] = None) -> Tuple[int, str]:
    """--apply: exactly the named items, GitHub ones first, then local ones.

    Every id is checked against the GitHub and local ids before anything is
    written; an unknown id writes nothing and exits 2. No ids prints both
    proposals and writes nothing. A local id alone needs no GitHub access.
    Returns (exit_code, report).
    """
    root = repo_path or Path.cwd()
    ids = list(ids or [])
    gp = _load_github_protections()
    github_ids = tuple(gp.ITEM_IDS) if gp is not None else ()
    known = github_ids + LOCAL_ITEM_IDS

    if gp is None and any(i not in LOCAL_ITEM_IDS for i in ids):
        return 1, "Apply: github_protections unavailable; nothing applied."
    unknown = [i for i in ids if i not in known]
    if unknown:
        return 2, (f"Apply: unknown item id(s): {', '.join(unknown)}; nothing applied."
                   f" Known ids: {', '.join(known)}")

    if not ids:
        if gp is not None:
            github_part = gp.describe_apply(gp.apply(None, [], repo_path=root))
        else:
            github_part = "Apply: no item ids given; nothing applied."
        return 0, github_part + "\n\n" + describe_local_proposal(propose_local(root))

    code = 0
    sections = []
    gh_ids = [i for i in ids if i in github_ids]
    if gh_ids:
        outcome = gp.apply(None, gh_ids, repo_path=root)
        if outcome.get("error"):
            code = 2
        if any(r["outcome"] == "not applied" for r in outcome.get("results") or []):
            code = max(code, 1)
        sections.append(gp.describe_apply(outcome))

    local_ids = [i for i in ids if i in LOCAL_ITEM_IDS]
    if local_ids:
        results = apply_local(local_ids, root)
        if code == 0 and any(r["outcome"] == "not applied" for r in results):
            code = 1
        sections.append(describe_local_apply(results, root))

    return code, "\n\n".join(sections)


def _deep_progress(i: int, total: int, repo: str) -> None:
    print(f"  deep audit {i}/{total}: {repo}", file=sys.stderr, flush=True)


def audit_github_account(deep: bool = False) -> str:
    """
    Audit all public repos across user's GitHub account and orgs.
    Uses gh CLI to enumerate repos.

    `deep` runs the per-call checks on every listed repo: about eight API
    calls per repo, plus one per ruleset, with a running count on stderr.
    """
    lines = ["GitHub Account Public Repo Audit", "=" * 50]

    # Get all public repos
    try:
        result = subprocess.run(
            [
                "gh", "repo", "list",
                "--visibility", "public",
                "--limit", "200",
                "--json", "nameWithOwner,pushedAt,description,isArchived",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            return f"Error: Could not list repos. Is gh CLI authenticated?\n{result.stderr}"

        repos = json.loads(result.stdout)
    except (FileNotFoundError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        return f"Error: {e}"

    if not repos:
        lines.append("\nNo public repositories found.")
        return "\n".join(lines)

    lines.append(f"\nFound {len(repos)} public repo(s):\n")
    lines.append(f"{'Repository':<45} {'Last Push':<12} {'Flags'}")
    lines.append("-" * 80)

    flagged = []
    for repo in sorted(repos, key=lambda r: r.get("pushedAt", ""), reverse=True):
        name = repo.get("nameWithOwner", "unknown")
        pushed = repo.get("pushedAt", "")[:10]
        archived = repo.get("isArchived", False)

        # Check for suspicious names
        repo_lower = name.lower().split("/")[-1]
        flags = []
        if archived:
            flags.append("archived")
        for pattern in SUSPICIOUS_PUBLIC_NAMES:
            if pattern in repo_lower:
                flags.append(f"name contains '{pattern}'")
                flagged.append(name)
                break

        flag_str = ", ".join(flags) if flags else ""
        lines.append(f"  {name:<43} {pushed:<12} {flag_str}")

    if flagged:
        lines.append(f"\nFlagged repos ({len(flagged)}) - review visibility:")
        for name in flagged:
            lines.append(f"  - {name}")
        lines.append("\n  Change visibility: gh repo edit <repo> --visibility private")

    deep_repos = [r.get("nameWithOwner") for r in repos if r.get("nameWithOwner")]

    # Also check org repos
    try:
        result = subprocess.run(
            ["gh", "api", "user/orgs", "--jq", ".[].login"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            orgs = result.stdout.strip().split("\n")
            for org in orgs:
                org = org.strip()
                if not org:
                    continue
                try:
                    org_result = subprocess.run(
                        [
                            "gh", "repo", "list", org,
                            "--visibility", "public",
                            "--limit", "200",
                            "--json", "nameWithOwner,pushedAt",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    if org_result.returncode == 0:
                        org_repos = json.loads(org_result.stdout)
                        if org_repos:
                            lines.append(f"\nOrg '{org}': {len(org_repos)} public repo(s)")
                            for repo in org_repos:
                                name = repo.get("nameWithOwner", "")
                                pushed = repo.get("pushedAt", "")[:10]
                                lines.append(f"  {name:<43} {pushed}")
                                if name and name not in deep_repos:
                                    deep_repos.append(name)
                except (subprocess.TimeoutExpired, json.JSONDecodeError):
                    continue
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    if deep:
        gp = _load_github_protections()
        if gp is None:
            lines.append("\nPer-call checks: github_protections unavailable; skipped.")
        else:
            lines.append(
                f"\nPer-call checks on {len(deep_repos)} repo(s)"
                f" (about {8 * len(deep_repos)} API calls, plus one per ruleset):"
            )
            lines.extend(gp.deep_audit(deep_repos, progress=_deep_progress))

    return "\n".join(lines)
