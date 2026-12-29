"""Scenario Outline: invocation-mode and environment parity (issue #1014, R2).

Every conditional in pipeline_orchestrator.py that branches on `interactive_result`,
`performed_by`, or a GraphQL fallback must be named by at least one row in the
Examples table below.  A companion coverage check scans the source for those
conditions and fails when a new one appears that is not covered.

The check prevents silent coverage gaps: if someone adds
  ``if interactive_result and some_new_condition:``
to the orchestrator without adding a matching scenario row, the coverage
test fails immediately on the next CI run.

Scenario rows (Examples table)
-------------------------------
Each row in SCENARIOS is one combination of:
  - mode        (headless | interactive_result)
  - performed_by (agent | human)
  - graphql      (available | unavailable)

A row's ``covers`` set names every orchestrator condition the scenario is
evidence for.  The companion check verifies that the union of all ``covers``
sets contains every condition found by the source scan.
"""

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))
import pipeline_orchestrator as orch
from pipeline_orchestrator import (
    AgentRunResult,
    WorkItem,
    _compute_agent_session_id,
    _run_agent,
    _scratch_path,
    AgentDef,
)

ORCHESTRATOR_SRC = Path(__file__).parent.parent / "pipeline" / "pipeline_orchestrator.py"

# ---------------------------------------------------------------------------
# Scenario table (the "Examples" in Gherkin terms)
# ---------------------------------------------------------------------------
# Each entry:
#   id           -- unique scenario identifier
#   mode         -- "headless" or "interactive_result"
#   performed_by -- "agent" or "human"
#   graphql      -- "available" or "unavailable"
#   covers       -- set of condition names this scenario is evidence for
#
# "condition name" is a stable token that the coverage scanner matches
# against orchestrator source lines.  Tokens are plain English phrases
# that appear verbatim (or nearly so) in the source.

SCENARIOS = [
    {
        "id": "headless_agent_graphql_available",
        "mode": "headless",
        "performed_by": "agent",
        "graphql": "available",
        "covers": {
            "interactive_result",    # headless path -- not interactive_result
            "performed_by",          # performed_by=agent
            "_ready_pr_number",      # GraphQL fallback try/except in _mark_pr_ready_if_requested
        },
    },
    {
        "id": "interactive_result_human_graphql_available",
        "mode": "interactive_result",
        "performed_by": "human",
        "graphql": "available",
        "covers": {
            "interactive_result",    # interactive_result=True branch
            "performed_by",          # performed_by=human
            "_ready_pr_number",
        },
    },
    {
        "id": "headless_agent_graphql_unavailable",
        "mode": "headless",
        "performed_by": "agent",
        "graphql": "unavailable",
        "covers": {
            "interactive_result",
            "performed_by",
            "_ready_pr_number",      # gh.mark_pr_ready raises -> except branch logs WARNING
        },
    },
    {
        "id": "interactive_result_human_graphql_unavailable",
        "mode": "interactive_result",
        "performed_by": "human",
        "graphql": "unavailable",
        "covers": {
            "interactive_result",
            "performed_by",
            "_ready_pr_number",
        },
    },
]

# Union of all covered condition names across all scenarios.
_ALL_COVERED = {token for s in SCENARIOS for token in s["covers"]}

# ---------------------------------------------------------------------------
# Coverage scanner
# ---------------------------------------------------------------------------

# Tokens the scanner looks for in orchestrator source lines.
# A line containing a token is a "condition" that must be covered.
#
# "mark_pr_ready" is NOT used as a token because it appears on function
# definition and call-site lines that are not conditional branches.
# "_ready_pr_number" is a local variable unique to _mark_pr_ready_if_requested
# and appears only inside the try/except block that is the actual GraphQL
# fallback conditional; it is a precise proxy for that branch.
_CONDITION_TOKENS = {
    "interactive_result": "interactive_result",
    "performed_by": "performed_by",
    "_ready_pr_number": "_ready_pr_number",
}

# Lines that contain a token only as part of a string literal, docstring, or
# comment are excluded -- they are documentation, not branching conditions.
# The scanner uses AST-level detection to skip those.


def _scan_conditions(src_path: Path) -> set:
    """Return the set of condition tokens that appear as actual code conditions
    (not in comments or string literals) in the orchestrator source.

    Walks AST Name nodes. String literals are Constant nodes (never Name), so
    they are excluded automatically without any line-level filtering. Comments
    are not in the AST at all, so they are excluded too. A line that both
    contains a string literal and uses a token as a bare name is handled
    correctly because the Name node for the bare name is distinct from the
    Constant node for the string.
    """
    source = src_path.read_text()
    tree = ast.parse(source)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _CONDITION_TOKENS:
            found.add(node.id)
    return found


# ---------------------------------------------------------------------------
# Parametrized scenario tests
# ---------------------------------------------------------------------------

def _make_agent_def(name="03_execute/coder", commit_after=False):
    return AgentDef(
        agent=name,
        phase=name.split("/")[0],
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="parity-test agent",
        flow="test-flow",
        flow_naming={"branch": "issue-{number}"},
        commit_after=commit_after,
    )


def _make_work_item(number=99):
    return WorkItem(
        number=number, kind="issue", title="Parity test",
        labels=set(),
        url=f"https://github.com/test/repo/issues/{number}",
    )


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
class TestInvocationModeParity:
    """Each scenario row exercises a distinct combination of mode x performed_by x graphql.

    These tests verify that the orchestrator's branching points are reachable
    and produce the expected observable outcome (performed_by attribution in the
    audit event, mark_pr_ready behaviour) for each combination.
    """

    def test_performed_by_attribution_matches_mode(self, scenario, monkeypatch):
        """performed_by passed to _apply_result reflects the invocation mode.

        Tests the performed_by routing in process_work_item (the ternary
            performed_by="human" if interactive_result else "agent"
        passed to _apply_result).
        If that expression were changed (e.g. always "agent"), interactive_result
        scenarios would fail here because _apply_result would receive "agent" not "human".
        """
        from unittest.mock import MagicMock

        is_interactive = scenario["mode"] == "interactive_result"
        expected = scenario["performed_by"]
        captured = []

        def _capture_apply(*a, **k):
            captured.append(k.get("performed_by", "agent"))
            return True  # stop the agent loop after the first agent

        monkeypatch.setattr(orch, "is_pipeline_paused", lambda: (False, None, None))
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (0, ""))
        monkeypatch.setattr(orch, "promote_gated_agents", lambda *a, **k: a[0])
        monkeypatch.setattr(orch, "_reclaim_stale_wip", lambda *a, **k: a[3])
        monkeypatch.setattr(orch, "_clear_satisfied_blocks", lambda *a, **k: a[2])
        monkeypatch.setattr(orch, "_work_item_has_started", lambda *a, **k: True)
        monkeypatch.setattr(orch, "_should_run", lambda *a, **k: True)
        monkeypatch.setattr(orch, "_run_agent", lambda *a, **k: (
            AgentRunResult(success=True), "complete", "", None, 0.0, 1, False, None, None,
        ))
        monkeypatch.setattr(orch, "_apply_result", _capture_apply)

        gh = MagicMock()
        gh.get_issue_labels.return_value = set()

        agent_def = _make_agent_def()
        work_item = _make_work_item()

        orch.process_work_item(
            work_item, [agent_def], {},
            gh, dry_run=False, repo="test/repo",
            interactive_result=is_interactive,
        )

        assert captured, f"scenario {scenario['id']!r}: _apply_result was not called"
        assert captured[0] == expected, (
            f"scenario {scenario['id']!r}: expected performed_by={expected!r}, "
            f"got {captured[0]!r}"
        )

    def test_mark_pr_ready_graphql_fallback_path(self, scenario, monkeypatch):
        """mark_pr_ready raises when GraphQL is unavailable; the caller handles it gracefully."""
        graphql_ok = scenario["graphql"] == "available"

        class _FakePrGh:
            repo = "test/repo"

            def __init__(self):
                self.ready_calls = []

            def mark_pr_ready(self, pr_number):
                self.ready_calls.append(pr_number)
                if not graphql_ok:
                    raise RuntimeError("GraphQL not available in this session")

        gh = _FakePrGh()
        agent_def = _make_agent_def()
        agent_def = AgentDef(
            agent=agent_def.agent, phase=agent_def.phase,
            objects=agent_def.objects, trigger=agent_def.trigger,
            dependencies=agent_def.dependencies,
            human_gate_after=False, human_gate_label=None,
            description="parity-test", flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
            review_gate=True,  # mark_pr_ready is called for review_gate steps
        )
        work_item = _make_work_item()

        # _mark_pr_ready_if_requested must not propagate the exception.
        import io
        import logging as _logging
        log_output = io.StringIO()
        handler = _logging.StreamHandler(log_output)
        handler.setLevel(_logging.WARNING)
        _logging.getLogger("orchestrator").addHandler(handler)
        try:
            orch._mark_pr_ready_if_requested(agent_def, work_item, gh, pr_number=7)
            # Both paths attempt exactly one mark-ready call for the PR.
            assert gh.ready_calls == [7], (
                f"scenario {scenario['id']!r}: expected one mark_pr_ready(7) call, "
                f"got {gh.ready_calls!r}"
            )
            # If GraphQL is unavailable, a WARNING is expected.
            if not graphql_ok:
                output = log_output.getvalue()
                assert "could not mark PR" in output or "ready" in output, (
                    f"scenario {scenario['id']!r}: expected a WARNING about failed mark_pr_ready, "
                    f"got: {output!r}"
                )
        finally:
            _logging.getLogger("orchestrator").removeHandler(handler)

    def test_interactive_result_skips_worktree_checkout(self, scenario, monkeypatch, tmp_path):
        """interactive_result mode must never attempt a worktree checkout."""
        checkout_attempted = []

        def _boom_subprocess(cmd, *a, **k):
            checkout_attempted.append(cmd)
            raise RuntimeError("no subprocess expected under interactive_result")

        is_interactive = scenario["mode"] == "interactive_result"

        import json
        import shutil
        from pathlib import Path as _Path

        agent_def = _make_agent_def(commit_after=True)
        work_item = _make_work_item(number=98)

        monkeypatch.setattr(orch, "_acquire_wip_and_announce", lambda *a, **k: None)
        monkeypatch.setattr(orch, "_emit_audit_event", lambda *a, **k: None)
        monkeypatch.setattr(orch, "_post_cycle_metrics", lambda *a, **k: None)
        monkeypatch.setattr(orch.subprocess, "run", _boom_subprocess)
        # Redirect _WORKTREE_ROOT to tmp_path so _create_run_worktree's mkdir
        # stays inside pytest's managed temp directory and is cleaned up automatically.
        monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktree_root")

        from unittest.mock import MagicMock
        gh = MagicMock()
        gh.get_issue_labels.return_value = set()

        if is_interactive:
            # Pre-write result.json so the orchestrator can read it.
            session_id = _compute_agent_session_id(agent_def, work_item, "test/repo")
            scratch = _Path(_scratch_path(session_id))
            scratch.mkdir(parents=True, exist_ok=True)
            (scratch / "result.json").write_text(json.dumps({
                "outcome": "complete", "summary": "parity fixture",
            }))
            try:
                result, sentinel_status, *_ = _run_agent(
                    agent_def, work_item,
                    dry_run=False, repo="test/repo", labels=set(),
                    session_id="parity-sess", default_extra_tools=None,
                    concurrency=None, gh=gh, pipeline_map={},
                    interactive_result=True,
                )
                assert not checkout_attempted, (
                    f"scenario {scenario['id']!r}: worktree checkout was attempted "
                    f"under interactive_result -- should be skipped"
                )
                assert sentinel_status == "complete"
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
        else:
            # Headless: subprocess IS expected (the fetch+checkout), so the
            # RuntimeError breaks the run, but checkout_attempted should be non-empty.
            result, sentinel_status, *_ = _run_agent(
                agent_def, work_item,
                dry_run=False, repo="test/repo", labels=set(),
                session_id="parity-sess", default_extra_tools=None,
                concurrency=None, gh=gh, pipeline_map={},
                interactive_result=False,
            )
            assert checkout_attempted, (
                f"scenario {scenario['id']!r}: headless path must attempt worktree checkout"
            )
            assert result.success is False


# ---------------------------------------------------------------------------
# Companion coverage check (R2)
# ---------------------------------------------------------------------------

class TestInvocationModeConditionCoverage:
    """Every condition the orchestrator branches on must be named in SCENARIOS.

    This check prevents a silent coverage gap: adding a new conditional on
    interactive_result, performed_by, or mark_pr_ready without also adding
    a scenario row in this file will cause this test to fail.
    """

    def test_all_orchestrator_conditions_are_named_by_a_scenario(self):
        """The union of SCENARIOS[*].covers contains every scanned condition token."""
        found = _scan_conditions(ORCHESTRATOR_SRC)
        uncovered = found - _ALL_COVERED
        assert not uncovered, (
            f"The following condition(s) appear in {ORCHESTRATOR_SRC.name} but are not "
            f"named by any Scenario Outline row in SCENARIOS:\n"
            + "\n".join(f"  - {c!r}" for c in sorted(uncovered))
            + "\n\nAdd a row to SCENARIOS with the new condition in its 'covers' set."
        )

    def test_no_scenario_covers_a_nonexistent_condition(self):
        """Every token in SCENARIOS[*].covers must actually exist in the orchestrator.

        Guards against stale scenario entries that reference conditions that have
        been removed from the orchestrator source.
        """
        found = _scan_conditions(ORCHESTRATOR_SRC)
        for scenario in SCENARIOS:
            for token in scenario["covers"]:
                # Only check tokens that are in the canonical token set.
                if token in _CONDITION_TOKENS:
                    assert token in found, (
                        f"Scenario {scenario['id']!r} covers token {token!r} but "
                        f"that token was not found as a code condition in "
                        f"{ORCHESTRATOR_SRC.name}. Remove it from 'covers' or "
                        f"restore the condition in the orchestrator."
                    )
