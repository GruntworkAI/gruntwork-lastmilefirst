"""The pull request refs check in `--audit` (plan 2026-11-30-001).

A GitHub repo serves `refs/pull/N/head` for every pull request it has had. A
clone does not fetch them, and a history rewrite does not reach them, so the
history scan can report clean while the host still serves the text.

The fixture builds a bare "remote" with two pull request refs: pull 1 on a
commit that is on no branch, pull 2 on main's tip. gitleaks, the merged config
and the version check are replaced with stand-ins, the way
test_scan_pushed.py does it; the git work is real.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import repo_auditor as ra
import scanner

GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=t",
       "-c", "user.email=t@example.com"]


def _git(*args, cwd):
    return subprocess.run([*GIT, *args], cwd=cwd, capture_output=True, text=True,
                          check=True, timeout=60).stdout.strip()


def _commit(cwd, name, text, message):
    (cwd / name).write_text(text)
    _git("add", name, cwd=cwd)
    _git("commit", "-q", "-m", message, cwd=cwd)
    return _git("rev-parse", "HEAD", cwd=cwd)


@pytest.fixture
def pr_repo(tmp_path):
    """(clone, info): a clone of a bare remote carrying refs/pull/1/head and 2/head."""
    tmp_path = tmp_path.resolve()
    seed = tmp_path / "seed"
    bare = tmp_path / "remote.git"
    clone = tmp_path / "clone"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    main_tip = _commit(seed, "README.md", "A scratch repo.\n", "initial")
    _git("checkout", "-q", "-b", "temp", cwd=seed)
    extra = _commit(seed, "notes.txt", "placeholder text\n", "extra")
    _git("checkout", "-q", "main", cwd=seed)
    _git("clone", "-q", "--bare", str(seed), str(bare), cwd=tmp_path)
    _git("update-ref", "refs/pull/1/head", extra, cwd=bare)
    _git("update-ref", "refs/pull/2/head", main_tip, cwd=bare)
    _git("branch", "-D", "temp", cwd=bare)
    _git("clone", "-q", str(bare), str(clone), cwd=tmp_path)
    return clone, {"extra": extra, "main": main_tip, "bare": bare}


@pytest.fixture
def gitleaks(tmp_path, monkeypatch):
    """Stand-in gitleaks. `state["rows"]` is the report; `state["report"]` False
    means no report file (an aborted run). Each call records its --log-opts and
    the refs present under the audit namespace at that moment."""
    config = tmp_path / "merged.toml"
    state = {"rows": [], "report": True, "calls": [], "refs_seen": [], "stderr": ""}

    def write_config(*_a, **_k):
        config.write_text("")
        return config

    def run(args, config_path=None, cwd=None):
        state["calls"].append(args[args.index("--log-opts") + 1])
        state["refs_seen"].append([name for name, _ in scanner._audit_refs(cwd)])
        if state["report"]:
            Path(args[args.index("--report-path") + 1]).write_text(json.dumps(state["rows"]))
            return (1 if state["rows"] else 0), "", state["stderr"]
        return 2, "", "config could not load"

    monkeypatch.setattr(scanner, "_check_gitleaks", lambda *a, **k: None)
    monkeypatch.setattr(scanner, "write_merged_config", write_config)
    monkeypatch.setattr(scanner, "consume_sync_note", lambda: None)
    monkeypatch.setattr(scanner, "_run_gitleaks", run)
    return state


def _namespace(clone):
    return _git("for-each-ref", scanner.PULL_REFS_NAMESPACE, cwd=clone)


def _finding(sha):
    return {"RuleID": "test-rule", "Commit": sha, "File": "notes.txt", "StartLine": 1,
            "Secret": "REDACTED-placeholder", "Match": "placeholder", "Tags": [],
            "Fingerprint": f"{sha}:notes.txt:test-rule:1"}


def test_fetch_lands_refs_in_namespace_and_clears_after(pr_repo, gitleaks):
    clone, _info = pr_repo
    result = scanner.scan_pull_refs(clone, remote="origin")
    [seen] = gitleaks["refs_seen"]
    assert [r for r in seen if r.startswith("refs/lmf-audit/pull/")] == [
        "refs/lmf-audit/pull/1", "refs/lmf-audit/pull/2"]
    assert "refs/lmf-audit/heads/main" in seen
    assert result["refs"] == 2
    assert _namespace(clone) == ""


def test_counts_extra_commit_and_log_opts(pr_repo, gitleaks):
    clone, info = pr_repo
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["commits"] == 1
    [opts] = gitleaks["calls"]
    assert info["extra"] in opts.split()
    assert opts.endswith("--not --glob=refs/lmf-audit/heads/* --glob=refs/lmf-audit/tags/*")
    assert result["status"] == "clean"
    assert result["remote"] == "origin"
    assert isinstance(result["elapsed"], float)


def test_log_opts_has_no_empty_tokens_and_each_tip_once(pr_repo, gitleaks):
    clone, info = pr_repo
    # a second pull request on the same extra commit: its tip must appear once
    _git("update-ref", "refs/pull/3/head", info["extra"], cwd=info["bare"])
    scanner.scan_pull_refs(clone, remote="origin")
    [opts] = gitleaks["calls"]
    tokens = opts.split(" ")
    assert "" not in tokens
    assert tokens.count(info["extra"]) == 1
    assert tokens[-3:] == ["--not", "--glob=refs/lmf-audit/heads/*",
                           "--glob=refs/lmf-audit/tags/*"]


def test_zero_commits_scanned_is_aborted_not_clean(pr_repo, gitleaks):
    clone, _info = pr_repo
    gitleaks["stderr"] = ("ERR [git] fatal: ambiguous argument ''\n"
                          "INF 0 commits scanned.\n")
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["status"] == "aborted"
    assert "0 commits scanned" in result["stderr"]
    assert _namespace(clone) == ""


def test_scanned_count_line_alone_is_not_a_failure():
    assert not scanner._git_walk_failed("INF 10 commits scanned.")
    assert scanner._git_walk_failed("INF 0 commits scanned.")
    assert scanner._git_walk_failed("11:02AM ERR [git] fatal: bad revision")


@pytest.mark.parametrize("local_ref", ["refs/heads/kept", "refs/remotes/origin/gone",
                                       "refs/tags/kept"])
def test_clone_refs_do_not_hide_a_commit_the_remote_serves_only_by_pull_ref(
        pr_repo, gitleaks, local_ref):
    clone, info = pr_repo
    _git("update-ref", local_ref, info["extra"], cwd=clone)
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["commits"] == 1
    [opts] = gitleaks["calls"]
    assert info["extra"] in opts.split()


def test_remote_tags_exclude_their_commits(pr_repo, gitleaks):
    clone, info = pr_repo
    _git("update-ref", "refs/tags/v1", info["extra"], cwd=info["bare"])
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["commits"] == 0
    assert gitleaks["calls"] == []
    assert _namespace(clone) == ""


def test_finding_maps_to_its_pull_request(pr_repo, gitleaks):
    clone, info = pr_repo
    gitleaks["rows"] = [_finding(info["extra"])]
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["status"] == "findings"
    assert result["by_pull"] == [{"number": 1, "commits": 1, "rules": ["test-rule"]}]


def test_no_extra_commits_skips_gitleaks(pr_repo, gitleaks):
    clone, info = pr_repo
    _git("update-ref", "refs/pull/1/head", info["main"], cwd=info["bare"])
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert gitleaks["calls"] == []
    assert result["status"] == "clean"
    assert result["commits"] == 0
    assert result["refs"] == 2


def test_no_report_is_aborted_and_namespace_cleared(pr_repo, gitleaks):
    clone, _info = pr_repo
    gitleaks["report"] = False
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["status"] == "aborted"
    assert result["exit"] == 2
    assert _namespace(clone) == ""


def test_fetch_failure_runs_nothing(pr_repo, gitleaks, tmp_path):
    clone, _info = pr_repo
    _git("remote", "add", "gone", str(tmp_path / "missing.git"), cwd=clone)
    result = scanner.scan_pull_refs(clone, remote="gone")
    assert result["status"] == "fetch-failed"
    assert result["reason"]
    assert gitleaks["calls"] == []
    assert _namespace(clone) == ""


def test_stale_namespace_is_cleared_first(pr_repo, gitleaks):
    clone, info = pr_repo
    _git("update-ref", "refs/lmf-audit/pull/99", info["extra"], cwd=clone)
    scanner.scan_pull_refs(clone, remote="origin")
    assert all("pull/99" not in ref for seen in gitleaks["refs_seen"] for ref in seen)
    assert _namespace(clone) == ""


def test_exception_still_clears_namespace(pr_repo, gitleaks, monkeypatch):
    clone, _info = pr_repo

    def boom(*_a, **_k):
        raise RuntimeError("stand-in failure")

    monkeypatch.setattr(scanner, "_gitleaks_report", boom)
    with pytest.raises(RuntimeError):
        scanner.scan_pull_refs(clone, remote="origin")
    assert _namespace(clone) == ""


def test_no_github_remote(pr_repo, gitleaks):
    clone, _info = pr_repo  # origin is a local path, which is not GitHub
    result = scanner.scan_pull_refs(clone)
    assert result["status"] == "no-remote"
    assert gitleaks["calls"] == []


def test_github_remote_preferred_origin_first(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("remote", "add", "aaa", "https://github.com/example/other.git", cwd=repo)
    _git("remote", "add", "origin", "git@github.com:example/repo.git", cwd=repo)
    assert scanner._pick_pull_remote(str(repo), None) == ("origin", "example/repo")


# --- describe_pull_refs ----------------------------------------------------------

def _findings_result(ticket=None):
    return {"status": "findings", "remote": "origin", "repo": "example/repo", "refs": 2,
            "commits": 1, "elapsed": 0.4, "findings": [_finding("a" * 40)],
            "by_pull": [{"number": 1, "commits": 1, "rules": ["test-rule"]}],
            "ticket": ticket}


def test_describe_findings_names_numbers_and_rules_only():
    text = scanner.describe_pull_refs(_findings_result())
    assert ("Pull request refs: 2 pull request ref(s) fetched from origin, "
            "1 commit(s) on no branch or tag of the remote") in text
    assert "They are not reachable from any branch or tag of the repository." in text
    assert "history rewrite" not in text
    assert "#1: 1 commit(s), rules: test-rule" in text
    assert "REDACTED-placeholder" not in text
    assert "notes.txt" not in text
    assert "refs/pull/1/head" in text and "example/repo" in text
    assert f"git config --local {scanner.PULL_REFS_TICKET_KEY}" in text


def test_describe_with_ticket_recorded():
    text = scanner.describe_pull_refs(_findings_result(ticket="ticket-placeholder"))
    assert "recorded" in text
    assert "ticket-placeholder" in text
    assert "Support request (fill in nothing else)" not in text
    assert "#1: 1 commit(s)" in text


def test_ticket_read_from_local_config(pr_repo, gitleaks):
    clone, info = pr_repo
    _git("config", "--local", scanner.PULL_REFS_TICKET_KEY, "ticket-placeholder", cwd=clone)
    gitleaks["rows"] = [_finding(info["extra"])]
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["ticket"] == "ticket-placeholder"


# --- audit_repo section 4 ----------------------------------------------------------

@pytest.fixture
def audit_env(tmp_path, monkeypatch):
    calls = []
    state = {"visibility": "PUBLIC"}
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    monkeypatch.setattr(ra, "_describe_posture", lambda _p: "posture")
    monkeypatch.setattr(ra, "_fetch_posture", lambda *_a, **_k: {
        "visibility": state["visibility"], "repo": "example/repo",
        "reason": None if state["visibility"] else "no answer"})
    monkeypatch.setattr(scanner, "declared_visibility", lambda *_a, **_k: None)

    def fake_scan(repo_path=None, remote=None):
        calls.append(repo_path)
        return _findings_result()

    monkeypatch.setattr(scanner, "scan_pull_refs", fake_scan)
    return tmp_path, state, calls


def test_audit_public_prints_block(audit_env):
    path, _state, calls = audit_env
    report = ra.audit_repo(path)
    assert "Pull request refs: 2 pull request ref(s) fetched from origin" in report
    assert "#1: 1 commit(s), rules: test-rule" in report
    assert calls == [path]


def test_audit_private_not_checked(audit_env):
    path, state, calls = audit_env
    state["visibility"] = "PRIVATE"
    report = ra.audit_repo(path)
    assert "Pull request refs: not checked (repo is not public)" in report
    assert calls == []


def test_audit_unknown_visibility_not_checked(audit_env):
    path, state, calls = audit_env
    state["visibility"] = None
    report = ra.audit_repo(path)
    assert "Pull request refs: not checked (visibility could not be determined)" in report
    assert calls == []


def test_audit_declared_public_used_when_github_silent(audit_env, monkeypatch):
    path, state, calls = audit_env
    state["visibility"] = None
    monkeypatch.setattr(scanner, "declared_visibility", lambda *_a, **_k: "PUBLIC")
    ra.audit_repo(path)
    assert calls == [path]


def test_audit_skip_flag(audit_env):
    path, _state, calls = audit_env
    report = ra.audit_repo(path, skip_pull_refs=True)
    assert "Pull request refs: skipped (--skip-pull-refs)" in report
    assert calls == []


# --- real gitleaks, made-up rule -----------------------------------------------------

needs_gitleaks = pytest.mark.skipif(shutil.which("gitleaks") is None,
                                    reason="gitleaks is not on PATH")


@needs_gitleaks
def test_real_gitleaks_finds_text_only_a_pull_ref_keeps(pr_repo, tmp_path, monkeypatch):
    clone, _info = pr_repo
    config = tmp_path / "rules.toml"
    config.write_text('[[rules]]\nid = "test-rule"\nregex = \'\'\'placeholder text\'\'\'\n')
    monkeypatch.setattr(scanner, "write_merged_config",
                        lambda *a, **k: Path(shutil.copy(config, tmp_path / "merged.toml")))
    result = scanner.scan_pull_refs(clone, remote="origin")
    assert result["status"] == "findings", result.get("stderr")
    assert result["by_pull"] == [{"number": 1, "commits": 1, "rules": ["test-rule"]}]
    assert _namespace(clone) == ""
