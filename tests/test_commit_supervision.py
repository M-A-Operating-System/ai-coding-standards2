"""Tests for commit-supervision and violation lifecycle (issue #997).

Covers _check_path_rule_violations unit tests and integration tests for
_apply_result and _finalize_run_exhaustion with path_rules configured.
"""
import sys
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))
import pipeline_orchestrator as po
from pipeline_orchestrator import (
    STATUS_COMPLETE,
    STATUS_REVIEW,
    STATUS_BLOCKED,
    STATUS_FAILED,
    AgentDef,
    AgentRunResult,
    WorkItem,
    StepResult,
    _check_path_rule_violations,
    _finalize_run_exhaustion,
    _apply_result,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True)


def _make_bare_repo(tmp_path: Path) -> Path:
    """Create a bare repo (remote) and a worktree clone with an initial commit."""
    bare = tmp_path / "bare.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")

    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "config", "user.email", "test@test.com")
    _git(work, "config", "user.name", "Test")

    # Initial commit on main
    (work / "readme.txt").write_text("hello\n")
    _git(work, "add", "readme.txt")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "origin", "main")

    # Create and push the issue branch
    _git(work, "checkout", "-b", "issue-42")
    _git(work, "push", "origin", "issue-42")

    return work


def _make_agent(path_rules=None, review_loop=None, commit_after=True,
                name="03_execute/coder") -> AgentDef:
    return AgentDef(
        agent=name,
        phase=name.split("/")[0],
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test",
        commit_after=commit_after,
        flow="standard-delivery",
        flow_naming={"branch": "issue-{number}"},
        path_rules=path_rules or [],
        review_loop=review_loop,
    )


def _make_work_item(number: int = 42) -> WorkItem:
    return WorkItem(
        number=number, kind="issue", title="T",
        labels=set(),
        url=f"https://github.com/test/repo/issues/{number}",
    )


# ---------------------------------------------------------------------------
# _check_path_rule_violations unit tests
# ---------------------------------------------------------------------------

class TestCheckPathRuleViolations:
    """Unit tests for _check_path_rule_violations.

    Feature: Commit Supervision And Violation Lifecycle
    """

    def _setup_repo(self, tmp_path: Path):
        """Return a worktree with an initial commit on issue-42."""
        return _make_bare_repo(tmp_path)

    # Scenario: Detect net non-zero change on a read path
    def test_committed_change_on_read_path_is_violation(self, tmp_path):
        """A commit that modifies a file on a read path is a violation."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add standards file")

        rules = [{"glob": "standards/foo.json", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert violations == ["standards/foo.json"]

    # Scenario: Net-zero change passes supervision
    def test_net_zero_change_passes(self, tmp_path):
        """A file changed and then reverted is not a violation."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add standards file")

        # Push that commit as the branch baseline
        _git(work, "push", "origin", "issue-42")

        # Now change and revert: net diff is zero
        (work / "standards" / "foo.json").write_text('{"x": 1}\n')
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "change")
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "revert")

        rules = [{"glob": "standards/foo.json", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert violations == []

    # Scenario: Finding names every violating path
    def test_multiple_violating_paths_all_reported(self, tmp_path):
        """When two protected paths are modified, both appear in the result."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        (work / "standards" / "bar.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json", "standards/bar.json")
        _git(work, "commit", "-m", "add both files")

        rules = [
            {"glob": "standards/foo.json", "access": "read"},
            {"glob": "standards/bar.json", "access": "read"},
        ]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert sorted(violations) == ["standards/bar.json", "standards/foo.json"]

    # Scenario: Steps with no path_rules are not supervised and push normally
    def test_empty_path_rules_returns_no_violations(self, tmp_path):
        """Empty path_rules means no supervision."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add file")

        violations = _check_path_rule_violations(str(work), [], "origin/issue-42")
        assert violations == []

    # write-access rules do not trigger supervision
    def test_write_access_rule_is_not_supervised(self, tmp_path):
        """'write' access rules produce no supervision violations."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add file")

        rules = [{"glob": "standards/foo.json", "access": "write"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert violations == []

    # Scenario: Detect uncommitted worktree changes on a protected path
    def test_uncommitted_worktree_change_on_none_path_is_violation(self, tmp_path):
        """An uncommitted change to a 'none' path is a violation."""
        work = self._setup_repo(tmp_path)
        (work / ".claude").mkdir()
        (work / ".claude" / "agents").mkdir(parents=True)
        (work / ".claude" / "agents" / "new.md").write_text("agent\n")
        # NOT committed -- left in working tree

        rules = [{"glob": ".claude/agents/*", "access": "none"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert ".claude/agents/new.md" in violations

    def test_glob_wildcard_matches_subdirectory(self, tmp_path):
        """A glob like 'standards/**' matches files in subdirectories."""
        work = self._setup_repo(tmp_path)
        (work / "standards" / "sub").mkdir(parents=True)
        (work / "standards" / "sub" / "nested.json").write_text("{}\n")
        _git(work, "add", "standards/sub/nested.json")
        _git(work, "commit", "-m", "add nested")

        # fnmatch: 'standards/**' matches 'standards/sub/nested.json'
        rules = [{"glob": "standards/**", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert "standards/sub/nested.json" in violations

    def test_non_dict_rule_entries_skipped(self, tmp_path):
        """Non-dict entries in path_rules are skipped (resilience)."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add file")

        rules = ["not-a-dict", {"glob": "standards/foo.json", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        # The valid dict rule still fires
        assert violations == ["standards/foo.json"]

    # Scenario: More-specific write rule overrides broader read rule (RV-001)
    def test_specific_write_rule_overrides_broader_read_rule(self, tmp_path):
        """A more-specific 'write' rule overrides a broader 'read' rule for the same path.

        RV-001: a step with standards/** read and standards/foo.json write must
        not have commits to standards/foo.json flagged as violations.
        """
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add foo.json")

        (work / "standards" / "bar.json").write_text("{}\n")
        _git(work, "add", "standards/bar.json")
        _git(work, "commit", "-m", "add bar.json")

        # broader read + specific write: foo.json is allowed, bar.json is not
        rules = [
            {"glob": "standards/**", "access": "read"},
            {"glob": "standards/foo.json", "access": "write"},
        ]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert violations is not None
        assert "standards/foo.json" not in violations, (
            "standards/foo.json has a more-specific write rule and must not be a violation"
        )
        assert "standards/bar.json" in violations, (
            "standards/bar.json is only covered by the read rule and must be a violation"
        )

    def test_write_only_rules_no_supervision(self, tmp_path):
        """When all path_rules are 'write', supervision returns no violations."""
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "add foo.json")

        rules = [{"glob": "standards/**", "access": "write"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert violations == [], "write-only rules produce no violations"

    # Scenario: Guard failure returns None (STD-ARCH-014 fail-closed)
    def test_guard_failure_returns_none(self, tmp_path):
        """When the git subprocess fails, _check_path_rule_violations returns None."""
        work = self._setup_repo(tmp_path)
        rules = [{"glob": "standards/**", "access": "read"}]
        # Pass a base_ref that does not exist so git diff fails
        result = _check_path_rule_violations(
            str(work), rules, "origin/nonexistent-ref-99999",
        )
        assert result is None, (
            "guard must return None (fail-closed) when git subprocess fails"
        )

    # Scenario: Staged rename out of a protected path is caught (RV-002)
    def test_staged_rename_source_on_read_path_is_violation(self, tmp_path):
        """A staged rename whose source is on a read path is a violation.

        RV-002: git status shows 'R  old -> new'; the source path must also be
        checked so moving a protected file out of its governed path is caught.
        """
        work = self._setup_repo(tmp_path)
        (work / "standards").mkdir()
        src = work / "standards" / "foo.json"
        src.write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "baseline")
        _git(work, "push", "origin", "issue-42")

        (work / "other").mkdir()
        _git(work, "mv", "standards/foo.json", "other/bar.json")
        # Staged rename: not yet committed; supervision must catch the source path.

        rules = [{"glob": "standards/**", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert "standards/foo.json" in (violations or []), (
            "staged rename source on a protected path must be reported as a violation"
        )

    # Scenario: Staged rename destination on a read path is also caught
    def test_staged_rename_destination_on_read_path_is_violation(self, tmp_path):
        """A staged rename whose destination is on a read path is a violation."""
        work = self._setup_repo(tmp_path)
        (work / "other").mkdir()
        (work / "other" / "foo.json").write_text("{}\n")
        _git(work, "add", "other/foo.json")
        _git(work, "commit", "-m", "baseline")
        _git(work, "push", "origin", "issue-42")

        (work / "standards").mkdir()
        _git(work, "mv", "other/foo.json", "standards/bar.json")

        rules = [{"glob": "standards/**", "access": "read"}]
        violations = _check_path_rule_violations(
            str(work), rules, "origin/issue-42",
        )
        assert "standards/bar.json" in (violations or []), (
            "staged rename destination on a protected path must be reported as a violation"
        )


# ---------------------------------------------------------------------------
# _apply_result supervision integration tests
# ---------------------------------------------------------------------------

class TestApplyResultSupervision:
    """Integration tests for path-rule supervision in _apply_result.

    Feature: Commit Supervision And Violation Lifecycle
    """

    def _make_gh(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh.get_issue_labels.return_value = set()
        return gh

    def _make_result(self, outcome="complete", output="", captured=""):
        return AgentRunResult(
            returncode=0, success=True, captured_tail=captured,
            timed_out=False, rate_limited=False,
        )

    def _make_step_result(self, outcome="complete"):
        return StepResult(outcome=outcome, summary="done")

    # Scenario: Steps with no path_rules are not supervised and push normally
    def test_no_path_rules_push_proceeds_normally(self, tmp_path, monkeypatch):
        """When a step has no path_rules, supervision is skipped."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(path_rules=[])
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        pushed_shas = []

        def fake_push(a, w, *, cwd=None, pushed=None):
            if pushed is not None:
                pushed["sha"] = "abc123"
                pushed_shas.append("abc123")
            return None

        monkeypatch.setattr(po, "_push_step_branch", fake_push)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_announce_and_prompt", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_compute_human_review_override",
                            MagicMock(return_value=(STATUS_COMPLETE, False, [])))
        monkeypatch.setattr(po, "_resolve_applied_status",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_apply_epic_integration",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_emit_terminal_audit", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )
        assert len(pushed_shas) == 1, "push should have been called once"

    # Scenario: Block push and re-invoke via review_loop on violation
    def test_violation_with_review_loop_triggers_review_status(self, tmp_path, monkeypatch):
        """A violation on a step with review_loop sets final_status to :review."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        push_called = []

        def fake_push(a, w, *, cwd=None, pushed=None):
            push_called.append(True)
            return None

        monkeypatch.setattr(po, "_push_step_branch", fake_push)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_announce_and_prompt", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_compute_human_review_override",
                            MagicMock(return_value=(STATUS_REVIEW, False, [])))
        monkeypatch.setattr(po, "_resolve_applied_status",
                            MagicMock(return_value=STATUS_REVIEW))
        monkeypatch.setattr(po, "_apply_epic_integration",
                            MagicMock(return_value=STATUS_REVIEW))
        monkeypatch.setattr(po, "_emit_terminal_audit", MagicMock())
        monkeypatch.setattr(po, "_handle_review_loop",
                            MagicMock(return_value=set()))
        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a))

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        # Push must NOT have been called (blocked by supervision)
        assert not push_called, "push should not be called on violation"
        # Terminal status should include :review
        assert STATUS_REVIEW in applied_statuses
        # Artefact must name the violating path (RV-003)
        assert artefact_calls, "_post_artefact_if_present must have been called"
        passed_step_result = artefact_calls[0][3]  # positional: gh, agent, wi, step_result
        assert "standards/foo.json" in (passed_step_result.output or ""), (
            "artefact output must name the violating path"
        )

    # Scenario: Cycle cap reached ends the step blocked without pushing
    def test_violation_at_cycle_cap_applies_blocked(self, tmp_path, monkeypatch):
        """A violation after the review_loop has used all its cycles applies :blocked."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()
        gh.get_issue_labels.return_value = {"review-cycle:3"}

        push_called = []
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: push_called.append(True) or None)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert stop is True, "should stop dispatching"
        assert not push_called, "push must not be called on violation"
        assert applied_statuses == [STATUS_BLOCKED]

    # Scenario: No review_loop present ends the step blocked without pushing
    def test_violation_without_review_loop_applies_blocked(self, tmp_path, monkeypatch):
        """A violation on a step with no review_loop applies :blocked."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
            review_loop=None,
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        push_called = []
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: push_called.append(True) or None)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert stop is True, "should stop dispatching"
        assert not push_called, "push must not be called on violation"
        assert STATUS_BLOCKED in applied_statuses

    # Scenario: Guard failure (git subprocess fails) blocks push (STD-ARCH-014)
    def test_guard_failure_applies_blocked_not_pushed(self, tmp_path, monkeypatch):
        """When _check_path_rule_violations returns None, push is blocked (STD-ARCH-014)."""
        work = _make_bare_repo(tmp_path)
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        push_called = []
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: push_called.append(True) or None)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        # Force guard to fail by making _check_path_rule_violations return None
        monkeypatch.setattr(po, "_check_path_rule_violations", lambda *a, **kw: None)

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert stop is True, "should stop dispatching"
        assert not push_called, "push must not be called when guard fails"
        assert STATUS_BLOCKED in applied_statuses

    # Scenario: Finding names every violating path
    def test_violation_finding_names_all_violating_paths(self, tmp_path, monkeypatch):
        """The violation comment names all protected paths that were modified."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        (work / "standards" / "bar.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json", "standards/bar.json")
        _git(work, "commit", "-m", "step commits both")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[
                {"glob": "standards/foo.json", "access": "read"},
                {"glob": "standards/bar.json", "access": "read"},
            ],
            review_loop=None,
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()
        posted_bodies = []
        gh.post_comment.side_effect = lambda n, body: posted_bodies.append(body)

        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        combined = " ".join(posted_bodies)
        assert "standards/foo.json" in combined
        assert "standards/bar.json" in combined


# ---------------------------------------------------------------------------
# _finalize_run_exhaustion supervision tests (salvage path)
# ---------------------------------------------------------------------------

class TestFinalizeRunExhaustionSupervision:
    """Supervision of salvage commits created for budget-exhausted steps.

    Feature: Commit Supervision And Violation Lifecycle
    Scenario: Salvage commit on a protected path blocks the push
    """

    def _make_result(self):
        return AgentRunResult(
            returncode=0, success=False, captured_tail="",
            timed_out=False, rate_limited=False,
        )

    def _make_gh(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh.get_issue_labels.return_value = set()
        return gh

    # Scenario: Salvage commit on a protected path blocks the push
    def test_salvage_violation_applies_blocked_not_exhausted(self, tmp_path, monkeypatch):
        """When the worktree has protected-path changes, salvage is blocked."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "uncommitted in worktree -- not yet pushed")
        # The commit exists in the worktree but NOT yet on origin/issue-42
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        salvage_called = []
        monkeypatch.setattr(po, "_salvage_exhausted_worktree",
                            lambda *a, **kw: salvage_called.append(True) or None)
        apply_exhausted_called = []
        monkeypatch.setattr(po, "_apply_exhausted",
                            lambda *a, **kw: apply_exhausted_called.append(True))
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert not salvage_called, "salvage must not run when supervision blocks"
        assert not apply_exhausted_called, ":exhausted must not apply on supervision block"
        assert STATUS_BLOCKED in applied_statuses

    # Scenario: Artefact comment and step record carry supervision results (salvage path)
    def test_salvage_violation_posts_artefact_with_paths_checked(self, tmp_path, monkeypatch):
        """Salvage violation posts an artefact listing paths checked and violations (issue #998 R3)."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "uncommitted in worktree -- not yet pushed")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert artefact_calls, "_post_artefact_if_present must have been called on salvage violation"
        sv_output = artefact_calls[0][3].output or ""
        assert "standards/**" in sv_output, "artefact must list the supervised glob"
        assert "standards/foo.json" in sv_output, "artefact must name the violating path"
        assert "Paths checked" in sv_output

    def test_clean_salvage_posts_artefact_with_paths_checked(self, tmp_path, monkeypatch):
        """A salvage with no violations still posts the paths-checked artefact (issue #998 R3)."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_salvage_exhausted_worktree", lambda *a, **kw: None)
        monkeypatch.setattr(po, "_apply_exhausted", MagicMock())
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        count = _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert count == 0
        assert artefact_calls, "a clean salvage must still post the supervision artefact"
        sv_output = artefact_calls[0][3].output or ""
        assert "standards/**" in sv_output, "artefact must list the supervised glob"
        assert "No violations found" in sv_output

    def test_write_only_rules_salvage_posts_no_supervision_artefact(self, tmp_path, monkeypatch):
        """A salvage under write-only rules has nothing supervised, so it posts no supervision artefact."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(path_rules=[{"glob": "src/**", "access": "write"}])
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_salvage_exhausted_worktree", lambda *a, **kw: None)
        monkeypatch.setattr(po, "_apply_exhausted", MagicMock())
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert not artefact_calls, "no supervision artefact when no read/none rule exists"

    # Scenario: Guard failure during salvage blocks the push (STD-ARCH-014)
    def test_guard_failure_applies_blocked_in_salvage(self, tmp_path, monkeypatch):
        """When the guard returns None during salvage, salvage is blocked (STD-ARCH-014)."""
        work = _make_bare_repo(tmp_path)
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        # Force guard to fail
        monkeypatch.setattr(po, "_check_path_rule_violations", lambda *a, **kw: None)

        salvage_called = []
        monkeypatch.setattr(po, "_salvage_exhausted_worktree",
                            lambda *a, **kw: salvage_called.append(True) or None)
        apply_exhausted_called = []
        monkeypatch.setattr(po, "_apply_exhausted",
                            lambda *a, **kw: apply_exhausted_called.append(True))
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert not salvage_called, "salvage must not run when guard fails"
        assert not apply_exhausted_called, ":exhausted must not apply when guard fails"
        assert STATUS_BLOCKED in applied_statuses

    # Steps with no path_rules proceed normally through salvage
    def test_no_path_rules_salvage_proceeds_normally(self, tmp_path, monkeypatch):
        """Without path_rules, salvage runs as usual."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(path_rules=[])
        wi = _make_work_item()
        result = self._make_result()
        gh = self._make_gh()

        salvage_called = []
        monkeypatch.setattr(po, "_salvage_exhausted_worktree",
                            lambda *a, **kw: salvage_called.append(True) or None)
        monkeypatch.setattr(po, "_apply_exhausted", MagicMock())
        monkeypatch.setattr(po, "_emit_audit_event", MagicMock())

        _finalize_run_exhaustion(
            agent, wi, result, 0.0, gh, "sid", "test/repo",
            worktree=str(work),
        )

        assert salvage_called, "salvage should run when no path_rules"


# ---------------------------------------------------------------------------
# Mode parity, reporting, and violation count tests (issue #998)
# ---------------------------------------------------------------------------

class TestModeParity:
    """Mode parity: interactive-result blocks on the same violation as headless.

    Feature: Mode Parity Violation Lifecycle Completion Reporting And Documentation
    Scenario: Interactive-result mode blocks on the same path violation as headless
    """

    def _make_gh(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh.get_issue_labels.return_value = set()
        return gh

    def _make_result(self):
        return AgentRunResult(
            returncode=0, success=True, captured_tail="",
            timed_out=False, rate_limited=False,
        )

    def _make_step_result(self):
        return StepResult(outcome=STATUS_COMPLETE, summary="done")

    # Scenario: Interactive-result mode blocks on the same path violation as headless
    def test_interactive_result_violation_applies_blocked(self, tmp_path, monkeypatch):
        """--interactive-result blocks on a path violation the same as headless."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        push_called = []
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: push_called.append(True) or None)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        # Simulate --interactive-result: no pre-agent worktree; push from current dir.
        monkeypatch.setattr(po, "_interactive_push_cwd",
                            lambda *a, **kw: (str(work), None))

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            "",  # no pre_agent_worktree -- interactive path
            0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
            performed_by="human",
        )

        assert stop is True, "should stop dispatching"
        assert not push_called, "push must not be called on violation"
        assert STATUS_BLOCKED in applied_statuses

    def test_interactive_result_violation_at_cycle_cap_applies_blocked(self, tmp_path, monkeypatch):
        """--interactive-result ends :blocked when the review_loop is spent and the violation persists."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()
        gh.get_issue_labels.return_value = {"review-cycle:3"}

        push_called = []
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: push_called.append(True) or None)
        applied_statuses = []
        monkeypatch.setattr(po, "_apply_terminal_status",
                            lambda *a, **kw: applied_statuses.append(a[3]))
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_interactive_push_cwd",
                            lambda *a, **kw: (str(work), None))

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            "",  # no pre_agent_worktree -- interactive path
            0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
            performed_by="human",
        )

        assert stop is True, "should stop dispatching"
        assert not push_called, "push must not be called on violation"
        assert applied_statuses == [STATUS_BLOCKED]


class TestSupervisionReporting:
    """Supervision results appear in the artefact comment and step record.

    Feature: Mode Parity Violation Lifecycle Completion Reporting And Documentation
    Scenario: Artefact comment and step record carry supervision results
    """

    def _make_gh(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh.get_issue_labels.return_value = set()
        return gh

    def _make_result(self):
        return AgentRunResult(
            returncode=0, success=True, captured_tail="",
            timed_out=False, rate_limited=False,
        )

    def _make_step_result(self):
        return StepResult(outcome=STATUS_COMPLETE, summary="done")

    # Scenario: Artefact comment lists paths checked when no violations found
    def test_no_violation_supervision_artefact_lists_paths_checked(self, tmp_path, monkeypatch):
        """When supervision runs and finds no violations, an artefact lists the paths checked."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: (kw.get("pushed") or {}).update({"sha": "abc"}) or None)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_announce_and_prompt", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_compute_human_review_override",
                            MagicMock(return_value=(STATUS_COMPLETE, False, [])))
        monkeypatch.setattr(po, "_resolve_applied_status",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_apply_epic_integration",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_emit_terminal_audit", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        # Find the supervision artefact (the one with "Commit supervision" in output).
        supervision_artefacts = [
            call for call in artefact_calls
            if call[3] is not None and "Commit supervision" in (call[3].output or "")
        ]
        assert supervision_artefacts, "supervision artefact must be posted after a no-violation run"
        sv_output = supervision_artefacts[0][3].output
        assert "standards/**" in sv_output, "artefact must list the supervised glob"
        assert "No violations found" in sv_output

    # Write-only rules leave nothing to supervise, so no supervision artefact is posted
    def test_write_only_rules_post_no_supervision_artefact(self, tmp_path, monkeypatch):
        """A step with only write-access rules has nothing supervised, so no artefact claims a clean check."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "write"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: (kw.get("pushed") or {}).update({"sha": "abc"}) or None)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_announce_and_prompt", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_compute_human_review_override",
                            MagicMock(return_value=(STATUS_COMPLETE, False, [])))
        monkeypatch.setattr(po, "_resolve_applied_status",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_apply_epic_integration",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_emit_terminal_audit", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        # Find the supervision artefact (the one with "Commit supervision" in output).
        supervision_artefacts = [
            call for call in artefact_calls
            if call[3] is not None and "Commit supervision" in (call[3].output or "")
        ]
        assert not supervision_artefacts, "no supervision artefact when no read/none rule exists"

    # Scenario: Artefact comment lists paths checked when violations found (blocked)
    def test_blocked_violation_artefact_lists_paths_checked(self, tmp_path, monkeypatch):
        """When supervision blocks the step, the artefact lists paths checked and violations."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/foo.json", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        artefact_calls = []
        monkeypatch.setattr(po, "_post_artefact_if_present",
                            lambda *a, **kw: artefact_calls.append(a) or True)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", MagicMock(return_value={}))
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())

        stop = _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert stop is True
        # Supervision artefact must list the paths checked and the violation.
        supervision_artefacts = [
            call for call in artefact_calls
            if call[3] is not None and "Commit supervision" in (call[3].output or "")
        ]
        assert supervision_artefacts, "supervision artefact must be posted on violation"
        sv_output = supervision_artefacts[0][3].output
        assert "standards/foo.json" in sv_output, "artefact must list the violating path"
        assert "Paths checked" in sv_output, "artefact must list paths checked"

    # Scenario: Step record carries a violation count
    def test_violation_count_in_step_record(self, tmp_path, monkeypatch):
        """When supervision finds violations, the step record carries a violation_count."""
        work = _make_bare_repo(tmp_path)
        (work / "standards").mkdir()
        (work / "standards" / "foo.json").write_text("{}\n")
        (work / "standards" / "bar.json").write_text("{}\n")
        _git(work, "add", "standards/foo.json", "standards/bar.json")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[
                {"glob": "standards/foo.json", "access": "read"},
                {"glob": "standards/bar.json", "access": "read"},
            ],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        metrics_calls = []

        def fake_build_metrics(*args, violation_count=None, **kwargs):
            metrics_calls.append({"violation_count": violation_count})
            return {}

        monkeypatch.setattr(po, "_post_artefact_if_present", MagicMock(return_value=True))
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", fake_build_metrics)
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert metrics_calls, "_build_step_metrics must have been called"
        assert metrics_calls[0]["violation_count"] == 2, (
            "step record must carry the number of violating paths"
        )

    # Scenario: Step record carries violation_count=0 when supervision finds no violations
    def test_zero_violation_count_in_step_record_on_clean_run(self, tmp_path, monkeypatch):
        """When supervision runs and finds no violations, violation_count is 0."""
        work = _make_bare_repo(tmp_path)
        (work / "src").mkdir()
        (work / "src" / "app.py").write_text("x=1\n")
        _git(work, "add", "src/app.py")
        _git(work, "commit", "-m", "step commit")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        agent = _make_agent(
            path_rules=[{"glob": "standards/**", "access": "read"}],
        )
        wi = _make_work_item()
        result = self._make_result()
        step_result = self._make_step_result()
        gh = self._make_gh()

        metrics_calls = []

        def fake_build_metrics(*args, violation_count=None, **kwargs):
            metrics_calls.append({"violation_count": violation_count})
            return {}

        monkeypatch.setattr(po, "_post_artefact_if_present", MagicMock(return_value=True))
        monkeypatch.setattr(po, "_push_step_branch",
                            lambda *a, **kw: (kw.get("pushed") or {}).update({"sha": "abc"}) or None)
        monkeypatch.setattr(po, "_apply_terminal_status", MagicMock())
        monkeypatch.setattr(po, "_announce_and_prompt", MagicMock())
        monkeypatch.setattr(po, "_build_step_metrics", fake_build_metrics)
        monkeypatch.setattr(po, "_post_cycle_metrics", MagicMock())
        monkeypatch.setattr(po, "_remove_run_worktree", MagicMock())
        monkeypatch.setattr(po, "_compute_human_review_override",
                            MagicMock(return_value=(STATUS_COMPLETE, False, [])))
        monkeypatch.setattr(po, "_resolve_applied_status",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_apply_epic_integration",
                            MagicMock(return_value=STATUS_COMPLETE))
        monkeypatch.setattr(po, "_emit_terminal_audit", MagicMock())

        _apply_result(
            agent, wi, result, STATUS_COMPLETE, "",
            str(work), 0.0, 0, set(), None, gh, "sid", "test/repo", {},
            step_result=step_result,
        )

        assert metrics_calls, "_build_step_metrics must have been called"
        # Find the final metrics call (last call is the main one).
        assert metrics_calls[-1]["violation_count"] == 0, (
            "step record must carry violation_count=0 when supervision found no violations"
        )
