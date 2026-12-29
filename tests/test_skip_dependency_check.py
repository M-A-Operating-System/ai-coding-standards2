"""--skip-dependency-check: run one step on one issue even if its dependencies are unmet.

Issue #708. The manual commands (`/maos-{agent}`, `/maos-{agent}-i`) make a step
eligible with a `{step}:requested` label, but that bypasses only the
trigger-label check; `dependencies_complete()` still blocks the step and the tick
silently runs some other step instead. A hotfix on a fresh branch, or local
debugging, needs a way to say "I judged the prerequisites unnecessary, run it".

The flag bypasses the dependency check and nothing else, only for the single
`--agent` on the single `--issue`, and logs that it did.
"""
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as orch

PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
BYPASS_WARNING = "BYPASSED by --skip-dependency-check"


@pytest.fixture(scope="module")
def pipeline():
    agents, _ = orch.load_pipeline(PIPELINE)
    return orch.pipeline_by_name(agents)


def _issue(number=9):
    return orch.WorkItem(number=number, kind="issue", title="t", labels=set(), url="u")


def _run(pipeline, agent, labels, **kwargs):
    return orch._should_run(
        pipeline[agent], _issue(), set(labels), pipeline, None, gh=None, repo="", **kwargs
    )


# --------------------------------------------------------------------------
# _should_run
# --------------------------------------------------------------------------

def test_without_the_flag_unmet_dependencies_still_skip_a_requested_step(pipeline, caplog):
    """Today's behaviour is unchanged: :requested bypasses only the trigger check."""
    with caplog.at_level(logging.DEBUG):
        result = _run(pipeline, "03_execute/coder", {"coder:requested"})
    assert result is False
    assert BYPASS_WARNING not in caplog.text


def test_with_the_flag_the_step_runs_and_the_bypass_is_logged(pipeline, caplog):
    with caplog.at_level(logging.WARNING):
        result = _run(pipeline, "03_execute/coder", {"coder:requested"},
                      skip_dependency_check=True)
    assert result is True
    assert BYPASS_WARNING in caplog.text
    assert "03_execute/coder" in caplog.text
    assert "normal gated sequence" in caplog.text


def test_the_flag_logs_nothing_when_the_dependencies_were_met_anyway(pipeline, caplog):
    """It is a run-anyway escape hatch, not a marker on every run that has it."""
    with caplog.at_level(logging.WARNING):
        result = _run(pipeline, "03_execute/coder",
                      {"coder:requested", "validate-test-design:complete"},
                      skip_dependency_check=True)
    assert result is True
    assert BYPASS_WARNING not in caplog.text


def test_the_flag_bypasses_the_dependency_check_and_nothing_else(pipeline):
    """An exclusion label still keeps the step out: only dependencies are skipped."""
    reviewer = pipeline["03_execute/pr-reviewer"]
    assert "epic" in reviewer.exclude_labels
    result = _run(pipeline, "03_execute/pr-reviewer",
                  {"pr-reviewer:requested", "epic"}, skip_dependency_check=True)
    assert result is False


def test_the_flag_does_not_start_a_step_that_is_already_running(pipeline):
    result = _run(pipeline, "03_execute/coder", {"coder:wip", "coder:requested"},
                  skip_dependency_check=True)
    assert result is False


# --------------------------------------------------------------------------
# the CLI: one step, one issue
# --------------------------------------------------------------------------

def test_the_flag_defaults_to_off_and_parses(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["orchestrator", "--repo", "o/r"])
    assert orch.parse_args().skip_dependency_check is False
    monkeypatch.setattr(sys, "argv", [
        "orchestrator", "--repo", "o/r", "--agent", "03_execute/coder",
        "--issue", "9", "--skip-dependency-check",
    ])
    assert orch.parse_args().skip_dependency_check is True


def _wake_args(**overrides):
    args = MagicMock()
    args.clear_pause = False
    args.clear_stop = False
    args.repo = "test/repo"
    args.verbose = False
    args.dry_run = False
    args.issue = None
    args.kind = None
    args.pipeline = PIPELINE
    args.headless = False
    args.print_prompt = False
    args.agent = None
    args.phases = None
    args.interactive_result = False
    args.confirm_gate = False
    args.manual_override = False
    args.skip_dependency_check = True
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


@pytest.fixture
def quiet_wake(monkeypatch):
    monkeypatch.setattr(orch, "_ensure_gh_cli", lambda: None)
    monkeypatch.setattr(orch, "_discover_github_token", lambda: "t")
    monkeypatch.setattr(orch, "is_pipeline_paused", lambda: (False, None, None))
    monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, None))
    gh = MagicMock()
    gh.list_open_issues.side_effect = AssertionError(
        "must not scan every open issue under --skip-dependency-check"
    )
    gh.get_issue_labels.return_value = set()
    monkeypatch.setattr(orch, "GitHubClient", lambda **k: gh)


@pytest.mark.parametrize("overrides", [
    {},                                          # neither --agent nor --issue
    {"agent": "03_execute/coder"},               # no --issue
    {"issue": 9},                                # no --agent
])
def test_the_flag_without_agent_and_issue_is_refused(quiet_wake, overrides, caplog):
    """Without both, it could bypass dependencies for more than one step."""
    with pytest.raises(SystemExit) as exit_info:
        orch._wake(_wake_args(**overrides))
    assert exit_info.value.code == 1
    assert "--skip-dependency-check requires --agent and --issue" in caplog.text


def test_the_flag_with_agent_and_issue_reaches_the_run_context(quiet_wake):
    ctx = orch._wake(_wake_args(issue=9, kind="issue", agent="03_execute/coder"))
    assert ctx.skip_dependency_check is True
    assert [a.agent for a in ctx.agents] == ["03_execute/coder"]


def test_the_flag_also_works_when_applying_an_interactive_result(quiet_wake):
    """Phase 2 of /maos-{agent}-i applies the result through the same tick."""
    ctx = orch._wake(_wake_args(
        issue=9, kind="issue", agent="03_execute/coder", interactive_result=True))
    assert ctx.skip_dependency_check is True
    assert [a.agent for a in ctx.agents] == ["03_execute/coder"]


# --------------------------------------------------------------------------
# the generated command docs mention the escape hatch
# --------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["maos-coder.md", "maos-coder-i.md", "maos-pr-reviewer.md",
                                     "maos-pr-reviewer-i.md"])
def test_the_generated_commands_document_the_flag(command):
    """The command names its own step in the escape hatch (not a hardcoded one)."""
    import re

    text = (REPO_ROOT / ".claude" / "commands" / command).read_text()
    assert "--skip-dependency-check" in text
    step = re.search(r"pipeline (?:agent|step)", text) and re.search(r"`(\d\d_\w+/[\w-]+)`", text).group(1)
    assert f"--agent {step} --issue $ARGUMENTS" in text
    assert "--skip-dependency-check" in text.split("--agent " + step, 1)[1]
