"""Tests for outcome-keyed routing (issue #886 sub-issue 2/#983 and #984).

Covers _read_step_result outcome_key validation, _find_route_for_outcome_key,
_is_outcome_route_target, _handle_outcome_route label changes and artefact
comment, prompt injection of AI_AGILE_ROUTING_REASON, _apply_result
routing dispatch vs. the existing review_loop path, per-route cycle counters,
and per-flow route_budget enforcement.

Gherkin scenarios traced:
  - unknown_outcome_key_is_rejected_as_malformed_with_the_key_named_in_the_error
  - blocked_result_with_outcome_key_is_rejected_as_malformed
  - matching_outcome_key_triggers_full_routing_label_sequence_and_artefact_comment
  - routed_target_runs_in_review_mode_with_routing_reason_in_its_prompt
  - result_with_no_outcome_key_follows_existing_review_loop_path_unchanged
  - headless_and_interactive_result_paths_produce_the_same_outcome_for_a_routed_result
  - max_cycles_limit_halts_route_and_leaves_step_under_review (issue #984)
  - route_budget_exhaustion_halts_routing_and_leaves_routing_step_under_review (issue #984)
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

import json
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest
import pipeline_orchestrator as orch
from pipeline_orchestrator import (
    AgentDef, AgentRunResult, StepResult, WorkItem,
    STATUS_COMPLETE, STATUS_REVIEW, STATUS_BLOCKED, STATUS_REQUESTED,
    OUTCOME_ROUTED_PENDING_LABEL,
    ROUTE_CYCLE_LABEL_PREFIX,
    ROUTE_BUDGET_LABEL_PREFIX,
    _read_step_result,
    _find_route_for_outcome_key,
    _is_outcome_route_target,
    _handle_outcome_route,
    _get_route_cycle_count,
    _get_route_budget_spent,
    _resolve_agent_invocation,
    _resolve_applied_status,
    _apply_result,
    _run_agent,
    _compute_agent_session_id,
    _scratch_path,
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_agent_def(name: str = "03_execute/coder", **overrides) -> AgentDef:
    kwargs = dict(
        agent=name,
        phase=name.split("/")[0],
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test agent",
    )
    kwargs.update(overrides)
    return AgentDef(**kwargs)


def _make_work_item(number: int = 42) -> WorkItem:
    return WorkItem(
        number=number, kind="issue", title="Test issue",
        labels=set(), url=f"https://github.com/test/repo/issues/{number}",
    )


# ---------------------------------------------------------------------------
# _read_step_result -- outcome_key validation
# ---------------------------------------------------------------------------

class TestReadStepResultOutcomeKey:
    """Scenario: Blocked result with outcome_key is rejected as malformed."""

    def test_blocked_with_outcome_key_rejected(self, tmp_path):
        payload = {"outcome": "blocked", "summary": "stuck", "outcome_key": "test-route"}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert result is None
        assert "blocked" in reason

    def test_review_with_outcome_key_accepted(self, tmp_path):
        payload = {"outcome": "review", "summary": "sent back", "outcome_key": "my-route"}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert reason == ""
        assert result is not None
        assert result.outcome_key == "my-route"

    def test_complete_with_outcome_key_accepted(self, tmp_path):
        """outcome_key on complete is accepted; routing will not fire."""
        payload = {"outcome": "complete", "summary": "done", "outcome_key": "some-key"}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert reason == ""
        assert result is not None
        assert result.outcome_key == "some-key"

    def test_outcome_key_non_string_rejected(self, tmp_path):
        payload = {"outcome": "review", "summary": "ok", "outcome_key": 42}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert result is None
        assert "outcome_key" in reason

    def test_outcome_key_absent_defaults_to_empty(self, tmp_path):
        payload = {"outcome": "complete", "summary": "ok"}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert reason == ""
        assert result is not None
        assert result.outcome_key == ""

    def test_outcome_key_null_treated_as_absent(self, tmp_path):
        payload = {"outcome": "review", "summary": "ok", "outcome_key": None}
        (tmp_path / "result.json").write_text(json.dumps(payload))
        result, reason = _read_step_result(str(tmp_path))
        assert reason == ""
        assert result is not None
        assert result.outcome_key == ""


# ---------------------------------------------------------------------------
# _find_route_for_outcome_key
# ---------------------------------------------------------------------------

class TestFindRouteForOutcomeKey:
    def _agent_with_outcomes(self, outcomes):
        return _make_agent_def(outcomes=outcomes)

    def test_matching_key_with_route_returns_route(self):
        route = {"re_invoke": "03_execute/coder", "max_cycles": 2}
        agent = self._agent_with_outcomes([{"key": "test-disputed", "route": route}])
        result = _find_route_for_outcome_key(agent, "test-disputed")
        assert result == route

    def test_matching_key_without_route_returns_none(self):
        agent = self._agent_with_outcomes([{"key": "no-route"}])
        result = _find_route_for_outcome_key(agent, "no-route")
        assert result is None

    def test_unknown_key_returns_none(self):
        route = {"re_invoke": "03_execute/coder", "max_cycles": 2}
        agent = self._agent_with_outcomes([{"key": "test-disputed", "route": route}])
        result = _find_route_for_outcome_key(agent, "other-key")
        assert result is None

    def test_empty_outcomes_returns_none(self):
        agent = _make_agent_def()
        result = _find_route_for_outcome_key(agent, "any-key")
        assert result is None


# ---------------------------------------------------------------------------
# _is_outcome_route_target
# ---------------------------------------------------------------------------

class TestIsOutcomeRouteTarget:
    def test_target_in_pipeline_returns_true(self):
        coder = _make_agent_def("03_execute/coder")
        merge_conflict = _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{
                "key": "conflict-in-code",
                "route": {"re_invoke": "03_execute/coder", "max_cycles": 2},
            }],
        )
        pipeline_map = {coder.agent: coder, merge_conflict.agent: merge_conflict}
        assert _is_outcome_route_target(coder, pipeline_map) is True

    def test_non_target_returns_false(self):
        coder = _make_agent_def("03_execute/coder")
        reviewer = _make_agent_def("03_execute/pr-reviewer")
        pipeline_map = {coder.agent: coder, reviewer.agent: reviewer}
        assert _is_outcome_route_target(coder, pipeline_map) is False

    def test_empty_pipeline_returns_false(self):
        coder = _make_agent_def("03_execute/coder")
        assert _is_outcome_route_target(coder, {}) is False


# ---------------------------------------------------------------------------
# _handle_outcome_route
# ---------------------------------------------------------------------------

class TestHandleOutcomeRoute:
    """Scenario: Matching outcome_key triggers full routing label sequence."""

    def _routing_step(self, also_clear=None):
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        if also_clear:
            route["also_clear"] = also_clear
        return _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{"key": "conflict-in-code", "route": route}],
        )

    def _coder_def(self):
        return _make_agent_def("03_execute/coder")

    def test_clears_routing_step_review_label(self):
        routing = self._routing_step()
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label, coder.complete_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "Found a conflict",
        )

        gh.remove_label.assert_any_call(wi.number, routing.review_label)
        assert routing.review_label not in result

    def test_applies_target_requested_label(self):
        routing = self._routing_step()
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "summary text",
        )

        gh.add_label.assert_any_call(wi.number, coder.status_label(STATUS_REQUESTED))
        assert coder.status_label(STATUS_REQUESTED) in result

    def test_applies_outcome_routed_pending_label(self):
        routing = self._routing_step()
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "summary text",
        )

        gh.add_label.assert_any_call(wi.number, OUTCOME_ROUTED_PENDING_LABEL)
        assert OUTCOME_ROUTED_PENDING_LABEL in result

    def test_posts_artefact_comment_with_key_step_name_and_summary(self):
        routing = self._routing_step()
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "fixture conflict found in test.feature",
        )

        gh.post_comment.assert_called_once()
        comment_body = gh.post_comment.call_args[0][1]
        assert "<!-- ai-agile/artefact/v1 by 03_execute/merge-conflict -->" in comment_body
        assert "conflict-in-code" in comment_body
        assert "conflict-in-code -- 03_execute/merge-conflict" in comment_body
        assert "fixture conflict found in test.feature" in comment_body

    def test_clears_also_clear_complete_label(self):
        ci_gate = _make_agent_def("03_execute/ci-gate")
        routing = self._routing_step(also_clear=["03_execute/ci-gate"])
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder, ci_gate.agent: ci_gate}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3, "also_clear": ["03_execute/ci-gate"]}
        labels = {routing.review_label, ci_gate.complete_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "summary",
        )

        gh.remove_label.assert_any_call(wi.number, ci_gate.complete_label)
        assert ci_gate.complete_label not in result

    def test_clears_also_clear_gate_label(self):
        gated_step = _make_agent_def(
            "01_product_docs/prd-writer",
            human_gate_after=True,
            human_gate_label="prd-writer:approved",
        )
        routing = self._routing_step(also_clear=["01_product_docs/prd-writer"])
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder, gated_step.agent: gated_step}
        route = {
            "re_invoke": "03_execute/coder",
            "max_cycles": 3,
            "also_clear": ["01_product_docs/prd-writer"],
        }
        labels = {routing.review_label, "prd-writer:approved"}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "summary",
        )

        gh.remove_label.assert_any_call(wi.number, "prd-writer:approved")
        assert "prd-writer:approved" not in result

    def test_unknown_re_invoke_returns_labels_unchanged(self):
        routing = self._routing_step()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {}  # target not present
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "conflict-in-code", "summary",
        )

        assert routing.review_label in result
        gh.add_label.assert_not_called()


# ---------------------------------------------------------------------------
# Prompt injection: AI_AGILE_ROUTING_REASON
# ---------------------------------------------------------------------------

class TestPromptRoutingReason:
    """Scenario: Routed target runs in review mode with routing reason in its prompt."""

    def test_routing_reason_absent_when_not_set(self, tmp_path):
        agent = _make_agent_def("03_execute/coder")
        wi = _make_work_item()
        # Create a minimal agent file
        agent_file = tmp_path / ".claude" / "agents" / "03_execute" / "coder.md"
        agent_file.parent.mkdir(parents=True)
        agent_file.write_text("---\nname: 03_execute/coder\ndescription: test\n---\nDo work.")

        with pytest.MonkeyPatch().context() as mp:
            mp.setattr(orch, "SUBMODULE_ROOT", tmp_path)
            resolved = _resolve_agent_invocation(
                agent, wi, "test/repo",
                invocation_mode="review",
            )
        assert resolved is not None
        assert "AI_AGILE_ROUTING_REASON" not in resolved.prompt

    def test_routing_reason_injected_in_prompt(self, tmp_path):
        agent = _make_agent_def("03_execute/coder")
        wi = _make_work_item()
        agent_file = tmp_path / ".claude" / "agents" / "03_execute" / "coder.md"
        agent_file.parent.mkdir(parents=True)
        agent_file.write_text("---\nname: 03_execute/coder\ndescription: test\n---\nDo work.")

        reason = "conflict-in-code -- merge-conflict\n\nfixture conflict in test.feature"
        with pytest.MonkeyPatch().context() as mp:
            mp.setattr(orch, "SUBMODULE_ROOT", tmp_path)
            resolved = _resolve_agent_invocation(
                agent, wi, "test/repo",
                invocation_mode="review",
                routing_reason=reason,
            )
        assert resolved is not None
        # env var line must be single-line (no embedded newlines)
        env_line = next(
            (ln for ln in resolved.prompt.splitlines() if ln.startswith("AI_AGILE_ROUTING_REASON=")),
            None,
        )
        assert env_line is not None, "AI_AGILE_ROUTING_REASON= not found in prompt"
        assert "conflict-in-code" in env_line
        assert "\n" not in env_line
        # full multi-line reason appears in the dedicated section
        assert "## Routing reason" in resolved.prompt
        assert "fixture conflict in test.feature" in resolved.prompt

    def test_invocation_mode_review_set_for_outcome_route(self, tmp_path):
        agent = _make_agent_def("03_execute/coder")
        wi = _make_work_item()
        agent_file = tmp_path / ".claude" / "agents" / "03_execute" / "coder.md"
        agent_file.parent.mkdir(parents=True)
        agent_file.write_text("---\nname: 03_execute/coder\ndescription: test\n---\nDo work.")

        with pytest.MonkeyPatch().context() as mp:
            mp.setattr(orch, "SUBMODULE_ROOT", tmp_path)
            resolved = _resolve_agent_invocation(
                agent, wi, "test/repo",
                invocation_mode="review",
                routing_reason="the-reason",
            )
        assert resolved is not None
        assert "AI_AGILE_INVOCATION_MODE=review" in resolved.prompt


# ---------------------------------------------------------------------------
# _apply_result -- outcome_key routing dispatch
# ---------------------------------------------------------------------------

class TestApplyResultOutcomeRouting:
    """Scenario: Unknown outcome_key is rejected as malformed with the key named in the error."""

    def _make_pipeline_map(self, routing_step, coder):
        return {routing_step.agent: routing_step, coder.agent: coder}

    def _make_result(self):
        return AgentRunResult(success=True)

    def _make_base_step_result(self, outcome="review", outcome_key="", summary="did it"):
        return StepResult(outcome=outcome, summary=summary, outcome_key=outcome_key)

    def _apply(self, agent_def, work_item, step_result, pipeline_map, labels=None, gh=None):
        if gh is None:
            gh = MagicMock()
            gh.get_issue_labels.return_value = set(labels or set())
        result = self._make_result()
        return _apply_result(
            agent_def, work_item, result,
            sentinel_status=step_result.outcome if step_result else None,
            sentinel_message=getattr(step_result, "message", "") if step_result else "",
            pre_agent_worktree="",
            invoked_at=0.0,
            attempt=0,
            labels=set(labels or set()),
            concurrency=None,
            gh=gh,
            session_id="",
            repo="test/repo",
            pipeline_map=pipeline_map,
            step_result=step_result,
        )

    def test_unknown_outcome_key_fails_step(self):
        """Scenario: Unknown outcome_key is rejected as malformed with the key named in the error."""
        routing_step = _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{"key": "known-key", "route": {"re_invoke": "03_execute/coder", "max_cycles": 2}}],
        )
        coder = _make_agent_def("03_execute/coder")
        pipeline_map = self._make_pipeline_map(routing_step, coder)
        step_result = self._make_base_step_result(outcome="review", outcome_key="unknown-key")
        gh = MagicMock()
        gh.get_issue_labels.return_value = set()
        wi = _make_work_item()

        self._apply(routing_step, wi, step_result, pipeline_map, gh=gh)

        # _apply_failed should have been called (adds :failed label)
        added_labels = [c[0][1] for c in gh.add_label.call_args_list]
        assert routing_step.failed_label in added_labels, (
            f"step should have been marked {routing_step.failed_label!r} for unknown outcome_key; "
            f"got: {added_labels}"
        )
        # The bad key is caught before any terminal status is written: :review is never applied.
        assert routing_step.review_label not in added_labels, (
            f"unknown outcome_key must not apply {routing_step.review_label!r}; got: {added_labels}"
        )

    def test_unknown_outcome_key_error_names_the_key(self):
        """The error message names the unrecognised key."""
        routing_step = _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{"key": "known-key", "route": {"re_invoke": "03_execute/coder", "max_cycles": 2}}],
        )
        coder = _make_agent_def("03_execute/coder")
        pipeline_map = self._make_pipeline_map(routing_step, coder)
        step_result = self._make_base_step_result(outcome="review", outcome_key="mystery-route")
        gh = MagicMock()
        gh.get_issue_labels.return_value = set()
        wi = _make_work_item()

        self._apply(routing_step, wi, step_result, pipeline_map, gh=gh)

        # Find the failure comment that names the key
        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        assert any("mystery-route" in b for b in comment_bodies), (
            "failure reason must name the unrecognised outcome_key"
        )

    def test_no_outcome_key_uses_review_loop(self):
        """Scenario: Result with no outcome_key follows existing review_loop path unchanged."""
        reviewer = _make_agent_def(
            "03_execute/pr-reviewer",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        coder = _make_agent_def("03_execute/coder")
        pipeline_map = {reviewer.agent: reviewer, coder.agent: coder}
        step_result = self._make_base_step_result(outcome="review", outcome_key="")
        gh = MagicMock()
        gh.get_issue_labels.return_value = {reviewer.review_label, coder.complete_label}
        wi = _make_work_item()
        wi.labels = {reviewer.review_label, coder.complete_label}

        self._apply(reviewer, wi, step_result, pipeline_map, labels={reviewer.review_label, coder.complete_label}, gh=gh)

        # review_loop should fire: reviewer :review cleared, coder :complete cleared
        remove_calls = [str(c) for c in gh.remove_label.call_args_list]
        assert any(reviewer.review_label in c for c in remove_calls), (
            "review_loop should clear reviewer :review"
        )
        assert any(coder.complete_label in c for c in remove_calls), (
            "review_loop should clear coder :complete"
        )

    def test_declared_key_without_route_is_not_failed(self):
        """A declared key that has no route is valid: the step is not failed and falls back to review_loop."""
        reviewer = _make_agent_def(
            "03_execute/pr-reviewer",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
            outcomes=[{"key": "informational"}],
        )
        coder = _make_agent_def("03_execute/coder")
        pipeline_map = {reviewer.agent: reviewer, coder.agent: coder}
        step_result = self._make_base_step_result(outcome="review", outcome_key="informational")
        gh = MagicMock()
        gh.get_issue_labels.return_value = {reviewer.review_label, coder.complete_label}
        wi = _make_work_item()
        wi.labels = {reviewer.review_label, coder.complete_label}

        self._apply(reviewer, wi, step_result, pipeline_map, labels={reviewer.review_label, coder.complete_label}, gh=gh)

        added = [c[0][1] for c in gh.add_label.call_args_list]
        assert reviewer.failed_label not in added, "a declared key without a route must not fail the step"

    def test_valid_outcome_key_triggers_outcome_route(self):
        """Scenario: Matching outcome_key triggers full routing label sequence."""
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        routing_step = _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{"key": "conflict-in-code", "route": route}],
        )
        coder = _make_agent_def("03_execute/coder")
        pipeline_map = self._make_pipeline_map(routing_step, coder)
        step_result = self._make_base_step_result(
            outcome="review", outcome_key="conflict-in-code", summary="found a conflict"
        )
        gh = MagicMock()
        gh.get_issue_labels.return_value = {routing_step.review_label}
        wi = _make_work_item()
        wi.labels = {routing_step.review_label}

        self._apply(routing_step, wi, step_result, pipeline_map,
                    labels={routing_step.review_label}, gh=gh)

        # routing should fire: routing step :review cleared
        remove_calls = [str(c) for c in gh.remove_label.call_args_list]
        assert any(routing_step.review_label in c for c in remove_calls)
        # target :requested applied
        add_calls = [str(c) for c in gh.add_label.call_args_list]
        assert any(coder.status_label(STATUS_REQUESTED) in c for c in add_calls)
        # outcome-routed:pending applied
        assert any(OUTCOME_ROUTED_PENDING_LABEL in c for c in add_calls)
        # artefact comment posted
        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        assert any("conflict-in-code" in b for b in comment_bodies)


# ---------------------------------------------------------------------------
# _resolve_applied_status -- outcomes step without outcome_key => :blocked
# ---------------------------------------------------------------------------

class TestResolveAppliedStatusOutcomes:
    """Scenario: Outcomes-bearing step emits :review with no outcome_key => :blocked (RV-001).

    A step that declares outcome routes but emits :review without an outcome_key
    has no automated resolution path. It must be demoted to :blocked, not left
    stuck at :review with no way to progress.
    """

    def _outcomes_step(self):
        return _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[{"key": "conflict-in-code", "route": {"re_invoke": "03_execute/coder", "max_cycles": 2}}],
        )

    def _wi(self):
        return _make_work_item()

    def test_review_with_no_outcome_key_demotes_to_blocked(self):
        """Step with declared routes + :review + no outcome_key -> applied :blocked."""
        step = self._outcomes_step()
        step_result = StepResult(outcome=STATUS_REVIEW, summary="done", outcome_key="")
        gh = MagicMock()

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, gh, step_result=step_result)

        assert result == STATUS_BLOCKED

    def test_review_with_outcome_key_keeps_review(self):
        """Step with declared routes + :review + non-empty outcome_key -> applied :review."""
        step = self._outcomes_step()
        step_result = StepResult(outcome=STATUS_REVIEW, summary="done", outcome_key="conflict-in-code")
        gh = MagicMock()

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, gh, step_result=step_result)

        assert result == STATUS_REVIEW

    def test_review_with_key_only_outcome_demotes_to_blocked(self):
        """A declared key with no route is valid but routes nothing -> applied :blocked."""
        step = _make_agent_def(
            "03_execute/merge-conflict",
            outcomes=[
                {"key": "conflict-in-code", "route": {"re_invoke": "03_execute/coder", "max_cycles": 2}},
                {"key": "informational"},
            ],
        )
        step_result = StepResult(outcome=STATUS_REVIEW, summary="done", outcome_key="informational")

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, MagicMock(), step_result=step_result)

        assert result == STATUS_BLOCKED

    def test_review_with_unknown_key_keeps_review_so_it_is_rejected(self):
        """An undeclared key stays :review so the malformed check can fail the step."""
        step = self._outcomes_step()
        step_result = StepResult(outcome=STATUS_REVIEW, summary="done", outcome_key="mystery")

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, MagicMock(), step_result=step_result)

        assert result == STATUS_REVIEW

    def test_review_without_step_result_demotes_to_blocked(self):
        """Step with declared routes + :review + no step_result -> applied :blocked."""
        step = self._outcomes_step()
        gh = MagicMock()

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, gh, step_result=None)

        assert result == STATUS_BLOCKED

    def test_step_without_outcomes_still_demotes_to_blocked(self):
        """Step with no declared routes + :review -> applied :blocked (pre-existing behaviour)."""
        step = _make_agent_def("03_execute/coder")
        step_result = StepResult(outcome=STATUS_REVIEW, summary="done", outcome_key="")
        gh = MagicMock()

        result = _resolve_applied_status(step, self._wi(), STATUS_REVIEW, gh, step_result=step_result)

        assert result == STATUS_BLOCKED


# ---------------------------------------------------------------------------
# _get_route_cycle_count and _get_route_budget_spent
# ---------------------------------------------------------------------------

class TestGetRouteCycleCount:
    def test_no_labels_returns_zero(self):
        assert _get_route_cycle_count(set(), "merge-conflict", "conflict-in-code") == 0

    def test_matching_label_returns_count(self):
        label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.conflict-in-code:2"
        assert _get_route_cycle_count({label}, "merge-conflict", "conflict-in-code") == 2

    def test_unrelated_label_ignored(self):
        label = f"{ROUTE_CYCLE_LABEL_PREFIX}other-step.other-key:5"
        assert _get_route_cycle_count({label}, "merge-conflict", "conflict-in-code") == 0

    def test_malformed_count_ignored(self):
        label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.conflict-in-code:notanumber"
        assert _get_route_cycle_count({label}, "merge-conflict", "conflict-in-code") == 0


class TestGetRouteBudgetSpent:
    def test_no_labels_returns_zero(self):
        assert _get_route_budget_spent(set(), "standard-delivery") == 0

    def test_matching_label_returns_count(self):
        label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:4"
        assert _get_route_budget_spent({label}, "standard-delivery") == 4

    def test_different_flow_ignored(self):
        label = f"{ROUTE_BUDGET_LABEL_PREFIX}other-flow:3"
        assert _get_route_budget_spent({label}, "standard-delivery") == 0

    def test_malformed_count_ignored(self):
        label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:bad"
        assert _get_route_budget_spent({label}, "standard-delivery") == 0


# ---------------------------------------------------------------------------
# _handle_outcome_route -- cycle counter and budget enforcement (issue #984)
# ---------------------------------------------------------------------------

class TestHandleOutcomeRouteCycleLimit:
    """Scenario: Max-cycles limit halts route and leaves step under review."""

    def _routing_step(self, max_cycles=3, flow="standard-delivery", route_budget=10):
        return _make_agent_def(
            "03_execute/merge-conflict",
            flow=flow,
            flow_route_budget=route_budget,
            outcomes=[{
                "key": "quality",
                "route": {"re_invoke": "03_execute/coder", "max_cycles": max_cycles},
            }],
        )

    def _coder_def(self):
        return _make_agent_def("03_execute/coder")

    def test_max_cycles_exceeded_leaves_review_label_intact(self):
        """Scenario: reaching max_cycles leaves routing step at :review."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        # Simulate 3 prior cycles: label shows count 3
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:3"
        labels = {routing.review_label, cycle_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "still failing",
        )

        # :review must remain
        assert routing.review_label in result
        # target :requested must NOT have been applied
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert coder.status_label(STATUS_REQUESTED) not in add_calls

    def test_max_cycles_exceeded_posts_comment_naming_route_and_count(self):
        """Comment names the route key and actual fire count (current_cycle, not next_cycle)."""
        routing = self._routing_step(max_cycles=2)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 2}
        # current_cycle=2 means it has fired 2 times; max_cycles=2 so next would be 3 > 2 => halt
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:2"
        labels = {routing.review_label, cycle_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        # Comment must name the route key
        assert any("quality" in b for b in comment_bodies)
        # Comment must mention current_cycle=2 (the actual fire count), not 3 (next_cycle)
        assert any("2 cycle(s) of 2" in b for b in comment_bodies), (
            "comment should say '2 cycle(s) of 2' naming current_cycle not next_cycle"
        )
        assert not any("3 cycle(s)" in b for b in comment_bodies), (
            "comment must not use next_cycle=3; that overstates the fire count"
        )

    def test_within_max_cycles_routes_normally(self):
        """Below max_cycles, routing fires and :requested is applied."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        labels = {routing.review_label, cycle_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert coder.status_label(STATUS_REQUESTED) in add_calls

    def test_within_max_cycles_increments_cycle_counter_label(self):
        """Successful route increments the route-cycle label for the (step, key) pair."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        # Current cycle count is 1
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        labels = {routing.review_label, cycle_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        new_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:2"
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert new_cycle_label in add_calls
        assert new_cycle_label in result

    def test_first_route_sets_cycle_counter_to_one(self):
        """First route (no prior label) sets cycle counter to 1."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        cycle_label_1 = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert cycle_label_1 in add_calls

    def test_old_cycle_label_discarded_even_if_remove_label_raises(self):
        """Old cycle counter label is removed from in-memory set even when remove_label API fails."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        # remove_label raises on the old cycle label
        old_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        gh.remove_label.side_effect = lambda number, lbl: (_ for _ in ()).throw(
            Exception("API error")
        ) if lbl == old_cycle_label else None
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label, old_cycle_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        # Old label must be discarded from the in-memory set despite the API error
        assert old_cycle_label not in result, (
            "stale old_cycle_label must be discarded from labels even when remove_label fails"
        )

    def test_failed_add_keeps_old_cycle_label(self):
        """If applying the new cycle counter fails, the old one is kept so the count is not reset."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        old_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        new_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:2"
        gh.add_label.side_effect = lambda number, lbl: (_ for _ in ()).throw(
            Exception("API error")
        ) if lbl == new_cycle_label else None
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label, old_cycle_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        removed = [c[0][1] for c in gh.remove_label.call_args_list]
        assert old_cycle_label not in removed, "old cycle label must not be removed when the add failed"
        assert old_cycle_label in result, "old cycle label must stay in the returned label set"

    def test_failed_add_keeps_old_budget_label(self):
        """If applying the new budget counter fails, the old one is kept so the spend is not reset."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        old_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}{routing.flow}:1"
        new_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}{routing.flow}:2"
        gh.add_label.side_effect = lambda number, lbl: (_ for _ in ()).throw(
            Exception("API error")
        ) if lbl == new_budget_label else None
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label, old_budget_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        removed = [c[0][1] for c in gh.remove_label.call_args_list]
        assert old_budget_label not in removed, "old budget label must not be removed when the add failed"
        assert old_budget_label in result, "old budget label must stay in the returned label set"

    def test_failed_review_removal_undoes_route_and_leaves_counters(self):
        """If :review cannot be cleared the route is undone and no counter advances."""
        routing = self._routing_step(max_cycles=3)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        gh.remove_label.side_effect = lambda number, lbl: (_ for _ in ()).throw(
            Exception("API error")
        ) if lbl == routing.review_label else None
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 3}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        added = [c[0][1] for c in gh.add_label.call_args_list]
        assert not any(l.startswith(ROUTE_CYCLE_LABEL_PREFIX) for l in added), "cycle counter must not advance"
        assert not any(l.startswith(ROUTE_BUDGET_LABEL_PREFIX) for l in added), "budget counter must not advance"
        removed = [c[0][1] for c in gh.remove_label.call_args_list]
        assert coder.status_label(STATUS_REQUESTED) in removed, ":requested must be undone"
        assert OUTCOME_ROUTED_PENDING_LABEL in removed, "pending label must be undone"
        assert OUTCOME_ROUTED_PENDING_LABEL not in result

    def test_halt_comment_names_counter_label_for_reset(self):
        """Cycle-limit halt comment names the counter label the operator must remove to reset."""
        routing = self._routing_step(max_cycles=2)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 2}
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:2"
        labels = {routing.review_label, cycle_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        assert any("route-cycle:" in b for b in comment_bodies), (
            "halt comment should name the counter label so operator knows what to remove"
        )
        assert any("fix" in b.lower() or "underlying" in b.lower() for b in comment_bodies), (
            "halt comment should guide operator to fix the underlying issue"
        )


class TestHandleOutcomeRouteFlowBudget:
    """Scenario: Route budget exhaustion halts routing and leaves routing step under review."""

    def _routing_step(self, max_cycles=3, flow="standard-delivery", route_budget=5):
        return _make_agent_def(
            "03_execute/merge-conflict",
            flow=flow,
            flow_route_budget=route_budget,
            outcomes=[{
                "key": "quality",
                "route": {"re_invoke": "03_execute/coder", "max_cycles": max_cycles},
            }],
        )

    def _coder_def(self):
        return _make_agent_def("03_execute/coder")

    def test_budget_exhausted_leaves_review_label_intact(self):
        """Scenario: reaching route_budget leaves routing step at :review."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        # Simulate budget fully spent: 5 of 5 used
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:5"
        labels = {routing.review_label, budget_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        # :review must remain
        assert routing.review_label in result
        # target :requested must NOT have been applied
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert coder.status_label(STATUS_REQUESTED) not in add_calls

    def test_budget_exhausted_posts_comment_stating_budget_spent(self):
        """Comment states the route budget was spent when budget is exhausted."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:5"
        labels = {routing.review_label, budget_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        # Comment must name the budget value
        assert any("5" in b for b in comment_bodies)
        # Comment must indicate budget was spent
        assert any("budget" in b.lower() for b in comment_bodies)

    def test_within_budget_routes_normally(self):
        """Below route_budget, routing fires normally."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        # 4 of 5 used
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:4"
        labels = {routing.review_label, budget_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert coder.status_label(STATUS_REQUESTED) in add_calls

    def test_within_budget_increments_budget_label(self):
        """Successful route increments the route-budget-spent label for the flow."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        # 3 of 5 used
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:3"
        labels = {routing.review_label, budget_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        new_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:4"
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert new_budget_label in add_calls
        assert new_budget_label in result

    def test_first_route_sets_budget_to_one(self):
        """First route (no prior budget label) sets budget spent to 1."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        labels = {routing.review_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        budget_label_1 = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:1"
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert budget_label_1 in add_calls

    def test_cycle_limit_checked_before_budget(self):
        """Cycle limit is checked before budget; cycle-limit comment is posted when both would trigger."""
        routing = self._routing_step(max_cycles=1, route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 1}
        # Both limits would trigger: cycle at max (1), budget at 4 of 5
        cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}merge-conflict.quality:1"
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:4"
        labels = {routing.review_label, cycle_label, budget_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        # Only one halting comment should be posted (cycle limit wins)
        assert gh.post_comment.call_count == 1
        comment_body = str(gh.post_comment.call_args[0][1])
        # Cycle limit comment names the route key
        assert "quality" in comment_body

    def test_old_budget_label_discarded_even_if_remove_label_raises(self):
        """Old budget counter label is removed from in-memory set even when remove_label API fails."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        old_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:3"
        gh.remove_label.side_effect = lambda number, lbl: (_ for _ in ()).throw(
            Exception("API error")
        ) if lbl == old_budget_label else None
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        labels = {routing.review_label, old_budget_label}

        result = _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        # Old label must be discarded from the in-memory set despite the API error
        assert old_budget_label not in result, (
            "stale old_budget_label must be discarded from labels even when remove_label fails"
        )

    def test_budget_halt_comment_names_counter_label_for_reset(self):
        """Budget-exhaustion halt comment names the counter label the operator must remove to reset."""
        routing = self._routing_step(route_budget=5)
        coder = self._coder_def()
        wi = _make_work_item()
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        route = {"re_invoke": "03_execute/coder", "max_cycles": 10}
        budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}standard-delivery:5"
        labels = {routing.review_label, budget_label}

        _handle_outcome_route(
            gh, routing, wi, labels, pipeline_map,
            route, "quality", "summary",
        )

        comment_bodies = [str(c) for c in gh.post_comment.call_args_list]
        assert any("route-budget-spent:" in b for b in comment_bodies), (
            "halt comment should name the budget counter label so operator knows what to remove"
        )
        assert any("fix" in b.lower() or "underlying" in b.lower() for b in comment_bodies), (
            "halt comment should guide operator to fix the underlying issue"
        )
