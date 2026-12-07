"""A step's worktree setup must survive the main checkout holding the issue branch.

Issue #822: `git worktree add -B <branch>` cannot reset a branch that another
working tree has checked out. A step that ran git in the shared checkout (docs or
PR creation) can leave it on the issue branch, and the next step then failed with
`cannot force update the branch ... used by worktree at ...`.

These tests use real git (a bare origin and a clone), because the failure is git's
own refusal and a mocked subprocess cannot reproduce it.
"""
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as orch

BRANCH = "issue-822"


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _head(cwd):
    return _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone whose origin has `issue-822`, with the orchestrator pointed at it."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)
    _git(work, "config", "user.email", "t@example.invalid")
    _git(work, "config", "user.name", "t")
    (work / "README.md").write_text("x\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    _git(work, "push", "-q", "origin", "main")
    _git(work, "checkout", "-q", "-b", BRANCH)
    _git(work, "commit", "-q", "--allow-empty", "-m", "placeholder")
    _git(work, "push", "-q", "-u", "origin", BRANCH)
    _git(work, "checkout", "-q", "main")
    monkeypatch.chdir(work)
    monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktrees")
    monkeypatch.setattr(orch, "_recover_unpushed_commits", lambda branch: None)
    return work


def test_clean_main_checkout_holding_the_branch_is_detached(repo):
    """The reported failure: the main checkout is left on the issue branch."""
    _git(repo, "checkout", "-q", BRANCH)
    assert _head(repo) == BRANCH

    path = orch._create_run_worktree(BRANCH)

    assert _head(path) == BRANCH, "the run gets the branch in its own worktree"
    assert _head(repo) == "HEAD", "the main checkout is detached to make room"


def test_main_checkout_on_another_branch_is_left_alone(repo):
    path = orch._create_run_worktree(BRANCH)

    assert _head(path) == BRANCH
    assert _head(repo) == "main"


def test_dirty_main_checkout_is_not_touched_and_the_error_says_how_to_fix_it(repo):
    _git(repo, "checkout", "-q", BRANCH)
    (repo / "README.md").write_text("uncommitted\n")

    with pytest.raises(RuntimeError) as err:
        orch._create_run_worktree(BRANCH)

    message = str(err.value)
    assert "uncommitted changes" in message
    assert "switch --detach" in message
    assert ":failed label" in message
    assert _head(repo) == BRANCH, "a dirty checkout is never moved"
    assert (repo / "README.md").read_text() == "uncommitted\n"


def test_branch_held_by_another_run_worktree_is_left_alone(repo, tmp_path):
    """Only the main checkout is released; another run's worktree is not ours."""
    other = tmp_path / "other-run"
    _git(repo, "worktree", "add", "-q", str(other), BRANCH)
    assert _head(other) == BRANCH

    with pytest.raises(RuntimeError) as err:
        orch._create_run_worktree(BRANCH)

    assert "used by worktree" in str(err.value)
    assert ":failed label" in str(err.value)
    assert _head(other) == BRANCH, "the other run's worktree is untouched"


def test_release_is_a_noop_when_git_lists_nothing():
    from unittest.mock import MagicMock, patch

    with patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="", stderr="")) as run:
        orch._release_branch_from_main_checkout(BRANCH)

    assert run.call_count == 1, "only the listing ran; no status or checkout"
