"""The secret-file ignore patterns: one list, the writer, the local item.

The writer must never hide a tracked file. An ignore pattern does not untrack
a file git already tracks, so every tracked match comes back to the caller.
"""
import subprocess
import sys
from pathlib import Path

import pytest

import repo_auditor as ra

_ORGANIZE_SCRIPTS = Path(__file__).resolve().parents[2] / "organize-project" / "scripts"


def _git(repo: Path, *args: str) -> None:
    # The machine's global hooks would refuse these deliberately bad fixture
    # commits; the scratch repo runs with no hooks at all.
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo,
                   check=True, capture_output=True, text=True)


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path.resolve() / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    return repo


# --- the unified list ------------------------------------------------------

def test_unified_list_has_fourteen_entries_and_old_names_alias_it():
    assert len(ra.SECRET_FILE_PATTERNS) == 14
    assert len(set(ra.SECRET_FILE_PATTERNS)) == 14
    assert "*.keystore" in ra.SECRET_FILE_PATTERNS
    assert ra.REQUIRED_GITIGNORE_PATTERNS is ra.SECRET_FILE_PATTERNS
    assert ra.DANGEROUS_FILE_PATTERNS is ra.SECRET_FILE_PATTERNS


def test_check_gitignore_complete_and_empty(tmp_path):
    (tmp_path / ".gitignore").write_text("\n".join(ra.SECRET_FILE_PATTERNS) + "\n")
    missing, present = ra.check_gitignore(tmp_path)
    assert missing == [] and len(present) == 14

    (tmp_path / ".gitignore").write_text("")
    missing, present = ra.check_gitignore(tmp_path)
    assert len(missing) == 14 and present == []


def test_history_check_reads_the_unified_list(git_repo):
    (git_repo / "release.keystore").write_text("x")
    _git(git_repo, "add", "release.keystore")
    _git(git_repo, "commit", "-q", "-m", "add keystore")
    assert "release.keystore" in ra.check_dangerous_committed_files(git_repo)



def _commit_files(repo: Path, *paths: str) -> None:
    for rel in paths:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("placeholder\n")
    _git(repo, "add", "-f", *paths)
    _git(repo, "commit", "-q", "-m", "add files")


def test_history_skips_placeholders_and_keeps_real_env(git_repo):
    _commit_files(git_repo, ".env.example", ".env.sample", "terraform.tfvars.template", ".env")
    found = ra.check_dangerous_committed_files(git_repo)
    assert ".env" in found
    assert ".env.example" not in found
    assert ".env.sample" not in found
    assert "terraform.tfvars.template" not in found


def test_history_matches_at_any_depth(git_repo):
    _commit_files(git_repo, "backend/.env", "backend/.env.example",
                  "infra/live/terraform.tfstate")
    found = ra.check_dangerous_committed_files(git_repo)
    assert "backend/.env" in found
    assert "infra/live/terraform.tfstate" in found
    assert "backend/.env.example" not in found

# --- ensure_gitignore_patterns ---------------------------------------------

def test_creates_gitignore_when_absent(tmp_path):
    result = ra.ensure_gitignore_patterns(tmp_path)
    text = (tmp_path / ".gitignore").read_text()
    assert text.startswith(ra.GITIGNORE_BLOCK_HEADER + "\n")
    assert result["written"] == ra.SECRET_FILE_PATTERNS
    assert len(result["missing_before"]) == 14
    assert len(result["present_after"]) == 14
    assert result["path"] == tmp_path / ".gitignore"


def test_appends_only_the_missing_patterns(tmp_path):
    (tmp_path / ".gitignore").write_text("node_modules/\n.env\n*.pem")
    result = ra.ensure_gitignore_patterns(tmp_path)
    text = (tmp_path / ".gitignore").read_text()
    assert text.startswith("node_modules/\n.env\n*.pem\n\n" + ra.GITIGNORE_BLOCK_HEADER)
    assert ".env" not in result["written"] and "*.pem" not in result["written"]
    assert len(result["written"]) == 12
    assert text.count("\n.env\n") == 1
    assert ra.check_gitignore(tmp_path)[0] == []


def test_second_call_writes_nothing(tmp_path):
    ra.ensure_gitignore_patterns(tmp_path)
    before = (tmp_path / ".gitignore").read_text()
    result = ra.ensure_gitignore_patterns(tmp_path)
    assert result["written"] == []
    assert result["missing_before"] == []
    assert (tmp_path / ".gitignore").read_text() == before
    assert before.count(ra.GITIGNORE_BLOCK_HEADER) == 1


def test_dry_run_touches_nothing(tmp_path):
    result = ra.ensure_gitignore_patterns(tmp_path, write=False)
    assert not (tmp_path / ".gitignore").exists()
    assert result["written"] == []
    assert len(result["missing_before"]) == 14

    (tmp_path / ".gitignore").write_text("dist/\n")
    ra.ensure_gitignore_patterns(tmp_path, write=False)
    assert (tmp_path / ".gitignore").read_text() == "dist/\n"


def test_tracked_env_is_reported_and_pattern_still_written(git_repo):
    (git_repo / ".env").write_text("TOKEN=placeholder\n")
    (git_repo / "app").mkdir()
    (git_repo / "app" / "server.pem").write_text("placeholder\n")
    (git_repo / "README.md").write_text("readme\n")
    _git(git_repo, "add", ".env", "app/server.pem", "README.md")
    _git(git_repo, "commit", "-q", "-m", "init")

    result = ra.ensure_gitignore_patterns(git_repo)
    assert result["tracked_matches"] == [".env", "app/server.pem"]
    assert ".env" in result["written"]
    assert ".env" in (git_repo / ".gitignore").read_text().splitlines()
    lines = ra.tracked_match_lines(result["tracked_matches"])
    assert "already tracked; the pattern does not untrack it" in lines[0]
    assert "git rm --cached .env" in lines[0]



def test_block_keeps_env_example_committable(tmp_path):
    ra.ensure_gitignore_patterns(tmp_path)
    lines = (tmp_path / ".gitignore").read_text().splitlines()
    assert lines[lines.index(".env.*") + 1] == "!.env.example"
    assert lines.count("!.env.example") == 1
    assert ra.check_gitignore(tmp_path)[0] == []
    assert "!.env.example" not in ra.SECRET_FILE_PATTERNS


def test_no_negation_when_env_star_already_present(tmp_path):
    (tmp_path / ".gitignore").write_text(".env.*\n")
    result = ra.ensure_gitignore_patterns(tmp_path)
    assert ".env.*" not in result["written"]
    assert "!.env.example" not in (tmp_path / ".gitignore").read_text()


def test_tracked_placeholder_is_not_a_match(git_repo):
    _commit_files(git_repo, ".env.example", "backend/.env")
    result = ra.ensure_gitignore_patterns(git_repo)
    assert result["tracked_matches"] == ["backend/.env"]

# --- the local proposal item -----------------------------------------------

def test_propose_local_item_present_when_patterns_missing(tmp_path):
    (tmp_path / ".gitignore").write_text(".env\n")
    [item] = ra.propose_local(tmp_path)
    assert item["id"] == "gitignore-patterns"
    assert item["group"] == "default"
    assert item["current"] == "1/14 present"
    assert item["proposed"] == "14/14"
    assert item["in_place"] is False
    assert set(item) == {"id", "group", "setting", "current", "proposed", "reason",
                         "consequence", "in_place", "unreadable"}
    text = ra.describe_local_proposal([item])
    assert text.startswith("Local proposal (this checkout;")
    assert "gitignore-patterns: .gitignore secret-file patterns: 1/14 present -> 14/14" in text


def test_propose_local_in_place_when_complete(tmp_path):
    ra.ensure_gitignore_patterns(tmp_path)
    [item] = ra.propose_local(tmp_path)
    assert item["in_place"] is True
    assert "(none; already in place)" in ra.describe_local_proposal([item])


def test_audit_propose_shows_local_item_with_no_remote(git_repo, monkeypatch):
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    report = ra.audit_repo(git_repo, propose=True)
    assert "Local proposal (this checkout" in report
    assert "gitignore-patterns: .gitignore secret-file patterns: 0/14 present -> 14/14" in report
    assert "0/14 required patterns" in report


# --- apply_to_repo -----------------------------------------------------------

def test_unknown_id_with_valid_local_id_applies_nothing(git_repo):
    code, report = ra.apply_to_repo(["gitignore-patterns", "no-such-item"], git_repo)
    assert code == 2
    assert "unknown item id(s): no-such-item; nothing applied" in report
    assert "gitignore-patterns" in report  # listed among the known ids
    assert not (git_repo / ".gitignore").exists()


def test_local_id_applies_without_github(git_repo, monkeypatch):
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    code, report = ra.apply_to_repo(["gitignore-patterns"], git_repo)
    assert code == 0
    assert "gitignore-patterns: applied" in report
    assert "before: 0/14 present" in report
    assert "after:  14/14 present" in report
    assert ra.check_gitignore(git_repo)[0] == []

    code, report = ra.apply_to_repo(["gitignore-patterns"], git_repo)
    assert code == 0
    assert "gitignore-patterns: already set" in report


def test_apply_reports_tracked_match(git_repo, monkeypatch):
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    (git_repo / ".env").write_text("TOKEN=placeholder\n")
    _git(git_repo, "add", ".env")
    _git(git_repo, "commit", "-q", "-m", "init")
    code, report = ra.apply_to_repo(["gitignore-patterns"], git_repo)
    assert code == 0
    assert ".env: already tracked; the pattern does not untrack it." in report
    assert "git rm --cached .env" in report


def test_github_id_without_github_module_applies_nothing(git_repo, monkeypatch):
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    code, report = ra.apply_to_repo(["wiki-off", "gitignore-patterns"], git_repo)
    assert code == 1
    assert "nothing applied" in report
    assert not (git_repo / ".gitignore").exists()


def test_no_ids_prints_local_proposal_and_writes_nothing(git_repo, monkeypatch):
    monkeypatch.setattr(ra, "_load_github_protections", lambda: None)
    code, report = ra.apply_to_repo([], git_repo)
    assert code == 0
    assert "no item ids given; nothing applied" in report
    assert "Local proposal (this checkout" in report
    assert not (git_repo / ".gitignore").exists()


# --- organize-project --------------------------------------------------------

def _organize_project():
    if str(_ORGANIZE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_ORGANIZE_SCRIPTS))
    import organize_project  # type: ignore
    return organize_project


def _run_organize(monkeypatch, path: Path, *flags: str) -> None:
    op = _organize_project()
    monkeypatch.setattr(sys, "argv", ["organize_project.py", str(path), *flags])
    op.main()


def test_organize_adds_block_in_git_repo(git_repo, monkeypatch, capsys):
    (git_repo / ".gitignore").write_text("dist/\n")
    _run_organize(monkeypatch, git_repo, "--yes")
    text = (git_repo / ".gitignore").read_text()
    assert text.startswith("dist/\n\n" + ra.GITIGNORE_BLOCK_HEADER)
    assert ra.check_gitignore(git_repo)[0] == []
    assert "✓ .gitignore (14 patterns added)" in capsys.readouterr().out

    _run_organize(monkeypatch, git_repo, "--yes")
    assert "✓ .gitignore (all patterns present)" in capsys.readouterr().out


def test_organize_dry_run_writes_nothing(git_repo, monkeypatch, capsys):
    _run_organize(monkeypatch, git_repo, "--dry-run")
    assert not (git_repo / ".gitignore").exists()
    assert "14 .gitignore patterns" in capsys.readouterr().out


def test_organize_skips_non_git_dir(tmp_path, monkeypatch, capsys):
    project = tmp_path.resolve() / "plain"
    project.mkdir()
    _run_organize(monkeypatch, project, "--yes")
    assert not (project / ".gitignore").exists()
    assert ".gitignore" not in capsys.readouterr().out
