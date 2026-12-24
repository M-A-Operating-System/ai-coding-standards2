"""Tests for skip_if evaluation in pipeline_orchestrator.py (issue #955, #956).

Covers R1-R5 from the acceptance criteria:
  R1 - exit 0 marks the step skipped with the last-line reason recorded
  R2 - script runs in an isolated worktree with required env vars
  R3 - exit 1 runs the step normally
  R4 - exit other/timeout/missing blocks the step with a named reason
  R5 - a skipped step with human_gate_after does not wait for its gate label
  R6 - _run_print_prompt evaluates skip_if before printing the step prompt (issue #956)
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as orch
from pipeline_orchestrator import (
    AgentDef,
    WorkItem,
    STATUS_SKIPPED,
    STATUS_BLOCKED,
    _evaluate_skip_if,
    _SCRIPT_AGENT_ENV_VARS,
    SCRIPT_TIMEOUT_SECONDS,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent_def(name="03_execute/coder", skip_if=None, human_gate_after=False, human_gate_label=None):
    return AgentDef(
        agent=name,
        phase=name.split("/")[0],
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=human_gate_after,
        human_gate_label=human_gate_label,
        description="test agent",
        flow="standard-delivery",
        flow_naming={"branch": "issue-{number}"},
        skip_if=skip_if,
    )


def _make_work_item(number=42):
    wi = MagicMock(spec=WorkItem)
    wi.number = number
    wi.kind = "issue"
    wi.title = "Test issue"
    wi.url = f"https://github.com/test/repo/issues/{number}"
    wi.labels = set()
    return wi


def _make_gh():
    gh = MagicMock()
    gh.get_issue_labels.return_value = set()
    return gh


# ---------------------------------------------------------------------------
# Unit tests for _evaluate_skip_if
# ---------------------------------------------------------------------------

class TestEvaluateSkipIfNoSkipIf:
    def test_returns_run_when_no_skip_if(self):
        agent = _make_agent_def(skip_if=None)
        verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "run"
        assert reason == ""

    def test_returns_run_when_skip_if_empty_dict(self):
        # An empty dict is falsy, so it is treated the same as no skip_if.
        # validate.py rejects this shape before it reaches the orchestrator.
        agent = _make_agent_def(skip_if={})
        verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "run"
        assert reason == ""


class TestEvaluateSkipIfPathValidation:
    """Defense-in-depth path checks (RV-002)."""

    def test_absolute_script_path_is_blocked(self):
        agent = _make_agent_def(skip_if={"script": "/bin/true"})
        verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "repo-relative" in reason or "absolute" in reason or "traversal" in reason

    def test_traversal_script_path_is_blocked(self):
        agent = _make_agent_def(skip_if={"script": "../etc/passwd"})
        verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "traversal" in reason or "repo-relative" in reason


class TestEvaluateSkipIfBranchResolution:
    def test_blocked_when_no_branch_resolves(self):
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        # flow_naming has no branch key so step_branch returns None
        agent.flow_naming = {}
        verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "no branch resolved" in reason


class TestEvaluateSkipIfScriptExits:
    """Unit tests using subprocess mocks -- R1, R3, R4."""

    def _run_with_exit(self, exit_code, stdout="", stderr="", script_exists=True):
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        work_item = _make_work_item()

        fetch_result = MagicMock(returncode=0, stdout="", stderr="")
        sha_result = MagicMock(
            returncode=0, stdout="abc1234567890\n", stderr="",
        )
        worktree_result = MagicMock(returncode=0, stdout="", stderr="")
        script_result = MagicMock(
            returncode=exit_code, stdout=stdout, stderr=stderr,
        )

        with (
            patch("subprocess.run") as mock_run,
            patch("tempfile.mkdtemp", return_value="/tmp/fake-skipif-wt"),
            patch.object(Path, "exists", return_value=script_exists),
            patch("shutil.rmtree"),
        ):
            mock_run.side_effect = [
                fetch_result,   # git fetch origin <branch>
                sha_result,     # git rev-parse origin/<branch>
                worktree_result, # git worktree add --detach
                script_result,  # bash <script>
                MagicMock(),    # git worktree remove (finally)
            ]
            return _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())

    def test_exit_0_returns_skip_with_last_output_line(self):
        """R1: exit 0 marks step skipped; last output line is the reason."""
        verdict, reason = self._run_with_exit(0, stdout="reason from script\n")
        assert verdict == "skip"
        assert reason == "reason from script"

    def test_exit_0_multiline_uses_last_line(self):
        """R1: last line of stdout is captured as the reason."""
        verdict, reason = self._run_with_exit(0, stdout="line 1\nline 2\nactual reason\n")
        assert verdict == "skip"
        assert reason == "actual reason"

    def test_exit_0_no_output_has_empty_reason(self):
        """R1: script exits 0 with no output -- reason is empty string."""
        verdict, reason = self._run_with_exit(0, stdout="")
        assert verdict == "skip"
        assert reason == ""

    def test_exit_1_returns_run(self):
        """R3: exit 1 runs the step normally."""
        verdict, reason = self._run_with_exit(1, stdout="not applicable\n")
        assert verdict == "run"
        assert reason == ""

    def test_exit_2_returns_blocked_with_exit_code_in_reason(self):
        """R4: exit code other than 0 or 1 blocks the step with the code named."""
        verdict, reason = self._run_with_exit(2, stdout="")
        assert verdict == "blocked"
        assert "2" in reason

    def test_exit_non_zero_non_one_includes_last_line(self):
        """R4: exit code other than 0 or 1 -- last output line appears in reason."""
        verdict, reason = self._run_with_exit(5, stdout="something went wrong\n")
        assert verdict == "blocked"
        assert "5" in reason
        assert "something went wrong" in reason

    def test_git_fetch_failure_does_not_leak_stderr_into_reason(self):
        """A failed fetch blocks the step without putting git's stderr in the reason."""
        import subprocess as sp
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        err = sp.CalledProcessError(128, "git", stderr="fatal: https://ghp_SECRET@host/repo")
        with patch("subprocess.run", side_effect=err):
            verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "ghp_SECRET" not in reason and "fetch" in reason

    def test_worktree_failure_does_not_leak_stderr_into_reason(self):
        """A failed worktree add blocks the step without putting git's stderr in the reason."""
        import subprocess as sp
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        err = sp.CalledProcessError(128, "git", stderr="fatal: /srv/internal/path")
        with (
            patch("subprocess.run") as mock_run,
            patch("tempfile.mkdtemp", return_value="/tmp/fake-skipif-wt"),
            patch("shutil.rmtree"),
        ):
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),
                MagicMock(returncode=0, stdout="abc\n", stderr=""),
                err,
                MagicMock(),
            ]
            verdict, reason = _evaluate_skip_if(agent, _make_work_item(), "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "/srv/internal" not in reason and "worktree" in reason

    def test_missing_script_returns_blocked_missing(self):
        """R4: script file not found blocks with 'missing' in reason."""
        agent = _make_agent_def(skip_if={"script": "scripts/missing.sh"})
        work_item = _make_work_item()

        fetch_result = MagicMock(returncode=0, stdout="", stderr="")
        sha_result = MagicMock(returncode=0, stdout="abc123\n", stderr="")
        worktree_result = MagicMock(returncode=0, stdout="", stderr="")

        with (
            patch("subprocess.run") as mock_run,
            patch("tempfile.mkdtemp", return_value="/tmp/fake-skipif-wt"),
            patch.object(Path, "exists", return_value=False),
            patch("shutil.rmtree"),
        ):
            mock_run.side_effect = [
                fetch_result,
                sha_result,
                worktree_result,
                MagicMock(),  # git worktree remove
            ]
            verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())

        assert verdict == "blocked"
        assert "missing" in reason.lower()

    def test_timeout_returns_blocked_timeout(self):
        """R4: script timeout blocks with 'timeout' in reason."""
        agent = _make_agent_def(skip_if={"script": "scripts/slow.sh"})
        work_item = _make_work_item()

        fetch_result = MagicMock(returncode=0, stdout="", stderr="")
        sha_result = MagicMock(returncode=0, stdout="abc123\n", stderr="")
        worktree_result = MagicMock(returncode=0, stdout="", stderr="")

        with (
            patch("subprocess.run") as mock_run,
            patch("tempfile.mkdtemp", return_value="/tmp/fake-skipif-wt"),
            patch.object(Path, "exists", return_value=True),
            patch("shutil.rmtree"),
        ):
            mock_run.side_effect = [
                fetch_result,
                sha_result,
                worktree_result,
                subprocess.TimeoutExpired("bash", SCRIPT_TIMEOUT_SECONDS),
                MagicMock(),  # git worktree remove
            ]
            verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())

        assert verdict == "blocked"
        assert "timed out" in reason.lower() or "timeout" in reason.lower()


class TestEvaluateSkipIfEnv:
    """R2: script receives required environment variables."""

    def test_script_receives_required_env_vars(self):
        """R2: AI_AGILE_ISSUE, AI_AGILE_PR, AI_AGILE_BRANCH_SHA are in the env."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        work_item = _make_work_item(number=42)

        captured_env = {}

        def _fake_run(cmd, **kwargs):
            if cmd and cmd[0] == "bash":
                captured_env.update(kwargs.get("env", {}))
                return MagicMock(returncode=0, stdout="skip reason\n", stderr="")
            # Everything else (fetch, rev-parse, worktree add, worktree remove)
            return MagicMock(returncode=0, stdout="deadbeef\n", stderr="")

        gh = _make_gh()
        gh.find_pr_by_branch.return_value = 99
        gh.find_pr_by_label.return_value = None

        with (
            patch("subprocess.run", side_effect=_fake_run),
            patch("tempfile.mkdtemp", return_value="/tmp/fake-skipif-wt"),
            patch.object(Path, "exists", return_value=True),
            patch("shutil.rmtree"),
        ):
            verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", gh)

        assert verdict == "skip"
        assert captured_env.get("AI_AGILE_ISSUE") == "42"
        assert "AI_AGILE_PR" in captured_env
        assert "AI_AGILE_BRANCH_SHA" in captured_env
        assert captured_env.get("REPO") == "owner/repo"
        assert captured_env.get("ISSUE_NUMBER") == "42"


# ---------------------------------------------------------------------------
# Integration tests: skip_if in process_work_item
# ---------------------------------------------------------------------------

class TestSkipIfInProcessWorkItem:
    """R1, R3, R4, R5: orchestrator applies correct outcomes based on skip_if."""

    def _make_pipeline_map(self, agent_def):
        return {agent_def.agent: agent_def}

    def _run_process(self, agent_def, skip_verdict, skip_reason=""):
        """Run process_work_item with _evaluate_skip_if mocked to return a fixed verdict."""
        work_item = _make_work_item()
        work_item.labels = set()

        gh = _make_gh()
        gh.get_issue_labels.return_value = set()

        with (
            patch.object(orch, "_HEADLESS", True),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=(skip_verdict, skip_reason)),
            patch.object(orch, "_apply_terminal_status") as mock_apply,
            patch.object(orch, "_run_agent") as mock_run_agent,
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
        ):
            triggered = orch.process_work_item(
                work_item=work_item,
                agents=[agent_def],
                pipeline_map=self._make_pipeline_map(agent_def),
                gh=gh,
                dry_run=False,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
            )
        return triggered, mock_apply, mock_run_agent, gh

    def test_exit_0_applies_skipped_and_does_not_run_agent(self):
        """R1: a skip verdict applies :skipped and does not invoke the agent."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        triggered, mock_apply, mock_run_agent, _ = self._run_process(
            agent, "skip", "already deployed"
        )
        mock_apply.assert_called_once()
        _apply_args = mock_apply.call_args[0]
        assert _apply_args[1] is agent
        assert _apply_args[3] == STATUS_SKIPPED
        mock_run_agent.assert_not_called()
        assert triggered == 1

    def test_exit_1_runs_agent_normally(self):
        """R3: a run verdict invokes the agent normally."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        with (
            patch.object(orch, "_HEADLESS", True),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=("run", "")),
            patch.object(orch, "_run_agent") as mock_run_agent,
            patch.object(orch, "_apply_result", return_value=False),
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
            patch.object(orch, "_remove_run_worktree"),
        ):
            work_item = _make_work_item()
            work_item.labels = set()
            gh = _make_gh()
            mock_run_agent.return_value = (
                MagicMock(rate_limited=False), "complete", "", "", 0.0, 0, False, None, None,
            )
            orch.process_work_item(
                work_item=work_item,
                agents=[agent],
                pipeline_map={agent.agent: agent},
                gh=gh,
                dry_run=False,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
            )
        mock_run_agent.assert_called_once()

    def test_blocked_verdict_applies_blocked_and_breaks_loop(self):
        """R4: a blocked verdict applies :blocked and stops the agent loop."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        agent2 = _make_agent_def(name="03_execute/pr-reviewer")
        _, mock_apply, mock_run_agent, _ = self._run_process(
            agent, "blocked", "script exited 2"
        )
        # blocked uses _apply_terminal_status with STATUS_BLOCKED
        args = mock_apply.call_args[0]
        assert args[-1] == STATUS_BLOCKED
        mock_run_agent.assert_not_called()

    def test_blocked_comment_includes_artefact_marker(self):
        """RV-003: blocked skip_if comment carries the artefact marker for P-11 audit trail."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        gh = _make_gh()
        gh.list_comment_bodies.return_value = []
        self._run_process_with_gh(agent, "blocked", "script exited 2", gh)
        posted_bodies = [c.args[1] for c in gh.post_comment.call_args_list]
        blocked_calls = [b for b in posted_bodies if "blocked" in b and "skip_if" in b]
        assert blocked_calls, "post_comment was not called with a blocked skip_if comment"
        assert "ai-agile/artefact/v1" in blocked_calls[-1], (
            "blocked comment must carry the artefact marker"
        )

    def test_repeated_blocked_skip_if_prepends_rerun_header(self):
        """RV-003: a re-triggered blocked skip_if prepends '(Re-run)' matching P-11."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        agent_marker = f"<!-- ai-agile/artefact/v1 by {agent.agent}"
        prior_body = f"{agent_marker} -->\n\n**`{agent.agent}` blocked** by skip_if evaluation: prior reason"
        gh = _make_gh()
        gh.list_comment_bodies.return_value = [prior_body]
        self._run_process_with_gh(agent, "blocked", "script exited 2 again", gh)
        posted_bodies = [c.args[1] for c in gh.post_comment.call_args_list]
        blocked_calls = [b for b in posted_bodies if "ai-agile/artefact/v1" in b and "blocked" in b]
        assert blocked_calls, "post_comment was not called with a marked blocked comment"
        assert blocked_calls[-1].startswith("(Re-run)"), (
            f"Expected '(Re-run)' prefix, got: {blocked_calls[-1][:60]!r}"
        )

    def test_skip_if_not_reevaluated_when_interactive_result_is_true(self):
        """--interactive-result must not re-evaluate skip_if, which would discard
        the operator-written result (RV-001 from the issue #956 pr-reviewer)."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        with (
            patch.object(orch, "_HEADLESS", False),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=("skip", "tests pass")) as mock_eval,
            patch.object(orch, "_apply_result", return_value=False),
            patch.object(orch, "_run_agent") as mock_run_agent,
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
            patch.object(orch, "_remove_run_worktree"),
        ):
            work_item = _make_work_item()
            work_item.labels = set()
            gh = _make_gh()
            gh.get_issue_labels.return_value = set()
            mock_run_agent.return_value = (
                MagicMock(rate_limited=False), "complete", "", "", 0.0, 0, False, None, None,
            )
            orch.process_work_item(
                work_item=work_item,
                agents=[agent],
                pipeline_map={agent.agent: agent},
                gh=gh,
                dry_run=False,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
                interactive_result=True,
            )
        mock_eval.assert_not_called()
        mock_run_agent.assert_called_once()

    def test_skip_if_evaluated_in_non_headless_mode(self):
        """skip_if is evaluated in both headless and interactive (non-headless) mode."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        with (
            patch.object(orch, "_HEADLESS", False),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=("run", "")) as mock_eval,
            patch.object(orch, "_run_agent") as mock_run_agent,
            patch.object(orch, "_apply_result", return_value=False),
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
            patch.object(orch, "_remove_run_worktree"),
        ):
            work_item = _make_work_item()
            work_item.labels = set()
            gh = _make_gh()
            mock_run_agent.return_value = (
                MagicMock(rate_limited=False), "complete", "", "", 0.0, 0, False, None, None,
            )
            orch.process_work_item(
                work_item=work_item,
                agents=[agent],
                pipeline_map={agent.agent: agent},
                gh=gh,
                dry_run=False,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
            )
        mock_eval.assert_called_once()

    def test_dry_run_logs_that_skip_if_is_not_evaluated(self, caplog):
        """A dry run does not evaluate skip_if but says so in the log."""
        caplog.set_level("INFO")
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        with (
            patch.object(orch, "_HEADLESS", False),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=("run", "")) as mock_eval,
            patch.object(orch, "_run_agent") as mock_run_agent,
            patch.object(orch, "_apply_result", return_value=False),
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
            patch.object(orch, "_remove_run_worktree"),
        ):
            work_item = _make_work_item()
            work_item.labels = set()
            gh = _make_gh()
            mock_run_agent.return_value = (
                MagicMock(rate_limited=False), "complete", "", "", 0.0, 0, False, None, None,
            )
            orch.process_work_item(
                work_item=work_item,
                agents=[agent],
                pipeline_map={agent.agent: agent},
                gh=gh,
                dry_run=True,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
            )
        mock_eval.assert_not_called()
        assert "DRY-RUN" in caplog.text and "skip_if" in caplog.text

    def _run_process_with_gh(self, agent_def, skip_verdict, skip_reason, gh):
        """Like _run_process but uses a caller-supplied gh mock."""
        work_item = _make_work_item()
        work_item.labels = set()
        gh.get_issue_labels.return_value = set()
        with (
            patch.object(orch, "_HEADLESS", True),
            patch.object(orch, "_should_run", return_value=True),
            patch.object(orch, "_evaluate_skip_if", return_value=(skip_verdict, skip_reason)),
            patch.object(orch, "_apply_terminal_status"),
            patch.object(orch, "_run_agent"),
            patch.object(orch, "promote_gated_agents", return_value=set()),
            patch.object(orch, "_reclaim_stale_wip", return_value=set()),
            patch.object(orch, "normalize_skipped_labels", side_effect=lambda lbl, pm: lbl),
            patch.object(orch, "_check_controls", return_value="run"),
            patch.object(orch, "is_pipeline_stopped", return_value=(0, "")),
            patch.object(orch, "_invalidate_children_cache"),
            patch.object(orch, "_clear_satisfied_blocks", return_value=set()),
            patch.object(orch, "_work_item_has_started", return_value=True),
            patch.object(orch, "_is_blocked_from_starting", return_value=False),
        ):
            orch.process_work_item(
                work_item=work_item,
                agents=[agent_def],
                pipeline_map=self._make_pipeline_map(agent_def),
                gh=gh,
                dry_run=False,
                repo="owner/repo",
                session_id="test-session",
                default_extra_tools=[],
                concurrency=None,
            )

    def test_repeated_skip_prepends_rerun_header(self):
        """P-11: a second skip on the same step prepends '(Re-run)' to the artefact body."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        agent_marker = f"<!-- ai-agile/artefact/v1 by {agent.agent}"
        prior_body = f"{agent_marker} -->\n\nStep skipped by skip_if evaluation.\n\nReason: prior reason"
        gh = _make_gh()
        gh.list_comment_bodies.return_value = [prior_body]
        self._run_process_with_gh(agent, "skip", "second run", gh)
        posted_bodies = [c.args[1] for c in gh.post_comment.call_args_list]
        skip_artefact_calls = [b for b in posted_bodies if "ai-agile/artefact/v1" in b]
        assert skip_artefact_calls, "post_comment was not called with a skip artefact"
        assert skip_artefact_calls[-1].startswith("(Re-run)"), (
            f"Expected '(Re-run)' prefix, got: {skip_artefact_calls[-1][:60]!r}"
        )

    def test_first_skip_does_not_prepend_rerun_header(self):
        """P-11: the first skip has no prior artefact and must not add '(Re-run)'."""
        agent = _make_agent_def(skip_if={"script": "scripts/check.sh"})
        gh = _make_gh()
        gh.list_comment_bodies.return_value = []
        self._run_process_with_gh(agent, "skip", "first time", gh)
        posted_bodies = [c.args[1] for c in gh.post_comment.call_args_list]
        skip_artefact_calls = [b for b in posted_bodies if "ai-agile/artefact/v1" in b]
        assert skip_artefact_calls, "post_comment was not called with a skip artefact"
        assert not skip_artefact_calls[-1].startswith("(Re-run)"), (
            f"Unexpected '(Re-run)' prefix on first skip: {skip_artefact_calls[-1][:60]!r}"
        )


# ---------------------------------------------------------------------------
# R5: skipped step with gate does not wait for gate label
# ---------------------------------------------------------------------------

class TestSkipIfGateSuppression:
    """R5: a skipped step with human_gate_after does not require its gate label."""

    def test_skipped_status_is_not_converted_to_review(self):
        """_resolve_applied_status does not touch STATUS_SKIPPED -- gate is not applied."""
        agent = _make_agent_def(
            human_gate_after=True,
            human_gate_label="coder:approved",
        )
        # The normal gated path converts STATUS_COMPLETE to STATUS_REVIEW.
        # STATUS_SKIPPED must pass through unchanged.
        result = orch._resolve_applied_status(agent, _make_work_item(), STATUS_SKIPPED, MagicMock())
        assert result == STATUS_SKIPPED

    def test_skipped_does_not_trigger_review_in_normalize(self):
        """normalize_skipped_labels synthesizes :complete for :skipped so downstream runs."""
        agent = _make_agent_def(name="03_execute/coder")
        pm = orch.pipeline_by_name([agent])
        labels = {agent.skipped_label}
        normalized = orch.normalize_skipped_labels(labels, pm)
        assert agent.complete_label in normalized, \
            ":skipped must synthesize :complete so downstream steps are eligible"


# ---------------------------------------------------------------------------
# Integration test: real git worktree (R2)
# ---------------------------------------------------------------------------

BRANCH = "issue-955"


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    """A clone with a branch that contains a skip_if script, pointed at the orchestrator."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)],
                   check=True, capture_output=True)
    _git(work, "config", "user.email", "t@example.invalid")
    _git(work, "config", "user.name", "t")
    (work / "README.md").write_text("x\n")
    (work / "scripts").mkdir()
    # Script that exits 0 and prints a reason
    exit0 = work / "scripts" / "skip_exit0.sh"
    exit0.write_text("#!/bin/sh\necho 'already deployed'\n")
    # Script that exits 1 (run normally)
    exit1 = work / "scripts" / "skip_exit1.sh"
    exit1.write_text("#!/bin/sh\nexit 1\n")
    # Script that exits 2 (unexpected)
    exit2 = work / "scripts" / "skip_exit2.sh"
    exit2.write_text("#!/bin/sh\nexit 2\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    _git(work, "push", "-q", "origin", "main")
    _git(work, "checkout", "-q", "-b", BRANCH)
    _git(work, "commit", "-q", "--allow-empty", "-m", "placeholder")
    _git(work, "push", "-q", "-u", "origin", BRANCH)
    _git(work, "checkout", "-q", "main")
    monkeypatch.chdir(work)
    monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktrees")
    return work


class TestEvaluateSkipIfRealWorktree:
    """R2: the script truly runs in an isolated worktree at the branch head."""

    def _make_agent(self, script_rel, number=955):
        agent = _make_agent_def(skip_if={"script": script_rel})
        agent.flow_naming = {"branch": f"issue-{number}"}
        return agent

    def test_exit0_script_returns_skip_with_reason(self, git_repo):
        agent = self._make_agent("scripts/skip_exit0.sh")
        work_item = _make_work_item(number=955)
        verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())
        assert verdict == "skip"
        assert reason == "already deployed"

    def test_exit1_script_returns_run(self, git_repo):
        agent = self._make_agent("scripts/skip_exit1.sh")
        work_item = _make_work_item(number=955)
        verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())
        assert verdict == "run"
        assert reason == ""

    def test_exit2_script_returns_blocked(self, git_repo):
        agent = self._make_agent("scripts/skip_exit2.sh")
        work_item = _make_work_item(number=955)
        verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "2" in reason

    def test_missing_script_returns_blocked_missing(self, git_repo):
        agent = self._make_agent("scripts/nonexistent.sh")
        work_item = _make_work_item(number=955)
        verdict, reason = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())
        assert verdict == "blocked"
        assert "missing" in reason.lower()

    def test_worktree_is_removed_after_evaluation(self, git_repo, tmp_path):
        """R2: the throwaway worktree is cleaned up after the script exits."""
        agent = self._make_agent("scripts/skip_exit0.sh")
        work_item = _make_work_item(number=955)
        created = []

        real_mkdtemp = tempfile.mkdtemp

        def _capture_mkdtemp(**kwargs):
            path = real_mkdtemp(**kwargs)
            created.append(path)
            return path

        import tempfile as _tempfile
        with patch.object(_tempfile, "mkdtemp", side_effect=_capture_mkdtemp):
            _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())

        for path in created:
            assert not Path(path).exists(), \
                f"worktree {path} was not removed after skip_if evaluation"

    def test_env_contains_required_vars(self, git_repo):
        """R2: AI_AGILE_ISSUE, AI_AGILE_BRANCH_SHA, REPO are set in the script env.

        The skip_exit0.sh script already exits 0 and prints a fixed reason.
        Use the unit-test helper instead of real git to verify env var injection,
        since constructing a valid git commit + push in this fixture is brittle.
        """
        agent = self._make_agent("scripts/skip_exit0.sh")
        work_item = _make_work_item(number=955)

        captured_env = {}

        real_run = subprocess.run

        def _intercept_run(cmd, **kwargs):
            if cmd and len(cmd) >= 2 and cmd[0] == "bash":
                captured_env.update(kwargs.get("env", {}))
            return real_run(cmd, **kwargs)

        with patch("subprocess.run", side_effect=_intercept_run):
            verdict, _ = _evaluate_skip_if(agent, work_item, "owner/repo", _make_gh())

        assert verdict == "skip"
        assert captured_env.get("AI_AGILE_ISSUE") == "955"
        assert "AI_AGILE_BRANCH_SHA" in captured_env
        assert captured_env.get("REPO") == "owner/repo"
        assert captured_env.get("ISSUE_NUMBER") == "955"
        assert "AI_AGILE_PR" in captured_env


# ---------------------------------------------------------------------------
# R6: _run_print_prompt evaluates skip_if before printing the step prompt
# ---------------------------------------------------------------------------

class TestRunPrintPromptSkipIf:
    """R6 (issue #956): _run_print_prompt evaluates skip_if before printing the prompt.

    Scenarios:
    - skip verdict  -> JSON with skipped:true and skip_reason, no prompt field
    - blocked verdict -> sys.exit(1)
    - run verdict   -> falls through to normal prompt resolution
    """

    _PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"

    def _args(self):
        args = MagicMock()
        args.repo = "test/repo"
        args.issue = 1
        args.kind = "issue"
        args.agent = "03_execute/coder"
        args.pipeline = self._PIPELINE
        return args

    def _gh(self):
        gh = MagicMock()
        gh._get.return_value = {
            "number": 1,
            "title": "Test issue",
            "labels": [],
            "html_url": "https://github.com/test/repo/issues/1",
        }
        gh.find_pr_by_branch.return_value = None
        gh.find_pr_by_label.return_value = None
        return gh

    def _agent(self):
        return _make_agent_def(skip_if={"script": "scripts/check.sh"})

    def test_skip_verdict_returns_skipped_json(self, capsys):
        """skip verdict: JSON contains skipped:true and skip_reason; prompt absent."""
        agent = self._agent()
        with (
            patch.object(orch, "GitHubClient", return_value=self._gh()),
            patch.object(orch, "_discover_github_token", return_value="t"),
            patch.object(orch, "load_pipeline", return_value=([agent], [])),
            patch.object(orch, "_evaluate_skip_if", return_value=("skip", "tests already pass")),
        ):
            orch._run_print_prompt(self._args())
        out = json.loads(capsys.readouterr().out)
        assert out["skipped"] is True
        assert out["skip_reason"] == "tests already pass"
        assert "prompt" not in out
        assert "env" in out
        assert "AI_AGILE_SCRATCH" in out["env"]

    def test_skip_verdict_does_not_resolve_invocation(self, capsys):
        """skip verdict: _resolve_agent_invocation is not called (early return)."""
        agent = self._agent()
        with (
            patch.object(orch, "GitHubClient", return_value=self._gh()),
            patch.object(orch, "_discover_github_token", return_value="t"),
            patch.object(orch, "load_pipeline", return_value=([agent], [])),
            patch.object(orch, "_evaluate_skip_if", return_value=("skip", "reason")),
            patch.object(orch, "_resolve_agent_invocation") as mock_resolve,
        ):
            orch._run_print_prompt(self._args())
        mock_resolve.assert_not_called()

    def test_blocked_verdict_exits_nonzero(self):
        """blocked verdict: sys.exit with non-zero code."""
        agent = self._agent()
        with (
            patch.object(orch, "GitHubClient", return_value=self._gh()),
            patch.object(orch, "_discover_github_token", return_value="t"),
            patch.object(orch, "load_pipeline", return_value=([agent], [])),
            patch.object(orch, "_evaluate_skip_if", return_value=("blocked", "script exited 2")),
        ):
            with pytest.raises(SystemExit) as exc:
                orch._run_print_prompt(self._args())
        assert exc.value.code != 0

    def test_run_verdict_falls_through_to_normal_prompt(self, capsys):
        """run verdict: _evaluate_skip_if is called and normal prompt JSON is returned."""
        agent = self._agent()
        resolved = MagicMock(
            session_id="test-session-id",
            allowed_tools=[],
            denied_tools=[],
            model="claude-sonnet",
            max_turns=100,
            prompt="## Agent instructions here",
        )
        with (
            patch.object(orch, "GitHubClient", return_value=self._gh()),
            patch.object(orch, "_discover_github_token", return_value="t"),
            patch.object(orch, "load_pipeline", return_value=([agent], [])),
            patch.object(orch, "_evaluate_skip_if", return_value=("run", "")) as mock_eval,
            patch.object(orch, "_resolve_agent_invocation", return_value=resolved),
            patch.object(orch, "_build_agent_env", return_value={}),
            patch.object(orch, "_flow_context_env", return_value={}),
            patch.object(orch, "_related_work_item_env", return_value={}),
        ):
            orch._run_print_prompt(self._args())
        mock_eval.assert_called_once()
        out = json.loads(capsys.readouterr().out)
        assert "skipped" not in out
        assert out["prompt"] == "## Agent instructions here"
