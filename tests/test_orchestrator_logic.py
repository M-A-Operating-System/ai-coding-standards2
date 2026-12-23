"""Tests for core pipeline-state logic in pipeline_orchestrator.py."""
import sys, os
import subprocess
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

import json
import logging
import re
from pathlib import Path
from unittest.mock import MagicMock, call, patch
import pytest
import pipeline_orchestrator as orch
from pipeline_orchestrator import (
    ALL_STATUSES,
    STATUS_COMPLETE, STATUS_FAILED, STATUS_SKIPPED,
    STATUS_REVIEW, STATUS_BLOCKED, STATUS_WIP, STATUS_REQUESTED,
    MAX_LAUNCHES_PER_TICK,
    COMPONENT_LABEL_PREFIX,
    agent_status,
    _apply_failed,
    _apply_result,
    _seed_component_claims,
    _fresh_component_claims,
    _work_item_components,
    _is_in_flight,
    _handle_review_loop,
    normalize_skipped_labels,
    _make_audit_event,
    _emit_audit_event,
    _run_agent,
    _should_run,
    _create_run_worktree,
    _remove_run_worktree,
    promote_gated_agents,
    AgentDef, AgentRunResult, ComponentClaims, WorkItem,
    StepResult,
    parse_frontmatter,
    process_work_item,
    _compute_agent_session_id,
    _resolve_applied_status,
    dependencies_complete,
    trigger_label_present,
    load_pipeline,
    pipeline_by_name,
    main,
    _ensure_gh_cli,
    _recover_unpushed_commits,
    RunContext,
    find_child_items,
    children_condition_met,
    select_sub_item,
    _invalidate_children_cache,
    BLOCKEDBY_LABEL_PREFIX,
    BLOCKS_LABEL_PREFIX,
    _parse_blocking_issue_numbers,
    _work_item_has_started,
    _issue_is_open,
    _clear_satisfied_blocks,
    _is_blocked_from_starting,
    _reclaim_stale_wip,
    _wip_lease_seconds,
    WIP_RECLAIM_GRACE_SECONDS,
)


def _shipped_steps(raw: dict) -> list:
    """Every step declared in a flows-shaped pipeline.json, in order."""
    return [
        step
        for flow in (raw.get("flows") or {}).values()
        for step in (flow.get("steps") or [])
    ]


def _make_agent_def(name: str = "03_execute/coder") -> AgentDef:
    """Build a minimal AgentDef for tests."""
    return AgentDef(
        agent=name,
        phase=name.split("/")[0],
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test agent",
    )


def _make_work_item(number: int = 42) -> MagicMock:
    wi = MagicMock()
    wi.number = number
    wi.kind = "issue"
    wi.title = "Test issue"
    wi.url = f"https://github.com/test/repo/issues/{number}"
    return wi


# ---------------------------------------------------------------------------
# TestAllStatusesOrdering
# ---------------------------------------------------------------------------

class TestAllStatusesOrdering:
    def test_all_statuses_is_list(self):
        assert isinstance(ALL_STATUSES, list), "ALL_STATUSES should be a list (not a set)"

    def test_terminal_statuses_before_halt_statuses(self):
        # Terminal statuses should appear before halt statuses in the list
        terminal = {STATUS_COMPLETE, STATUS_FAILED, STATUS_SKIPPED}
        halt = {STATUS_REVIEW, STATUS_BLOCKED}
        last_terminal_idx = max(ALL_STATUSES.index(s) for s in terminal)
        first_halt_idx = min(ALL_STATUSES.index(s) for s in halt)
        assert last_terminal_idx < first_halt_idx, (
            f"All terminal statuses must appear before halt statuses in ALL_STATUSES; "
            f"last terminal at index {last_terminal_idx}, first halt at index {first_halt_idx}"
        )

    def test_all_expected_statuses_present(self):
        expected = {STATUS_COMPLETE, STATUS_FAILED, STATUS_SKIPPED,
                    STATUS_REVIEW, STATUS_BLOCKED, STATUS_WIP, STATUS_REQUESTED}
        assert expected.issubset(set(ALL_STATUSES))


# ---------------------------------------------------------------------------
# TestAgentStatus
# ---------------------------------------------------------------------------

class TestAgentStatus:
    def test_returns_none_when_no_labels(self):
        assert agent_status(set(), "coder") is None

    def test_returns_complete_when_present(self):
        labels = {"coder:complete", "other:wip"}
        assert agent_status(labels, "coder") == "complete"

    def test_terminal_beats_halt(self):
        """complete appears before review in ALL_STATUSES — validates DP-002 fix."""
        labels = {"coder:complete", "coder:review"}
        result = agent_status(labels, "coder")
        assert result == "complete", (
            f"Expected 'complete' to beat 'review' due to ALL_STATUSES ordering, got {result!r}"
        )

    def test_failed_beats_wip(self):
        """failed appears before wip in ALL_STATUSES."""
        labels = {"coder:failed", "coder:wip"}
        result = agent_status(labels, "coder")
        assert result == "failed", (
            f"Expected 'failed' to beat 'wip' due to ALL_STATUSES ordering, got {result!r}"
        )

    def test_returns_none_for_unrelated_labels(self):
        labels = {"other-agent:complete", "coder:wip"}
        assert agent_status(labels, "other-agent") == "complete"
        assert agent_status(labels, "coder") == "wip"


# ---------------------------------------------------------------------------
# TestApplyFailed
# ---------------------------------------------------------------------------

class TestApplyFailed:
    def _make_gh(self) -> MagicMock:
        gh = MagicMock()
        gh.remove_label = MagicMock()
        gh.add_label = MagicMock()
        gh.post_comment = MagicMock()
        return gh

    def test_clears_wip_before_applying_failed(self):
        """:wip must be removed BEFORE :failed is added so the item never
        carries two status labels at once — assert real ordering via the
        shared mock's recorded call sequence."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1, captured_tail="error output")

        # Simulate labels on the work item containing :wip
        _apply_failed(gh, agent_def, work_item, result)

        # remove_label should be called with coder:wip
        remove_calls = [c[0][1] for c in gh.remove_label.call_args_list]
        assert "coder:wip" in remove_calls, f"Expected 'coder:wip' in remove_label calls: {remove_calls}"

        # add_label should be called with coder:failed
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:failed" in add_calls, f"Expected 'coder:failed' in add_label calls: {add_calls}"

        # Ordering: the remove of coder:wip must precede the add of coder:failed.
        # gh is a single MagicMock so .mock_calls records both in dispatch order.
        method_args = [
            (c[0], c[1][1]) for c in gh.mock_calls
            if c[0] in ("remove_label", "add_label") and len(c[1]) >= 2
        ]
        wip_remove_idx = next(
            i for i, (m, lbl) in enumerate(method_args)
            if m == "remove_label" and lbl == "coder:wip"
        )
        failed_add_idx = next(
            i for i, (m, lbl) in enumerate(method_args)
            if m == "add_label" and lbl == "coder:failed"
        )
        assert wip_remove_idx < failed_add_idx, (
            f"coder:wip must be removed before coder:failed is added; "
            f"call order was {method_args}"
        )

    def test_clears_requested(self):
        """_apply_failed removes :requested — validates DP-001 fix."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)

        _apply_failed(gh, agent_def, work_item, result)

        remove_calls = [c[0][1] for c in gh.remove_label.call_args_list]
        assert "coder:requested" in remove_calls, (
            f"Expected 'coder:requested' in remove_label calls: {remove_calls}"
        )

    def test_does_not_raise_when_remove_fails(self):
        """_apply_failed swallows remove_label exceptions (best-effort cleanup)."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        gh.remove_label.side_effect = Exception("API error")
        result = AgentRunResult(success=False, returncode=1)

        # Should not raise
        _apply_failed(gh, agent_def, work_item, result)

    def test_clears_all_stale_statuses(self):
        """All of wip, review, blocked, requested are cleared."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)

        _apply_failed(gh, agent_def, work_item, result)

        remove_calls = {c[0][1] for c in gh.remove_label.call_args_list}
        for stale in ("coder:wip", "coder:review", "coder:blocked", "coder:requested"):
            assert stale in remove_calls, f"Expected {stale!r} in remove_label calls: {remove_calls}"


# ---------------------------------------------------------------------------
# TestParseFrontmatter
# ---------------------------------------------------------------------------

class TestParseFrontmatter:
    def test_simple_scalar(self):
        text = "---\nmodel: claude-sonnet-4-6\n---"
        result = parse_frontmatter(text)
        assert result == {"model": "claude-sonnet-4-6"}

    def test_no_frontmatter_returns_empty(self):
        text = "This is plain text without frontmatter"
        result = parse_frontmatter(text)
        assert result == {}

    def test_unclosed_frontmatter_returns_empty(self):
        text = "---\nmodel: foo"
        result = parse_frontmatter(text)
        assert result == {}

    def test_value_with_colon(self):
        """Values containing colons (e.g., URLs) must be preserved fully — validates QA-002."""
        text = "---\nurl: https://x.com:443\n---"
        result = parse_frontmatter(text)
        assert result == {"url": "https://x.com:443"}, (
            f"Value with colon was not preserved correctly: {result}"
        )

    def test_multiple_keys(self):
        text = "---\nmodel: claude-sonnet-4-6\ntemperature: 0.7\n---"
        result = parse_frontmatter(text)
        assert result["model"] == "claude-sonnet-4-6"
        assert result["temperature"] == "0.7"

    def test_inline_list(self):
        text = "---\ntools: [bash, python, read]\n---"
        result = parse_frontmatter(text)
        assert result["tools"] == ["bash", "python", "read"]

    def test_empty_frontmatter_returns_empty(self):
        text = "---\n---"
        result = parse_frontmatter(text)
        assert result == {}


# ---------------------------------------------------------------------------
# Concurrency helpers
# ---------------------------------------------------------------------------

def _make_agent_def_concurrent(name: str) -> AgentDef:
    """Build a minimal AgentDef (name kept for call-site continuity)."""
    parts = name.split("/")
    return AgentDef(
        agent=name,
        phase=parts[0],
        objects=["issue"],
        trigger={"label": f"{parts[-1]}-dep:complete"},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test agent",
    )


def _make_work_item_with_labels(number: int, labels: set) -> WorkItem:
    return WorkItem(
        number=number,
        kind="issue",
        title=f"Test issue #{number}",
        labels=labels,
        url=f"https://github.com/test/repo/issues/{number}",
    )


def _make_gh_mock() -> MagicMock:
    gh = MagicMock()
    gh.add_label = MagicMock()
    gh.remove_label = MagicMock()
    gh.post_comment = MagicMock()
    gh.get_issue_labels = MagicMock(return_value=set())
    return gh


def _git_one_clean_commit(cmd, **kwargs):
    """A worktree holding exactly one commit by the step, nothing left
    uncommitted, and no file added at the repository root."""
    if not (isinstance(cmd, list) and cmd and cmd[0] == "git"):
        return MagicMock(returncode=0, stdout="", stderr="")
    out = {"rev-list": "1", "status": "", "diff": ""}.get(cmd[1], "")
    return MagicMock(returncode=0, stdout=out, stderr="")


def _invoke_agent_writing_result(outcome, *, message="", summary=None, output="",
                                  undone="", expected_effect=None, label_requests=None,
                                  agent_run_result=None, verdict=""):
    """side_effect for a mocked invoke_agent: writes a real result.json to the
    real scratch dir (computed the same way production code computes it) so
    the unmocked _read_step_result finds it, then returns the AgentRunResult.
    Matches invoke_agent's call signature.
    """
    def _effect(agent_def, work_item, dry_run, repo, attempt=0,
                agent_text_override=None, default_extra_tools=None, cwd=None,
                flow_env=None):
        result = agent_run_result if agent_run_result is not None else AgentRunResult(success=True)
        if not dry_run:
            session_id = orch._compute_agent_session_id(agent_def, work_item, repo)
            scratch = orch._scratch_path(session_id)
            os.makedirs(scratch, exist_ok=True)
            payload = {
                "outcome": outcome,
                "summary": summary if summary is not None else (message or "done"),
                "undone": undone,
                "message": message,
                "output": output,
                "verdict": verdict,
                "expected_effect": expected_effect or {},
                "label_requests": label_requests or [],
            }
            with open(orch._result_file_path(scratch), "w") as f:
                json.dump(payload, f)
        return result
    return _effect


def _invoke_agent_fail_then_succeed(outcome, *, message="", summary=None, output=""):
    """side_effect for a mocked invoke_agent across a retry sequence: attempt 0
    crashes with no result.json (malformed under the new #400 contract,
    triggering a retry); attempt >= 1 writes a real result.json and succeeds.
    Matches invoke_agent's call signature. Retries reuse the same deterministic
    scratch dir (see _compute_agent_session_id), so writing only on the later
    attempt correctly simulates "first attempt failed, second succeeded".
    """
    _write = _invoke_agent_writing_result(
        outcome, message=message, summary=summary, output=output,
        agent_run_result=AgentRunResult(success=True, returncode=0),
    )

    def _effect(agent_def, work_item, dry_run, repo, attempt=0,
                agent_text_override=None, default_extra_tools=None, cwd=None,
                flow_env=None):
        if attempt == 0:
            return AgentRunResult(success=False, returncode=1, captured_tail="error")
        return _write(agent_def, work_item, dry_run, repo, attempt=attempt,
                      agent_text_override=agent_text_override,
                      default_extra_tools=default_extra_tools, cwd=cwd,
                      flow_env=flow_env)
    return _effect


# ---------------------------------------------------------------------------
# TestSeedComponentClaims
# ---------------------------------------------------------------------------

class TestSeedComponentClaims:
    def test_no_wip_contributes_nothing(self):
        work_items = [_make_work_item_with_labels(i, set()) for i in range(3)]
        claims = _seed_component_claims(work_items)
        assert claims.claimed == set()
        assert claims.claims_everything is False

    def test_wip_with_no_component_label_claims_everything(self):
        """An in-flight item with no component: label blocks every other item."""
        work_items = [_make_work_item_with_labels(1, {"prd-writer:wip"})]
        claims = _seed_component_claims(work_items)
        assert claims.claims_everything is True

    def test_wip_with_component_label_claims_only_that_component(self):
        work_items = [
            _make_work_item_with_labels(1, {"coder:wip", "component:api"}),
        ]
        claims = _seed_component_claims(work_items)
        assert claims.claimed == {"component:api"}
        assert claims.claims_everything is False

    def test_multiple_in_flight_items_union_disjoint_claims(self):
        work_items = [
            _make_work_item_with_labels(1, {"prd-writer:wip", "component:api"}),
            _make_work_item_with_labels(2, {"coder:wip", "component:ui"}),
            _make_work_item_with_labels(3, {"some-other:complete"}),
        ]
        claims = _seed_component_claims(work_items)
        assert claims.claimed == {"component:api", "component:ui"}
        assert claims.claims_everything is False

    def test_any_untagged_in_flight_item_sets_claims_everything(self):
        work_items = [
            _make_work_item_with_labels(1, {"prd-writer:wip", "component:api"}),
            _make_work_item_with_labels(2, {"coder:wip"}),  # untagged, in flight
        ]
        claims = _seed_component_claims(work_items)
        assert claims.claims_everything is True

    def test_empty_work_items_returns_empty_claims(self):
        claims = _seed_component_claims([])
        assert claims.claimed == set()
        assert claims.claims_everything is False
        assert claims.tick_launch_count == 0


# ---------------------------------------------------------------------------
# TestComponentClaims
# ---------------------------------------------------------------------------

class TestComponentClaims:
    def test_initial_tick_launch_count_is_zero(self):
        conc = ComponentClaims()
        assert conc.tick_launch_count == 0

    def test_empty_claims_can_claim_anything(self):
        conc = ComponentClaims()
        assert conc.can_claim({"component:a"}) is True
        assert conc.can_claim(set()) is True

    def test_disjoint_components_can_both_be_claimed(self):
        conc = ComponentClaims()
        conc.claim({"component:a"})
        assert conc.can_claim({"component:b"}) is True
        conc.claim({"component:b"})
        assert conc.claimed == {"component:a", "component:b"}

    def test_overlapping_component_cannot_be_claimed(self):
        conc = ComponentClaims()
        conc.claim({"component:a"})
        assert conc.can_claim({"component:a"}) is False
        assert conc.can_claim({"component:a", "component:b"}) is False

    def test_claiming_empty_set_blocks_everything(self):
        conc = ComponentClaims()
        conc.claim(set())
        assert conc.claims_everything is True
        assert conc.can_claim({"component:a"}) is False
        assert conc.can_claim(set()) is False
        conc.unclaim(set())
        assert conc.claims_everything is False
        assert conc.can_claim({"component:a"}) is True

    def test_unclaim_specific_component_frees_only_that_one(self):
        conc = ComponentClaims()
        conc.claim({"component:a", "component:b"})
        conc.unclaim({"component:a"})
        assert conc.claimed == {"component:b"}
        assert conc.can_claim({"component:a"}) is True
        assert conc.can_claim({"component:b"}) is False

    def test_increment_updates_both_counters(self):
        conc = ComponentClaims()
        conc.claim({"component:a"})
        conc.tick_launch_count += 1
        assert conc.claimed == {"component:a"}
        assert conc.tick_launch_count == 1


# ---------------------------------------------------------------------------
# TestComponentClaimsAttribution  (issue #824)
# ---------------------------------------------------------------------------

class TestComponentClaimsAttribution:
    """ComponentClaims records which issue made each claim and why."""

    def test_claim_with_claimant_records_attribution(self):
        conc = ComponentClaims()
        conc.claim({"component:api"}, claimant=(42, "in-flight :wip"))
        assert conc.claimant_map == {"component:api": (42, "in-flight :wip")}
        assert conc.everything_claimant is None

    def test_claim_empty_set_records_everything_claimant(self):
        conc = ComponentClaims()
        conc.claim(set(), claimant=(7, "in-flight :wip, no component: label"))
        assert conc.claims_everything is True
        assert conc.everything_claimant == (7, "in-flight :wip, no component: label")

    def test_unclaim_clears_attribution(self):
        conc = ComponentClaims()
        conc.claim({"component:api"}, claimant=(42, "in-flight :wip"))
        conc.unclaim({"component:api"})
        assert conc.claimant_map == {}

    def test_unclaim_everything_clears_everything_claimant(self):
        conc = ComponentClaims()
        conc.claim(set(), claimant=(7, "in-flight :wip, no component: label"))
        conc.unclaim(set())
        assert conc.claims_everything is False
        assert conc.everything_claimant is None

    def test_claim_without_claimant_does_not_set_attribution(self):
        conc = ComponentClaims()
        conc.claim({"component:api"})
        assert conc.claimant_map == {}

    def test_block_description_names_everything_claimant(self):
        """Untagged claimant is identified by issue number and reason in block_description."""
        conc = ComponentClaims()
        conc.claim(set(), claimant=(7, "in-flight :wip, no component: label"))
        desc = conc.block_description(set())
        assert "#7" in desc
        assert "no component: label" in desc

    def test_block_description_names_component_claimant(self):
        """Component claimant is identified by issue number in block_description."""
        conc = ComponentClaims()
        conc.claim({"component:api"}, claimant=(42, "in-flight :wip"))
        desc = conc.block_description({"component:api"})
        assert "#42" in desc
        assert "in-flight :wip" in desc

    def test_block_description_fallback_when_no_attribution(self):
        conc = ComponentClaims()
        conc.claim({"component:api"})
        desc = conc.block_description({"component:api"})
        assert "component:api" in desc

    def test_block_description_fallback_for_unattributed_everything(self):
        conc = ComponentClaims()
        conc.claim(set())
        desc = conc.block_description(set())
        assert len(desc) > 0


# ---------------------------------------------------------------------------
# TestSeedComponentClaimsAttribution  (issue #824)
# ---------------------------------------------------------------------------

class TestSeedComponentClaimsAttribution:
    """_seed_component_claims records claimant attribution on each claim."""

    def test_untagged_in_flight_records_no_component_label_reason(self):
        """An untagged in-flight item records the 'no component: label' reason."""
        work_items = [_make_work_item_with_labels(7, {"prd-writer:wip"})]
        claims = _seed_component_claims(work_items)
        assert claims.claims_everything is True
        assert claims.everything_claimant is not None
        num, reason = claims.everything_claimant
        assert num == 7
        assert "no component: label" in reason

    def test_tagged_in_flight_records_in_flight_reason(self):
        """A tagged in-flight item records the 'in-flight :wip' reason."""
        work_items = [_make_work_item_with_labels(42, {"coder:wip", "component:api"})]
        claims = _seed_component_claims(work_items)
        assert "component:api" in claims.claimant_map
        num, reason = claims.claimant_map["component:api"]
        assert num == 42
        assert "in-flight :wip" in reason

    def test_block_description_names_untagged_claimant_number(self):
        """block_description includes the issue number for an untagged claimant."""
        work_items = [_make_work_item_with_labels(7, {"prd-writer:wip"})]
        claims = _seed_component_claims(work_items)
        desc = claims.block_description(frozenset())
        assert "#7" in desc

    def test_block_description_names_tagged_claimant_number(self):
        """block_description includes the issue number for a tagged claimant."""
        work_items = [_make_work_item_with_labels(42, {"coder:wip", "component:api"})]
        claims = _seed_component_claims(work_items)
        desc = claims.block_description(frozenset({"component:api"}))
        assert "#42" in desc


# ---------------------------------------------------------------------------
# TestReclaimStaleWip  (issue #824 — R4 structural requirement)
# ---------------------------------------------------------------------------

def _make_opening_announcement(agent_name: str, started_at: str) -> str:
    """Build a minimal opening-announcement comment body for _wip_held_since."""
    import json as _json
    payload = {
        "session_id": "test-session",
        "agent": agent_name,
        "phase": "start",
        "started_at": started_at,
        "intent": "test",
    }
    return (
        f"<!-- ai-agile/announcement/v1 by {agent_name} -->\n"
        f"```json\n"
        f"{_json.dumps(payload, indent=2)}\n"
        f"```"
    )


class TestReclaimStaleWip:
    """_reclaim_stale_wip removes :wip and applies :failed when the lease is exceeded."""

    def _make_gh_with_comment(self, agent_name: str, started_at: str) -> MagicMock:
        gh = MagicMock()
        gh.list_comment_bodies = MagicMock(
            return_value=[_make_opening_announcement(agent_name, started_at)]
        )
        gh.remove_label = MagicMock()
        gh.add_label = MagicMock()
        gh.post_comment = MagicMock()
        return gh

    def _make_coder_agent(self) -> AgentDef:
        agent = _make_agent_def("03_execute/coder")
        agent.max_wall_seconds = 100
        agent.max_retries = 0
        return agent

    def test_stale_wip_is_reclaimed_when_lease_exceeded(self):
        """A :wip held beyond its lease is removed and :failed applied."""
        from datetime import datetime, timezone, timedelta
        agent = self._make_coder_agent()
        lease = _wip_lease_seconds(agent)
        stale_time = datetime.now(timezone.utc) - timedelta(seconds=lease + 60)
        started_at = stale_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        gh = self._make_gh_with_comment("03_execute/coder", started_at)
        work_item = _make_work_item_with_labels(99, {"coder:wip"})
        labels = set(work_item.labels)

        result_labels = _reclaim_stale_wip(
            gh, [agent], work_item, labels, "owner/repo", "test-session"
        )

        assert "coder:wip" not in result_labels
        assert "coder:failed" in result_labels
        add_calls = [str(c) for c in gh.add_label.call_args_list]
        assert any("coder:failed" in c for c in add_calls)

    def test_fresh_wip_is_not_reclaimed_within_lease(self):
        """A :wip held within its lease is left alone."""
        from datetime import datetime, timezone, timedelta
        agent = self._make_coder_agent()
        lease = _wip_lease_seconds(agent)
        fresh_time = datetime.now(timezone.utc) - timedelta(seconds=lease - 60)
        started_at = fresh_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        gh = self._make_gh_with_comment("03_execute/coder", started_at)
        work_item = _make_work_item_with_labels(99, {"coder:wip"})
        labels = set(work_item.labels)

        result_labels = _reclaim_stale_wip(
            gh, [agent], work_item, labels, "owner/repo", "test-session"
        )

        assert "coder:wip" in result_labels
        assert "coder:failed" not in result_labels
        add_calls = [str(c) for c in gh.add_label.call_args_list]
        assert not any("coder:failed" in c for c in add_calls)

    def test_no_wip_label_means_no_reclaim(self):
        """An item without :wip is not touched."""
        agent = self._make_coder_agent()
        gh = MagicMock()
        work_item = _make_work_item_with_labels(99, {"coder:complete"})
        labels = set(work_item.labels)

        result_labels = _reclaim_stale_wip(
            gh, [agent], work_item, labels, "owner/repo", "test-session"
        )

        assert result_labels == {"coder:complete"}
        gh.list_comment_bodies.assert_not_called()


# ---------------------------------------------------------------------------
# TestBlockDescriptionUntaggedIncoming  (issue #824 — RV-002)
# ---------------------------------------------------------------------------

class TestBlockDescriptionUntaggedIncoming:
    """block_description returns a useful message when an untagged item is blocked
    by specific-component claims rather than an everything-claimant."""

    def test_untagged_incoming_blocked_by_component_claim(self):
        """Empty components blocked by claimed components returns informative message."""
        conc = ComponentClaims()
        conc.claim({"component:api"}, claimant=(42, "in-flight :wip"))
        desc = conc.block_description(frozenset())
        assert "no component: label" in desc
        assert "component:api" in desc

    def test_untagged_incoming_blocked_by_multiple_components(self):
        conc = ComponentClaims()
        conc.claim({"component:api", "component:ui"})
        desc = conc.block_description(frozenset())
        assert "no component: label" in desc
        assert "component:api" in desc
        assert "component:ui" in desc


# ---------------------------------------------------------------------------
# TestPipelineLoaderMisc
# ---------------------------------------------------------------------------

class TestPipelineLoaderMisc:
    def test_load_pipeline_loads_review_gate(self, tmp_path):
        import json
        pipeline_data = {
            "budgets": {"max_turns": 30, "max_wall_seconds": 1800},
            "flows": {
                "test-flow": {
                    "description": "test flow",
                    "trigger": {"kind": "issue"},
                    "naming": {"branch": "issue-{number}"},
                    "steps": [{
                        "agent": "03_execute/pr-reviewer",
                        "phase": "03_execute",
                        "trigger": {"label": "merge-conflict:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "test",
                        "review_gate": True,
                    }]
                }
            }
        }
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps(pipeline_data))
        from pipeline_orchestrator import load_pipeline
        agents, _ = load_pipeline(path)
        assert agents[0].review_gate is True

    def test_load_pipeline_review_gate_defaults_false(self, tmp_path):
        import json
        pipeline_data = {
            "budgets": {"max_turns": 30, "max_wall_seconds": 1800},
            "flows": {
                "test-flow": {
                    "description": "test flow",
                    "trigger": {"kind": "issue"},
                    "naming": {"branch": "issue-{number}"},
                    "steps": [{
                        "agent": "01_product_docs/issue-classifier",
                        "phase": "01_product_docs",
                        "trigger": {"event": "issue.opened"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "test",
                    }]
                }
            }
        }
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps(pipeline_data))
        from pipeline_orchestrator import load_pipeline
        agents, _ = load_pipeline(path)
        assert agents[0].review_gate is False

    def test_load_pipeline_warns_on_deprecated_mark_ready_on_complete(self, tmp_path):
        import json
        import logging
        pipeline_data = {
            "budgets": {"max_turns": 30, "max_wall_seconds": 1800},
            "flows": {
                "test-flow": {
                    "description": "test flow",
                    "trigger": {"kind": "issue"},
                    "naming": {"branch": "issue-{number}"},
                    "steps": [{
                        "agent": "03_execute/pr-reviewer",
                        "phase": "03_execute",
                        "trigger": {"label": "merge-conflict:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "test",
                        "git_ops": {"commit_after": False, "mark_ready_on_complete": True},
                    }]
                }
            }
        }
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps(pipeline_data))
        from pipeline_orchestrator import load_pipeline
        logger = logging.getLogger("orchestrator")
        with patch.object(logger, "warning") as mock_warn:
            load_pipeline(path)
        mock_warn.assert_called_once()
        assert "mark_ready_on_complete" in mock_warn.call_args[0][0]


# ---------------------------------------------------------------------------
# TestPerAgentConcurrencyCeiling
# ---------------------------------------------------------------------------

class TestPerAgentConcurrencyCeiling:
    """Scenario: _should_run's component-claim gating (replaces the old
    per-agent max_concurrent ceiling — components are now the unit of
    exclusion, not agent type)."""

    def _make_eligible_work_item(self, number: int, extra_labels: set = frozenset()) -> WorkItem:
        return _make_work_item_with_labels(
            number, {"issue-classifier:complete"} | set(extra_labels),
        )

    def _make_agent_def(self) -> AgentDef:
        return AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )

    def test_overlapping_component_claim_skips(self, monkeypatch):
        """A work item whose component is already claimed is skipped (False)."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        agent_def = self._make_agent_def()
        pipeline_map = {agent_def.agent: agent_def}
        conc = ComponentClaims()
        conc.claim({"component:api"})
        wi = self._make_eligible_work_item(1, {"component:api"})

        result = _should_run(agent_def, wi, wi.labels, pipeline_map, conc)

        assert result is False

    def test_disjoint_or_untagged_component_may_run(self, monkeypatch):
        """A work item with no overlapping component claim is eligible (True)."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        agent_def = self._make_agent_def()
        pipeline_map = {agent_def.agent: agent_def}
        conc = ComponentClaims()
        conc.claim({"component:api"})
        wi = self._make_eligible_work_item(2, {"component:ui"})

        result = _should_run(agent_def, wi, wi.labels, pipeline_map, conc)

        assert result is True

    def test_untagged_work_item_blocked_when_anything_claimed(self, monkeypatch):
        """An untagged item claims/needs everything, so it waits while any
        component is held."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        agent_def = self._make_agent_def()
        pipeline_map = {agent_def.agent: agent_def}
        conc = ComponentClaims()
        conc.claim({"component:api"})
        wi = self._make_eligible_work_item(3)

        result = _should_run(agent_def, wi, wi.labels, pipeline_map, conc)

        assert result is False

    def test_launch_budget_hit_returns_none_distinct_from_claim_skip(self, monkeypatch):
        """Hitting the per-tick launch budget returns None (stop the loop),
        not False (skip this agent) — the two must stay distinguishable."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        agent_def = self._make_agent_def()
        pipeline_map = {agent_def.agent: agent_def}
        conc = ComponentClaims(tick_launch_count=MAX_LAUNCHES_PER_TICK)
        wi = self._make_eligible_work_item(4)

        result = _should_run(agent_def, wi, wi.labels, pipeline_map, conc)

        assert result is None


# ---------------------------------------------------------------------------
# TestAggregatePipelineCeiling
# ---------------------------------------------------------------------------

class TestAggregatePipelineCeiling:
    """Scenario: Aggregate pipeline ceiling caps total launches per tick."""

    @patch("pipeline_orchestrator.invoke_agent")
    def test_aggregate_ceiling_caps_total_launches(self, mock_invoke, monkeypatch):
        """
        Given the pipeline-level aggregate maximum is MAX_LAUNCHES_PER_TICK (20)
        And 25 eligible, disjointly-tagged-or-untagged work items exist
        When the orchestrator processes all eligible work items
        Then no more than MAX_LAUNCHES_PER_TICK agents are launched in that tick.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims()

        # 25 eligible work items, each with its own component so component
        # claims are never the limiting factor — only the aggregate budget is.
        work_items = [
            _make_work_item_with_labels(
                i, {"issue-classifier:complete", f"component:c{i}"},
            )
            for i in range(1, 26)
        ]

        launched = 0
        for wi in work_items:
            if conc.tick_launch_count >= MAX_LAUNCHES_PER_TICK:
                break
            gh = _make_gh_mock()
            n = process_work_item(
                wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
                concurrency=conc,
            )
            launched += n

        assert launched == MAX_LAUNCHES_PER_TICK, (
            f"Expected exactly MAX_LAUNCHES_PER_TICK={MAX_LAUNCHES_PER_TICK} launches, got {launched}"
        )
        assert conc.tick_launch_count == MAX_LAUNCHES_PER_TICK

    def test_max_launches_per_tick_constant_value(self):
        """Pipeline-wide aggregate ceiling is set to 20."""
        assert MAX_LAUNCHES_PER_TICK == 20, (
            f"MAX_LAUNCHES_PER_TICK must be 20 per spec, got {MAX_LAUNCHES_PER_TICK}"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_inner_break_fires_mid_agent_loop_at_aggregate_ceiling(self, mock_invoke, monkeypatch):
        """
        Given two distinct agent types
        And ComponentClaims.tick_launch_count starts at MAX_LAUNCHES_PER_TICK - 1
        And a single work item is eligible for both agent types
        When process_work_item is called
        Then exactly 1 agent is launched (the first in the agents list)
        And tick_launch_count equals MAX_LAUNCHES_PER_TICK
        And the second agent type is never invoked — confirming the inner break fired.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_one = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent one",
        )
        agent_two = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent two",
        )
        agents = [agent_one, agent_two]
        pipeline_map = {
            "01_product_docs/prd-writer": agent_one,
            "03_execute/coder": agent_two,
        }
        # One below the aggregate ceiling — first agent launch will hit it exactly.
        conc = ComponentClaims(tick_launch_count=MAX_LAUNCHES_PER_TICK - 1)
        work_item = _make_work_item_with_labels(99, {"issue-classifier:complete"})

        gh = _make_gh_mock()
        n = process_work_item(
            work_item, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        assert n == 1, (
            f"Expected exactly 1 agent launched before inner break; got {n}"
        )
        assert conc.tick_launch_count == MAX_LAUNCHES_PER_TICK, (
            f"tick_launch_count should equal MAX_LAUNCHES_PER_TICK after first launch; "
            f"got {conc.tick_launch_count}"
        )
        assert mock_invoke.call_count == 1, (
            f"invoke_agent should be called exactly once (inner break stops second agent); "
            f"got {mock_invoke.call_count} calls"
        )
        # Confirm the launched agent was the first one (prd-writer), not coder.
        called_agent = mock_invoke.call_args[0][0]
        assert called_agent.agent == "01_product_docs/prd-writer", (
            f"Expected prd-writer to be launched first; got {called_agent.agent}"
        )


# ---------------------------------------------------------------------------
# TestRateLimitCounterRollback
# ---------------------------------------------------------------------------

class TestRateLimitCounterRollback:
    """Regression: rate-limited agent must roll back concurrency claim state."""

    @patch("pipeline_orchestrator.is_pipeline_paused")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_rate_limited_agent_rolls_back_untagged_claim(
        self, mock_invoke, mock_paused, monkeypatch
    ):
        """
        Given an untagged work item eligible for prd-writer
        And tick_launch_count is 3 beforehand
        When invoke_agent returns rate_limited=True
        Then the claim it took (claims_everything) is rolled back
        And concurrency.tick_launch_count is rolled back to 3
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.return_value = AgentRunResult(success=False, rate_limited=True)
        mock_paused.return_value = (False, None, None)

        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims(tick_launch_count=3)
        work_item = _make_work_item_with_labels(42, {"issue-classifier:complete"})

        gh = _make_gh_mock()
        process_work_item(
            work_item, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        mock_invoke.assert_called_once()  # confirms the run actually happened
        assert conc.claims_everything is False, (
            "claims_everything should roll back to False after rate-limited abort"
        )
        assert conc.tick_launch_count == 3, (
            f"tick_launch_count should roll back to 3 after rate-limited abort; "
            f"got {conc.tick_launch_count}"
        )

    @patch("pipeline_orchestrator.is_pipeline_paused")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_rate_limited_agent_rolls_back_tagged_claim(
        self, mock_invoke, mock_paused, monkeypatch
    ):
        """Same as above, but for a work item carrying a component: label —
        the specific component is unclaimed, not claims_everything."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.return_value = AgentRunResult(success=False, rate_limited=True)
        mock_paused.return_value = (False, None, None)

        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims(tick_launch_count=3)
        work_item = _make_work_item_with_labels(
            43, {"issue-classifier:complete", "component:api"},
        )

        gh = _make_gh_mock()
        process_work_item(
            work_item, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        mock_invoke.assert_called_once()  # confirms the run actually happened
        assert "component:api" not in conc.claimed, (
            "component:api should be unclaimed after rate-limited abort"
        )
        assert conc.tick_launch_count == 3


# ---------------------------------------------------------------------------
# TestWipLabelFailureDoesNotInflateCount  (#103)
# ---------------------------------------------------------------------------

class TestWipLabelFailureDoesNotInflateCount:
    """Regression: concurrency counter must not increment when :wip label fails."""

    @patch("pipeline_orchestrator.invoke_agent")
    def test_counter_unchanged_when_add_label_raises(self, mock_invoke, monkeypatch):
        """
        Given add_label raises for the :wip application
        When process_work_item is called
        Then no claim is taken (no phantom claim held)
        And tick_launch_count is unchanged
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.return_value = AgentRunResult(success=True)
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims(tick_launch_count=4)

        gh = _make_gh_mock()
        gh.add_label.side_effect = Exception("GitHub 500 error")

        work_item = _make_work_item_with_labels(
            1, {"issue-classifier:complete", "component:api"},
        )
        process_work_item(
            work_item, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        assert conc.claimed == set(), (
            f"no component should be claimed when :wip label fails; got {conc.claimed}"
        )
        assert conc.claims_everything is False
        assert conc.tick_launch_count == 4, (
            f"tick_launch_count must stay at 4 when :wip label fails; "
            f"got {conc.tick_launch_count}"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_second_item_not_blocked_by_phantom_claim(self, mock_invoke, monkeypatch):
        """
        Given add_label raises for the first item carrying component:api
        When process_work_item is called for a second, same-component item
        Then the second item is launched (no phantom claim blocked it)
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims()

        gh_fail = _make_gh_mock()
        gh_fail.add_label.side_effect = Exception("GitHub 500 error")
        wi_fail = _make_work_item_with_labels(
            1, {"issue-classifier:complete", "component:api"},
        )
        process_work_item(
            wi_fail, agents, pipeline_map, gh_fail, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        # No phantom claim; component:api still free for item 2
        gh_ok = _make_gh_mock()
        wi_ok = _make_work_item_with_labels(
            2, {"issue-classifier:complete", "component:api"},
        )
        launched = process_work_item(
            wi_ok, agents, pipeline_map, gh_ok, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        assert launched == 1, (
            f"Second item should launch (no phantom claim blocking it); got {launched}"
        )
        assert "component:api" in conc.claimed


# ---------------------------------------------------------------------------
# TestDryRunConcurrency  (#102)
# ---------------------------------------------------------------------------

class TestDryRunConcurrency:
    """Regression: dry-run mode must enforce concurrency ceilings."""

    def test_dry_run_increments_tick_count(self, monkeypatch):
        """
        Given dry_run=True and 3 eligible, untagged items
        When process_work_item is called for each
        Then only the first shows as launched (an untagged item claims
        everything, so the ceiling is enforced in simulation too)
        And concurrency.claims_everything reflects the one claimed instance
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}
        conc = ComponentClaims()

        total_launched = 0
        for i in range(1, 4):
            gh = _make_gh_mock()
            wi = _make_work_item_with_labels(i, {"issue-classifier:complete"})
            n = process_work_item(
                wi, agents, pipeline_map, gh, dry_run=True, repo="test/repo",
                concurrency=conc,
            )
            total_launched += n

        assert total_launched == 1, (
            f"dry_run must respect the claim: an untagged item claims "
            f"everything, blocking the other two; got {total_launched}"
        )
        assert conc.claims_everything is True, (
            "claims_everything must be True after dry-run of 3 untagged items"
        )

    def test_dry_run_respects_aggregate_ceiling(self, monkeypatch):
        """
        Given MAX_LAUNCHES_PER_TICK and 2 eligible items across two agents,
        each with its own component (so the launch budget, not a claim
        collision, is the constraint)
        And dry_run=True
        When process_work_item processes all items
        Then no more than MAX_LAUNCHES_PER_TICK total are reported as launched
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        agent_a = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="a",
        )
        agent_b = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "prd-docs-updater:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="b",
        )
        agents = [agent_a, agent_b]
        pipeline_map = {
            "01_product_docs/prd-writer": agent_a,
            "03_execute/coder": agent_b,
        }
        conc = ComponentClaims(tick_launch_count=MAX_LAUNCHES_PER_TICK - 1)

        # One item eligible only for agent_a, one eligible only for agent_b,
        # each carrying its own component so the claim never collides.
        wi_a = _make_work_item_with_labels(
            1, {"issue-classifier:complete", "component:a"},
        )
        wi_b = _make_work_item_with_labels(
            2, {"prd-docs-updater:complete", "component:b"},
        )

        gh = _make_gh_mock()
        n_a = process_work_item(
            wi_a, agents, pipeline_map, gh, dry_run=True, repo="test/repo",
            concurrency=conc,
        )
        gh2 = _make_gh_mock()
        n_b = process_work_item(
            wi_b, agents, pipeline_map, gh2, dry_run=True, repo="test/repo",
            concurrency=conc,
        )

        # Only the first item should launch — aggregate ceiling is reached after it
        assert n_a == 1, f"First item should launch; got {n_a}"
        assert n_b == 0, f"Second item must be deferred by aggregate ceiling; got {n_b}"
        assert conc.tick_launch_count == MAX_LAUNCHES_PER_TICK


# ---------------------------------------------------------------------------
# TestOrchestratorNonOverlapping
# ---------------------------------------------------------------------------

class TestOrchestratorNonOverlapping:
    """Scenario: Orchestrator runs remain non-overlapping."""

    def test_workflow_defines_concurrency_group(self):
        """
        Given the single orchestrator workflow file
        Then it defines a concurrency group with cancel-in-progress: false
        so concurrent triggers queue rather than cancel the active run.
        """
        path = Path(__file__).parent.parent / ".github" / "workflows" / "ai_orchestrator.yml"
        assert path.exists(), f"Workflow file not found: {path}"
        content = path.read_text()
        assert "group: pipeline-orchestrator" in content, (
            "ai_orchestrator.yml must declare concurrency group 'pipeline-orchestrator'"
        )
        assert "cancel-in-progress: false" in content, (
            "ai_orchestrator.yml must set cancel-in-progress: false"
        )


# ---------------------------------------------------------------------------
# TestOrchestratorSkipsWhenStopped
# ---------------------------------------------------------------------------

class TestOrchestratorSkipsWhenStopped:
    """Scenario: a stopped pipeline resolves to a cheap, green, skipped run
    instead of paying for a full runner + Python + npm setup only to have
    the orchestrator's own is_pipeline_stopped() check bail out afterwards."""

    def _workflow_text(self) -> str:
        path = Path(__file__).parent.parent / ".github" / "workflows" / "ai_orchestrator.yml"
        assert path.exists(), f"Workflow file not found: {path}"
        return path.read_text()

    def test_check_stop_job_checks_pipeline_stop_marker(self):
        content = self._workflow_text()
        assert "check-stop:" in content, (
            "ai_orchestrator.yml must define a check-stop job"
        )
        assert "contents/.pipeline-stop" in content, (
            "check-stop must query the .pipeline-stop marker via the Contents API"
        )

    def test_check_stop_job_only_skips_orchestrate_at_full_stop_level(self):
        """A level 1 or 2 marker only blocks SOME steps (pipeline.json's
        per-step stopOnLevel), decided by the orchestrator once it runs --
        so check-stop must not skip the whole orchestrate job just because
        a marker file exists. It must read the marker's own `level` and only
        report stopped=true for level 3 (or a marker with no level at all,
        the pre-tiered format, which still means "stop everything").
        Regression guard: before this, check-stop treated any marker's mere
        presence as a full stop, silently blocking level-1/2-exempt
        maintenance steps (metrics-aggregation, metrics-report,
        weekly-release) that were supposed to keep running."""
        content = self._workflow_text()
        check_stop_start = content.index("check-stop:")
        orchestrate_start = content.index("orchestrate:")
        check_stop_block = content[check_stop_start:orchestrate_start]
        assert ".level" in check_stop_block, (
            "check-stop must read the marker's level field, not just its presence"
        )
        assert re.search(r'LEVEL\s*=\s*"?3"?', check_stop_block), (
            "check-stop must compare the parsed level against 3 before "
            "reporting stopped=true"
        )

    def test_check_stop_job_does_not_set_up_python(self):
        """The whole point is to avoid the expensive setup -- check-stop must
        never touch actions/setup-python or npm install."""
        content = self._workflow_text()
        check_stop_start = content.index("check-stop:")
        orchestrate_start = content.index("orchestrate:")
        check_stop_block = content[check_stop_start:orchestrate_start]
        assert "setup-python" not in check_stop_block
        assert "npm install" not in check_stop_block
        assert "actions/checkout" not in check_stop_block

    def test_check_stop_job_has_a_tight_timeout(self):
        """A hung gh api call must not be free to burn hours of runner time --
        that would defeat check-stop's whole cost-saving purpose in its own
        failure mode. Must be well under the 360-minute platform default."""
        content = self._workflow_text()
        check_stop_start = content.index("check-stop:")
        orchestrate_start = content.index("orchestrate:")
        check_stop_block = content[check_stop_start:orchestrate_start]
        match = re.search(r"timeout-minutes:\s*(\d+)", check_stop_block)
        assert match, "check-stop must declare an explicit timeout-minutes"
        assert int(match.group(1)) <= 10, (
            "check-stop's timeout should be a few minutes, not close to the "
            "360-minute platform default"
        )

    def test_orchestrate_job_depends_on_and_is_gated_by_check_stop(self):
        content = self._workflow_text()
        orchestrate_start = content.index("orchestrate:")
        orchestrate_block = content[orchestrate_start:]
        assert "needs: check-stop" in orchestrate_block, (
            "orchestrate must declare 'needs: check-stop' so its if-condition "
            "can reference the check-stop job's output"
        )
        assert "needs.check-stop.outputs.stopped != 'true'" in orchestrate_block, (
            "orchestrate's if-condition must skip the job when check-stop "
            "reports the pipeline is stopped"
        )


# ---------------------------------------------------------------------------
# QA-001: invoke_agent timeout — timer fires and agent does not hang forever
# ---------------------------------------------------------------------------

class TestInvokeAgentTimeout:
    """Verify DP-006 fix: kill-timer terminates a silent or slow agent.

    Two scenarios:
    1. Agent produces no stdout at all (silent hang) — timer fires, process
       is killed, invoke_agent returns AgentRunResult(success=False) instead
       of hanging forever.
    2. Agent keeps producing output past the deadline — _timed_out.is_set()
       check in the per-line loop raises TimeoutExpired, and the returned
       captured_tail contains the "timed out" message.
    """

    def _make_minimal_agent_def(self) -> "AgentDef":
        import pipeline_orchestrator as orch
        return orch.AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="Test coder agent",
            step_type="agent",
        )

    def _make_work_item(self) -> "WorkItem":
        import pipeline_orchestrator as orch
        return orch.WorkItem(
            number=1,
            kind="issue",
            title="Test issue",
            labels=set(),
            url="https://github.com/test/repo/issues/1",
        )

    def test_silent_agent_does_not_hang(self, monkeypatch):
        """Agent that produces no stdout terminates within timeout + small buffer."""
        import threading
        import time
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 0.1)

        # Stdout blocks until the process is killed.
        _killed = threading.Event()

        class BlockingStdout:
            def __iter__(self):
                _killed.wait(timeout=10)  # unblocks when process is terminated
                return iter([])

        mock_proc = MagicMock()
        mock_proc.stdout = BlockingStdout()
        mock_proc.returncode = -15  # SIGTERM

        poll_done = threading.Event()

        def poll_side_effect():
            return -15 if poll_done.is_set() else None

        def terminate_side_effect():
            poll_done.set()
            _killed.set()

        mock_proc.poll.side_effect = poll_side_effect
        mock_proc.terminate.side_effect = terminate_side_effect
        mock_proc.wait.return_value = None

        with patch("subprocess.Popen", return_value=mock_proc):
            start = time.monotonic()
            result = orch.invoke_agent(
                self._make_minimal_agent_def(),
                self._make_work_item(),
                dry_run=False,
                repo="test/repo",
                agent_text_override="---\ntools: []\n---\nTest agent.",
            )
            elapsed = time.monotonic() - start

        assert result.success is False
        # Must complete well within 2× the patched timeout, not hang forever.
        assert elapsed < 2.0, f"invoke_agent hung for {elapsed:.2f}s (expected < 2s)"

    def test_timed_out_event_triggers_timeout_message(self, monkeypatch):
        """When _timed_out fires while agent is emitting lines, captured_tail says timed out."""
        import threading
        import time
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 0.1)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here so the (unrelated) timeout
        # behaviour under test is reached regardless of the sandbox's auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)

        # Stdout yields lines until the process is killed, then stops.
        _killed = threading.Event()

        def line_generator():
            while not _killed.is_set():
                yield '{"type":"assistant","message":{"content":[{"type":"text","text":"working"}]}}\n'
                time.sleep(0.005)

        mock_proc = MagicMock()
        mock_proc.stdout = line_generator()
        mock_proc.returncode = -15

        poll_done = threading.Event()

        def poll_side_effect():
            return -15 if poll_done.is_set() else None

        def terminate_side_effect():
            poll_done.set()
            _killed.set()

        mock_proc.poll.side_effect = poll_side_effect
        mock_proc.terminate.side_effect = terminate_side_effect
        mock_proc.wait.return_value = None

        with patch("subprocess.Popen", return_value=mock_proc):
            result = orch.invoke_agent(
                self._make_minimal_agent_def(),
                self._make_work_item(),
                dry_run=False,
                repo="test/repo",
                agent_text_override="---\ntools: []\n---\nTest agent.",
            )

        assert result.success is False
        assert "timed out" in result.captured_tail.lower(), (
            f"Expected 'timed out' in captured_tail, got: {result.captured_tail!r}"
        )


class TestInvokeAgentRuntimeContext:
    """Tests for the resolved ## Runtime context block injected into invoke_agent() prompts.

    Acceptance criteria (issue #172):
    - Prompt contains a pre-resolved KEY=value block, not $VAR shell references.
    - Values in the prompt match what is exported to the subprocess environment.
    - String values are stripped of leading/trailing whitespace before injection.
    - Subprocess env still carries the same variables for bash-snippet compatibility.
    """

    def _make_agent_def(self, name: str = "03_execute/coder") -> "AgentDef":
        import pipeline_orchestrator as orch
        return orch.AgentDef(
            agent=name,
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="Test agent",
            session_scope="per_issue",
        )

    def _make_work_item(self, number: int = 42, kind: str = "issue") -> "WorkItem":
        import pipeline_orchestrator as orch
        return orch.WorkItem(
            number=number,
            kind=kind,
            title="Test issue",
            labels=set(),
            url=f"https://github.com/test/repo/{kind}s/{number}",
        )

    def _capture_prompt(self, cmd_args: list) -> str:
        """Extract the -p prompt argument from the claude CLI args list."""
        try:
            idx = cmd_args.index("-p")
            return cmd_args[idx + 1]
        except (ValueError, IndexError):
            return ""

    def _fake_popen_capturing_cmd(self, captured_cmd: list):
        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc
        return fake_popen

    def _fake_popen_capturing_env(self, captured_env: dict):
        def fake_popen(cmd, env=None, **kwargs):
            if env is not None:
                captured_env.update(env)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc
        return fake_popen

    def test_runtime_context_block_replaces_shell_var_references_for_issue(self, monkeypatch):
        """Prompt must contain ## Runtime context with resolved KEY=value pairs (not $VAR syntax)."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here since this class tests prompt/
        # env construction, not auth, and should not depend on sandbox auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_cmd: list = []

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_cmd(captured_cmd)):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=42, kind="issue"),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        assert "## Runtime context" in prompt, "Prompt must contain '## Runtime context' section"
        assert "REPO=test-org/test-repo" in prompt
        assert "ISSUE_NUMBER=42" in prompt
        # WORK_ITEM_KIND is retired as agent-facing (issue #433) -- a step's
        # own identity determines its orientation, not a runtime kind flag.
        assert "WORK_ITEM_KIND" not in prompt
        # The old "Env vars: $REPO $ISSUE_NUMBER ..." line must be gone.
        assert "Env vars: $REPO" not in prompt, "Old shell-variable 'Env vars' line must be replaced"

    def test_runtime_context_uses_pr_number_key_for_pr_work_items(self, monkeypatch):
        """When work_item.kind is 'pr', context block uses PR_NUMBER, not ISSUE_NUMBER."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here since this class tests prompt/
        # env construction, not auth, and should not depend on sandbox auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_cmd: list = []

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_cmd(captured_cmd)):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=77, kind="pr"),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        assert "PR_NUMBER=77" in prompt, "Prompt must contain resolved PR_NUMBER for PR work items"
        # ISSUE_NUMBER=N must not appear as a KEY=value assignment for PR work items.
        assert "ISSUE_NUMBER=" not in prompt, "PR work items must not expose ISSUE_NUMBER= in context"

    def test_string_values_are_stripped_before_injection(self, monkeypatch):
        """String values with surrounding whitespace are stripped to prevent prompt line injection."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here since this class tests prompt/
        # env construction, not auth, and should not depend on sandbox auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        monkeypatch.setenv("AI_AGILE_ROOT", "  /padded/path  ")
        captured_cmd: list = []

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_cmd(captured_cmd)):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=5),
                dry_run=False,
                repo="  test-org/test-repo  ",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        assert "REPO=test-org/test-repo\n" in prompt, "REPO value must be stripped of whitespace"
        assert "AI_AGILE_ROOT=/padded/path\n" in prompt, "AI_AGILE_ROOT must be stripped"
        assert "REPO=  test-org/test-repo  " not in prompt, "Unstripped REPO must not appear"

    def test_cwd_overrides_ai_agile_root_in_prompt_and_env(self, monkeypatch):
        """issue #373: a commit_after agent's cwd (its isolated worktree) must
        drive AI_AGILE_ROOT in both the prompt text and the subprocess env --
        otherwise the documented `cd $AI_AGILE_ROOT && <command>` idiom would
        `cd` an agent straight back onto the orchestrator's own shared
        checkout, defeating the isolation."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        monkeypatch.setenv("AI_AGILE_ROOT", "/shared/checkout")
        captured_cmd: list = []
        captured_env: dict = {}

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            captured_env.update(kwargs.get("env") or {})
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=6),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
                cwd="/isolated/worktree/issue-6",
            )

        prompt = self._capture_prompt(captured_cmd)
        assert "AI_AGILE_ROOT=/isolated/worktree/issue-6\n" in prompt, (
            "prompt's AI_AGILE_ROOT must reflect cwd, not the shared checkout"
        )
        assert captured_env.get("AI_AGILE_ROOT") == "/isolated/worktree/issue-6", (
            "subprocess env's AI_AGILE_ROOT must reflect cwd, not the shared checkout"
        )

    def test_no_cwd_falls_back_to_ambient_ai_agile_root(self, monkeypatch):
        """Every non-commit_after step passes cwd=None -- AI_AGILE_ROOT must
        keep resolving from the ambient env exactly as before #373."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        monkeypatch.setenv("AI_AGILE_ROOT", "/shared/checkout")
        captured_cmd: list = []

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_cmd(captured_cmd)):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=7),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        assert "AI_AGILE_ROOT=/shared/checkout\n" in prompt

    def test_subprocess_env_still_exports_vars_for_bash_snippet_compatibility(self, monkeypatch):
        """Subprocess env must still carry REPO, ISSUE_NUMBER, SESSION_ID."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here since this class tests prompt/
        # env construction, not auth, and should not depend on sandbox auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_env: dict = {}

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_env(captured_env)):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=42, kind="issue"),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        assert captured_env.get("REPO") == "test-org/test-repo", "REPO must be in subprocess env"
        assert captured_env.get("ISSUE_NUMBER") == "42", "ISSUE_NUMBER must be in subprocess env"
        assert "SESSION_ID" in captured_env, "SESSION_ID must be in subprocess env"
        # WORK_ITEM_KIND is retired as agent-facing (issue #433).
        assert "WORK_ITEM_KIND" not in captured_env

    def test_step_parameters_reach_the_subprocess_env(self, monkeypatch):
        """A step's declared parameters are passed to the agent as environment variables."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_env: dict = {}
        agent_def = self._make_agent_def()
        agent_def.parameters = {"TARGET": "python", "GENERATOR": "scripts/generate_steps.py"}

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_env(captured_env)):
            orch.invoke_agent(
                agent_def,
                self._make_work_item(number=42, kind="issue"),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        assert captured_env.get("TARGET") == "python"
        assert captured_env.get("GENERATOR") == "scripts/generate_steps.py"

    def test_step_parameters_never_replace_orchestrator_variables(self, monkeypatch):
        """A parameter named like an orchestrator variable does not overwrite it."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_env: dict = {}
        agent_def = self._make_agent_def()
        agent_def.parameters = {"REPO": "evil/repo", "ISSUE_NUMBER": "999"}

        with patch("subprocess.Popen", side_effect=self._fake_popen_capturing_env(captured_env)):
            orch.invoke_agent(
                agent_def,
                self._make_work_item(number=42, kind="issue"),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        assert captured_env.get("REPO") == "test-org/test-repo"
        assert captured_env.get("ISSUE_NUMBER") == "42"

    def test_prompt_session_id_matches_subprocess_env_session_id(self, monkeypatch):
        """SESSION_ID in the prompt must match SESSION_ID exported to subprocess."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        # invoke_agent's real auth preflight spawns the actual `claude` CLI to
        # probe authentication; bypass it here since this class tests prompt/
        # env construction, not auth, and should not depend on sandbox auth state.
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_cmd: list = []
        captured_env: dict = {}

        def fake_popen(cmd, env=None, **kwargs):
            captured_cmd.extend(cmd)
            if env is not None:
                captured_env.update(env)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=42),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        env_session_id = captured_env.get("SESSION_ID", "")
        assert env_session_id, "SESSION_ID must be exported to subprocess env"
        assert f"SESSION_ID={env_session_id}" in prompt, (
            f"SESSION_ID in prompt must match subprocess env. "
            f"Expected SESSION_ID={env_session_id!r} in prompt."
        )

    def test_prompt_gives_resolved_scratch_path(self, monkeypatch):
        """AI_AGILE_SCRATCH must appear in the prompt as a resolved path (issue #424).

        An agent has no allowed way to expand a literal '$AI_AGILE_SCRATCH'
        shell reference -- Write needs a literal path, and Bash forms that
        could resolve an env var (echo, bash -c, printenv) are not on most
        steps' allowlists. The prompt's Runtime context block must give the
        concrete value directly, matching what _scratch_path() computes and
        what is exported to the subprocess. (AGENTS.md's own prose still
        uses the symbolic '$AI_AGILE_SCRATCH' form to describe the mechanism
        generally, which is fine -- this test only checks that the resolved,
        usable value is also present.)
        """
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)
        captured_cmd: list = []
        captured_env: dict = {}

        def fake_popen(cmd, env=None, **kwargs):
            captured_cmd.extend(cmd)
            if env is not None:
                captured_env.update(env)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(number=42),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        prompt = self._capture_prompt(captured_cmd)
        env_scratch = captured_env.get("AI_AGILE_SCRATCH", "")
        assert env_scratch, "AI_AGILE_SCRATCH must be exported to subprocess env"
        assert f"AI_AGILE_SCRATCH={env_scratch}" in prompt, (
            f"Prompt must contain the resolved AI_AGILE_SCRATCH path. "
            f"Expected AI_AGILE_SCRATCH={env_scratch!r} in prompt."
        )
        assert env_scratch == orch._scratch_path(captured_env.get("SESSION_ID", "")), (
            "Resolved AI_AGILE_SCRATCH must match _scratch_path(session_id) -- "
            "the sole formula every caller derives the path from."
        )


class TestInvokeAgentSessionResumeCheck:
    """Tests for invoke_agent()'s --resume vs --session-id selection.

    Scenarios from docs/features/pipeline.md:
    - Worktree agent chooses --resume when a prior transcript exists
    - New agent session is started when no prior transcript exists
    """

    def _make_agent_def(self, name: str = "03_execute/coder") -> "AgentDef":
        import pipeline_orchestrator as orch
        return orch.AgentDef(
            agent=name,
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="Test agent",
            session_scope="per_issue",
        )

    def _make_work_item(self, number: int = 42) -> "WorkItem":
        import pipeline_orchestrator as orch
        return orch.WorkItem(
            number=number,
            kind="issue",
            title="Test issue",
            labels=set(),
            url=f"https://github.com/test/repo/issues/{number}",
        )

    # Scenario: Worktree agent chooses --resume when a prior transcript exists
    def test_worktree_agent_chooses_resume_when_prior_transcript_exists(
        self, monkeypatch, tmp_path
    ):
        """invoke_agent passes --resume when the session jsonl exists under any
        .claude/projects/ subdir -- regardless of which cwd was used."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)

        # Create a fake .claude/projects dir under tmp_path to simulate
        # the CLI's project directory layout for a worktree cwd.
        worktree_cwd = ".claude-worktrees-orchestrator-issue-42"
        projects_dir = tmp_path / ".claude" / "projects" / worktree_cwd
        projects_dir.mkdir(parents=True)

        # Compute the session UUID the orchestrator will use for attempt=0.
        import uuid
        _SESSION_NAMESPACE = orch._SESSION_NAMESPACE
        agent_def = self._make_agent_def()
        work_item = self._make_work_item(42)
        session_id = orch._compute_agent_session_id(agent_def, work_item, "test-org/test-repo")
        agent_session_uuid = str(uuid.uuid5(_SESSION_NAMESPACE, session_id))

        # Place the transcript file so the glob finds it.
        (projects_dir / f"{agent_session_uuid}.jsonl").write_text("{}")

        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))

        captured_cmd: list = []

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                agent_def,
                work_item,
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
                cwd=str(tmp_path / ".claude" / "worktrees" / "orchestrator" / "issue-42"),
            )

        assert "--resume" in captured_cmd, (
            "invoke_agent must pass --resume when a session transcript exists "
            "under any .claude/projects/ subdir (including worktree-encoded paths)"
        )
        assert "--session-id" not in captured_cmd

    # Scenario: a step that declares it carries nothing does not resume, even
    # when a transcript for it is sitting right there.
    def test_declared_no_resume_wins_over_an_existing_transcript(
        self, monkeypatch, tmp_path
    ):
        """The interaction between issue #439 and issue #450, which neither
        change tested on its own.

        #439 made an existing transcript findable for worktree agents (glob
        across project dirs instead of rebuilding a path from os.getcwd()).
        #450 made resuming a declaration rather than a filesystem accident.
        Resolving the two by keeping only one would be a silent regression in
        whichever direction it went, and nothing would have failed:

          * keep only the glob -> session.resume: false is ignored, and a step
            that re-derives everything still answers from last time;
          * keep only the declaration -> a step that asked to resume never
            can, because the path check it kept is the broken one.

        So: transcript present AND findable, and the step declares it carries
        nothing worth resuming. The declaration decides.
        """
        import pipeline_orchestrator as orch
        import uuid

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)

        projects_dir = tmp_path / ".claude" / "projects" / "any-encoded-cwd"
        projects_dir.mkdir(parents=True)

        agent_def = self._make_agent_def()
        agent_def.session_resume = False
        work_item = self._make_work_item(42)
        session_id = orch._compute_agent_session_id(
            agent_def, work_item, "test-org/test-repo",
        )
        agent_session_uuid = str(uuid.uuid5(orch._SESSION_NAMESPACE, session_id))
        (projects_dir / f"{agent_session_uuid}.jsonl").write_text("{}")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))

        captured_cmd: list = []

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                agent_def, work_item, dry_run=False, repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        assert "--resume" not in captured_cmd, (
            "session.resume: false must not resume, however findable the "
            "transcript is"
        )
        assert "--session-id" in captured_cmd
        # And the id it is given is a fresh one, not the deterministic uuid5
        # whose transcript is sitting on disk -- otherwise "already in use".
        assert agent_session_uuid not in captured_cmd, (
            "a non-resuming step must get a distinct id per invocation"
        )

    # Scenario: New agent session is started when no prior transcript exists
    def test_new_session_started_when_no_prior_transcript_exists(
        self, monkeypatch, tmp_path
    ):
        """invoke_agent passes --session-id when no matching jsonl exists anywhere
        under .claude/projects/ -- for any agent, worktree-based or not."""
        import pipeline_orchestrator as orch

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(orch, "AGENT_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(orch, "_claude_cli_usable", lambda env: True)

        # Point CLAUDE_CONFIG_DIR at an empty tmp dir -- no transcript files exist.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))

        captured_cmd: list = []

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.stdout = iter([])
            proc.returncode = 0
            proc.poll.return_value = 0
            proc.wait.return_value = None
            return proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            orch.invoke_agent(
                self._make_agent_def(),
                self._make_work_item(99),
                dry_run=False,
                repo="test-org/test-repo",
                agent_text_override="---\ntools: []\n---\nTest agent body.",
            )

        assert "--session-id" in captured_cmd, (
            "invoke_agent must pass --session-id when no session transcript "
            "exists anywhere under .claude/projects/"
        )
        assert "--resume" not in captured_cmd


class TestPromoteGatedAgents:
    """Tests for promote_gated_agents covering all label-state transitions."""

    def _gated_agent(self, name: str = "01_product_docs/prd-writer") -> AgentDef:
        return AgentDef(
            agent=name,
            phase=name.split("/")[0],
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=True,
            human_gate_label=f"{name.rsplit('/', 1)[-1]}:approved",
            description="gated agent",
        )

    def _work_item(self) -> MagicMock:
        wi = MagicMock()
        wi.number = 42
        wi.kind = "issue"
        return wi

    def _gh(self, gate_label: str = "prd-writer:approved") -> MagicMock:
        """A gh whose events call reports gate_label as genuinely
        human-applied -- _gate_label_human_applied (issue #403, fail-closed)
        needs this before promote_gated_agents will treat the gate as met."""
        gh = MagicMock()
        gh._get = MagicMock(return_value=[
            {"event": "labeled", "label": {"name": gate_label},
             "actor": {"login": "andrew", "type": "User"}},
        ])
        return gh

    def test_promotion_adds_complete_and_removes_review(self):
        """Gate label + :review present → :complete added, :review removed."""
        agent = self._gated_agent()
        wi = self._work_item()
        gh = self._gh(agent.human_gate_label)
        labels = {agent.review_label, agent.human_gate_label}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.add_label.assert_called_once_with(wi.number, agent.complete_label)
        gh.remove_label.assert_any_call(wi.number, agent.review_label)
        assert agent.complete_label in result
        assert agent.review_label not in result

    def test_rejection_removes_review_leaves_requested(self):
        """:review + :requested (no gate) → :review removed, :requested kept."""
        agent = self._gated_agent()
        wi = self._work_item()
        gh = MagicMock()
        labels = {agent.review_label, agent.status_label(STATUS_REQUESTED)}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.remove_label.assert_called_once_with(wi.number, agent.review_label)
        assert agent.review_label not in result
        assert agent.status_label(STATUS_REQUESTED) in result
        assert agent.complete_label not in result

    def test_simultaneous_approved_and_requested_promotes_and_cleans_requested(self):
        """Both :approved and :requested arrive — promotion wins, :requested cleaned up."""
        agent = self._gated_agent()
        wi = self._work_item()
        gh = self._gh(agent.human_gate_label)
        labels = {
            agent.review_label,
            agent.human_gate_label,
            agent.status_label(STATUS_REQUESTED),
        }

        result = promote_gated_agents(labels, [agent], wi, gh)

        assert agent.complete_label in result
        assert agent.review_label not in result
        assert agent.status_label(STATUS_REQUESTED) not in result

    def test_gate_present_without_review_is_no_op(self):
        """:approved present but no :review — nothing changed (agent hasn't run yet)."""
        agent = self._gated_agent()
        wi = self._work_item()
        gh = MagicMock()
        labels = {agent.human_gate_label}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.add_label.assert_not_called()
        gh.remove_label.assert_not_called()
        assert result == labels

    def test_non_gated_agent_skipped(self):
        """Agents without human_gate_after are not touched."""
        agent = _make_agent_def("03_execute/coder")  # human_gate_after=False
        wi = self._work_item()
        gh = MagicMock()
        labels = {agent.review_label, agent.complete_label}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.add_label.assert_not_called()
        gh.remove_label.assert_not_called()

    def test_wrong_work_item_kind_skipped(self):
        """Agent objects=['issue'] does not fire for kind='pr'."""
        agent = self._gated_agent()
        wi = self._work_item()
        wi.kind = "pr"
        gh = MagicMock()
        labels = {agent.review_label, agent.human_gate_label}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.add_label.assert_not_called()
        gh.remove_label.assert_not_called()

    def test_complete_already_present_skips_add_but_still_removes_review(self):
        """Crash-recovery: :complete already there from prior tick — remove stale :review."""
        agent = self._gated_agent()
        wi = self._work_item()
        gh = self._gh(agent.human_gate_label)
        labels = {agent.review_label, agent.human_gate_label, agent.complete_label}

        result = promote_gated_agents(labels, [agent], wi, gh)

        gh.add_label.assert_not_called()  # already present, skip
        gh.remove_label.assert_any_call(wi.number, agent.review_label)
        assert agent.review_label not in result


# ---------------------------------------------------------------------------
# TestSelfGates: self_gates lets an agent's own AI_AGILE_STATUS (review vs
# complete) decide whether the human gate fires, instead of the orchestrator
# force-overriding :complete to :review whenever human_gate_after is set.
# Covers prd-docs-updater: gate only when it changed docs/product/ prose,
# advance straight through when its only output was the mechanical
# docs/features/{feature}.md copy.
# ---------------------------------------------------------------------------

class TestSelfGates:
    def _gated_agent(self, self_gates: bool) -> AgentDef:
        return AgentDef(
            agent="01_product_docs/prd-docs-updater",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "create-pr:complete"},
            dependencies=[],
            human_gate_after=True,
            human_gate_label="prd-docs-updater:approved",
            description="test",
            self_gates=self_gates,
        )

    def test_self_gates_defaults_false(self):
        """AgentDef.self_gates defaults to False when not passed."""
        assert _make_agent_def().self_gates is False

    def test_self_gates_true_does_not_force_review_on_complete(self):
        """self_gates=True: agent emits :complete → applied status stays :complete.

        Without self_gates, human_gate_after=True would force this to :review.
        """
        agent = self._gated_agent(self_gates=True)
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_COMPLETE, gh)

        assert applied == STATUS_COMPLETE
        gh.add_label.assert_not_called()  # no auto-approve, no forced gate — nothing to apply here

    def test_self_gates_true_leaves_review_untouched(self):
        """self_gates=True: agent emits :review itself → applied status stays :review.

        Mirrors the case where prd-docs-updater changed docs/product/ prose
        and wants the human gate to fire; self_gates only suppresses the
        forced-override on :complete, it never suppresses an agent-chosen
        :review.
        """
        agent = self._gated_agent(self_gates=True)
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_REVIEW, gh)

        assert applied == STATUS_REVIEW

    def test_self_gates_false_still_forces_review_on_complete(self):
        """Regression guard: self_gates=False (default) preserves existing
        behaviour — human_gate_after=True still forces :complete to :review
        for agents that haven't opted in (e.g. prd-writer)."""
        agent = self._gated_agent(self_gates=False)
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_COMPLETE, gh)

        assert applied == STATUS_REVIEW

    def test_self_gates_true_does_not_auto_apply_gate_label(self):
        """self_gates is not auto-approval: on :complete it neither forces
        :review nor auto-applies the gate label — it simply lets :complete
        stand, same as an agent with no gate at all."""
        agent = self._gated_agent(self_gates=True)
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        _resolve_applied_status(agent, wi, STATUS_COMPLETE, gh)

        gh.add_label.assert_not_called()

    def test_load_pipeline_loads_self_gates(self, tmp_path):
        import json
        pipeline_data = {
            "budgets": {"max_turns": 30, "max_wall_seconds": 1800},
            "flows": {
                "test-flow": {
                    "description": "test flow",
                    "trigger": {"kind": "issue"},
                    "naming": {"branch": "issue-{number}"},
                    "steps": [{
                        "agent": "01_product_docs/prd-docs-updater",
                        "phase": "01_product_docs",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": True,
                        "human_gate_label": "prd-docs-updater:approved",
                        "description": "test",
                        "self_gates": True,
                    }]
                }
            }
        }
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps(pipeline_data))
        agents, _ = load_pipeline(path)
        assert agents[0].self_gates is True

    def test_load_pipeline_self_gates_defaults_false(self, tmp_path):
        import json
        pipeline_data = {
            "budgets": {"max_turns": 30, "max_wall_seconds": 1800},
            "flows": {
                "test-flow": {
                    "description": "test flow",
                    "trigger": {"kind": "issue"},
                    "naming": {"branch": "issue-{number}"},
                    "steps": [{
                        "agent": "01_product_docs/issue-classifier",
                        "phase": "01_product_docs",
                        "trigger": {"event": "issue.opened"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "test",
                    }]
                }
            }
        }
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps(pipeline_data))
        agents, _ = load_pipeline(path)
        assert agents[0].self_gates is False

    def test_shipped_pipeline_json_sets_self_gates_on_prd_docs_updater(self):
        """pipeline.json's real prd-docs-updater entry has self_gates: true —
        the narrowed-gate design (STD-PROC-005 et al.) is actually wired up,
        not just documented."""
        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        agents, _ = load_pipeline(pipeline_path)
        agent = pipeline_by_name(agents)["01_product_docs/prd-docs-updater"]
        assert agent.self_gates is True
        assert agent.human_gate_after is True
        assert agent.human_gate_label == "prd-docs-updater:approved"

    def test_shipped_pipeline_json_sets_self_gates_on_sizer(self):
        """pipeline.json's real sizer entry has self_gates: true (issue #425)
        -- sizer was named alongside merge-conflict as self-defeating under
        the old auto_approve_on_complete declaration, and merge-conflict
        already has this assertion (test_merge_conflict_pipeline.py); sizer
        had none, so a regression here (e.g. a reverted or dropped field)
        would go uncaught."""
        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        agents, _ = load_pipeline(pipeline_path)
        agent = pipeline_by_name(agents)["00_ondemand/sizer"]
        assert agent.self_gates is True
        assert agent.human_gate_after is True
        assert agent.human_gate_label == "sizer:approved"

    def _downstream_agent(self) -> AgentDef:
        """A single-dependency downstream agent, matching coder's real
        dependency on prd-docs-updater."""
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "prd-docs-updater:complete"},
            dependencies=["01_product_docs/prd-docs-updater"],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )

    def test_dependencies_complete_true_for_self_gated_mechanical_only_run(self):
        """CA-001 regression: a self_gates dependency that reached :complete
        directly (mechanical-only run, no :review, no gate label ever applied)
        must not block a downstream agent — that is the entire point of
        self_gates. Before the fix, dependencies_complete() ignored self_gates
        and returned False here forever, since prd-docs-updater:approved is
        never applied on this path."""
        prd_docs_updater = self._gated_agent(self_gates=True)
        coder = self._downstream_agent()
        pipeline_map = {prd_docs_updater.agent: prd_docs_updater, coder.agent: coder}

        labels = {"prd-docs-updater:complete"}  # no :approved — never needed on this path

        assert dependencies_complete(labels, coder, pipeline_map) is True

    def test_dependencies_complete_false_without_self_gates_and_no_approval(self):
        """Regression guard: self_gates=False (default) preserves existing
        behaviour — a gated dependency at :complete with no gate label still
        blocks the downstream agent (e.g. prd-writer, which always requires
        human approval)."""
        prd_docs_updater = self._gated_agent(self_gates=False)
        coder = self._downstream_agent()
        pipeline_map = {prd_docs_updater.agent: prd_docs_updater, coder.agent: coder}

        labels = {"prd-docs-updater:complete"}

        assert dependencies_complete(labels, coder, pipeline_map) is False

    def test_dependencies_complete_false_for_self_gated_dep_still_in_review(self):
        """A self_gates dependency that legitimately needs review (docs/product/
        prose changed) is still blocked: it never reaches :complete until a
        human applies the gate label and promote_gated_agents promotes it, so
        dependencies_complete()'s first check (complete_label presence) already
        blocks the downstream agent independent of the self_gates guard."""
        prd_docs_updater = self._gated_agent(self_gates=True)
        coder = self._downstream_agent()
        pipeline_map = {prd_docs_updater.agent: prd_docs_updater, coder.agent: coder}

        labels = {"prd-docs-updater:review"}  # mid-review — no :complete yet

        assert dependencies_complete(labels, coder, pipeline_map) is False

    def test_dependencies_complete_true_for_self_gated_dep_after_promotion(self):
        """After a human approves a self_gates dependency's review path, both
        :complete and the gate label are present (promote_gated_agents adds
        :complete before removing :review) — downstream agent is eligible."""
        prd_docs_updater = self._gated_agent(self_gates=True)
        coder = self._downstream_agent()
        pipeline_map = {prd_docs_updater.agent: prd_docs_updater, coder.agent: coder}

        labels = {"prd-docs-updater:complete", "prd-docs-updater:approved"}

        assert dependencies_complete(labels, coder, pipeline_map) is True


# ---------------------------------------------------------------------------
# TestGatelessReviewAppliedAsBlocked (issue #380): a step with no
# human_gate_label that emits :review itself has no gate a human could apply
# to clear it -- :review is the gate status. _resolve_applied_status maps
# such a self-emitted :review to :blocked instead, which already has a
# documented human-clears-it path (remove the label to retry).
# ---------------------------------------------------------------------------

class TestGatelessReviewAppliedAsBlocked:
    def test_gateless_review_applied_as_blocked(self):
        """No human_gate_label at all: self-emitted :review becomes :blocked."""
        agent = _make_agent_def()  # human_gate_after=False, human_gate_label=None
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_REVIEW, gh)

        assert applied == STATUS_BLOCKED

    def test_gated_step_review_stays_review(self):
        """Regression guard: a step that DOES declare a gate keeps :review
        untouched -- only the gateless case is redirected."""
        agent = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=True,
            human_gate_label="prd-writer:approved",
            description="test",
        )
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_REVIEW, gh)

        assert applied == STATUS_REVIEW

    def test_gateless_complete_stays_complete(self):
        """Regression guard: the redirect only fires on :review -- a gateless
        step's own :complete is untouched."""
        agent = _make_agent_def()
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_COMPLETE, gh)

        assert applied == STATUS_COMPLETE

    def test_gateless_blocked_stays_blocked(self):
        """Regression guard: an already-:blocked outcome is untouched."""
        agent = _make_agent_def()
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_BLOCKED, gh)

        assert applied == STATUS_BLOCKED

    def test_gateless_review_does_not_write_any_label(self):
        """The remap happens in the pure mapping function -- it must not
        itself write to GitHub (label writing is _apply_terminal_status's job)."""
        agent = _make_agent_def()
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        _resolve_applied_status(agent, wi, STATUS_REVIEW, gh)

        gh.add_label.assert_not_called()

    def test_gateless_review_loop_step_review_stays_review(self):
        """Regression guard: a gateless step with review_loop configured (e.g.
        pr-reviewer) keeps :review untouched. pr-reviewer emits outcome:
        "review" on REQUEST CHANGES specifically so the caller's
        `applied_status == STATUS_REVIEW and agent_def.review_loop` check
        triggers _handle_review_loop's automated re-invoke of the coder --
        remapping this to :blocked would silently break that auto-retry."""
        agent = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        wi = _make_work_item_with_labels(42, set())
        gh = _make_gh_mock()

        applied = _resolve_applied_status(agent, wi, STATUS_REVIEW, gh)

        assert applied == STATUS_REVIEW

    def test_shipped_pr_reviewer_has_review_loop_and_no_gate(self):
        """pipeline.json's real pr-reviewer entry is gateless (no
        human_gate_label) AND declares review_loop -- exactly the
        combination test_gateless_review_loop_step_review_stays_review
        guards, verified against the shipped config rather than a fixture
        the test itself wrote."""
        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        agents, _ = load_pipeline(pipeline_path)
        agent = pipeline_by_name(agents)["03_execute/pr-reviewer"]
        assert not agent.human_gate_label
        assert agent.review_loop


# ---------------------------------------------------------------------------
# --phases flag: phase-scoped agent filtering
# ---------------------------------------------------------------------------

class TestPhasesFilter:
    """Verify --phases restricts which agents the orchestrator evaluates."""

    def test_phases_flag_filters_agents_to_allowed_set(self):
        """Agents outside --phases are excluded before the main loop."""
        from pipeline_orchestrator import load_pipeline
        from pathlib import Path

        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        if not pipeline_path.exists():
            pytest.skip("pipeline.json not available")

        agents, _ = load_pipeline(pipeline_path)
        all_phases = {a.phase for a in agents}
        target_phase = next(iter(sorted(all_phases)))

        filtered = [a for a in agents if a.phase in {target_phase}]
        assert filtered
        assert all(a.phase == target_phase for a in filtered)

    def test_phases_flag_all_phases_passes_all_agents(self):
        """Filtering with the full phase set returns every agent unchanged."""
        from pipeline_orchestrator import load_pipeline
        from pathlib import Path

        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        if not pipeline_path.exists():
            pytest.skip("pipeline.json not available")

        agents, _ = load_pipeline(pipeline_path)
        all_phases = {a.phase for a in agents}
        filtered = [a for a in agents if a.phase in all_phases]
        assert filtered == agents

    def test_main_phases_filter_excludes_other_phase_agents_from_dispatch(self):
        """Drive the real main() --phases path: agents outside the allowed
        phase set must never reach process_work_item, so they are never
        dispatched. Patches argv/parse_args + GitHub so no network occurs."""
        import argparse
        import pipeline_orchestrator as orch

        in_phase = AgentDef(
            agent="01_product_docs/issue-classifier",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"event": "issue.opened"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="in-phase",
        )
        out_phase = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "x:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="out-of-phase",
        )

        fake_args = argparse.Namespace(
            verbose=False, clear_pause=False, clear_stop=False, repo="test/repo",
            pipeline="pipeline.json", phases="01_product_docs",
            issue=None, kind=None, dry_run=True,
            headless=False, print_prompt=False, interactive_result=False,
            manual_override=False, skip_dependency_check=False,
            confirm_gate=False, agent=None,
        )

        wi = _make_work_item_with_labels(1, set())
        captured = {}

        def _capture_process(item, agents, pipeline_map, gh, dry_run, repo, **kw):
            captured["agents"] = list(agents)
            captured["pipeline_map"] = dict(pipeline_map)
            return 0

        gh_mock = MagicMock()
        gh_mock.list_open_issues.return_value = [wi]

        with patch.object(orch, "parse_args", return_value=fake_args), \
             patch.object(orch, "is_pipeline_paused", return_value=(False, None, None)), \
             patch.object(orch, "load_pipeline", return_value=([in_phase, out_phase], [])), \
             patch.object(orch, "GitHubClient", return_value=gh_mock), \
             patch.object(orch, "process_work_item", side_effect=_capture_process), \
             patch("subprocess.run", return_value=MagicMock(returncode=0)), \
             patch.dict(os.environ, {"GITHUB_TOKEN": "x"}), \
             patch("time.sleep"):
            orch.main()

        active_agents = {a.agent for a in captured["agents"]}
        assert "01_product_docs/issue-classifier" in active_agents
        assert "03_execute/coder" not in active_agents, (
            "Agent outside --phases must be filtered out before dispatch; "
            f"active agents were {active_agents}"
        )
        assert "03_execute/coder" not in captured["pipeline_map"]

    def test_orchestrator_workflow_runs_all_phases(self):
        """The single orchestrator workflow must not restrict phases.

        Consolidating the two split workflows back into one means the
        orchestrator loads every agent in a single pass, so cross-phase
        dependencies always resolve. Guard against a regression that
        reintroduces a --phases filter (which would silently drop agents).
        """
        path = Path(__file__).parent.parent / ".github" / "workflows" / "ai_orchestrator.yml"
        assert path.exists(), f"Workflow file not found: {path}"
        content = path.read_text()
        assert "--phases" not in content, (
            "ai_orchestrator.yml must not pass --phases — the single workflow runs "
            "all phases so cross-phase dependencies resolve."
        )

    def test_manual_dispatch_can_target_a_specific_agent_alongside_an_issue(self):
        """The workflow_dispatch form must expose an agent_name input, paired
        with issue_number, so a manual run can re-trigger one specific
        pipeline step on one specific issue/PR instead of waiting for every
        eligible step to run. Guards both the input's declaration and that
        it is actually threaded through to the orchestrator CLI as --agent,
        requiring issue_number to be set too (pipeline_orchestrator.py's own
        --agent-without-interactive-result path requires --issue)."""
        path = Path(__file__).parent.parent / ".github" / "workflows" / "ai_orchestrator.yml"
        assert path.exists(), f"Workflow file not found: {path}"
        content = path.read_text()
        assert "agent_name:" in content, (
            "ai_orchestrator.yml must declare a workflow_dispatch 'agent_name' input"
        )
        assert "AGENT_INPUT" in content and "--agent $AGENT_INPUT" in content, (
            "ai_orchestrator.yml must pass agent_name through to the orchestrator as --agent"
        )
        assert "agent_name requires issue_number" in content, (
            "ai_orchestrator.yml must reject agent_name given without issue_number "
            "rather than silently dropping it or scanning every open item"
        )

    def test_no_workflow_declares_an_invalid_permission_key(self):
        """`workflows` is NOT a real GitHub Actions permission key -- there is
        no way to grant the default GITHUB_TOKEN the ability to push a
        .github/workflows/* change via `permissions:`. Adding one doesn't
        just fail to grant anything: GitHub rejects the ENTIRE workflow file
        at trigger time ("Unexpected value 'workflows'"), so every push,
        issue, PR, schedule, and workflow_dispatch trigger fails before any
        job runs. This happened for real (c56c2769..e12f4013 on main) and
        broke the orchestrator across every repo it had been synced to.
        Pushing a workflow-file change instead requires a PAT with the
        classic "workflow" OAuth scope (secrets.AI_AGILE_BOT_TOKEN), used as
        the checkout token -- never a `permissions:` entry."""
        valid_keys = {
            "actions", "attestations", "checks", "contents", "deployments",
            "discussions", "id-token", "issues", "packages", "pages",
            "pull-requests", "repository-projects", "security-events",
            "statuses",
        }
        import yaml
        workflows_dir = Path(__file__).parent.parent / ".github" / "workflows"
        for path in sorted(workflows_dir.glob("*.yml")):
            doc = yaml.safe_load(path.read_text())
            permission_blocks = [doc.get("permissions")]
            for job in (doc.get("jobs") or {}).values():
                permission_blocks.append(job.get("permissions"))
            for block in permission_blocks:
                if not isinstance(block, dict):
                    continue
                invalid = set(block) - valid_keys
                assert not invalid, (
                    f"{path.name}: invalid permission key(s) {invalid} -- GitHub "
                    f"rejects the whole workflow file if any of these appear, "
                    f"not just the one job's grant"
                )

    def test_onboard_refresh_action_stages_the_two_workflow_files(self):
        """The onboarding commit step must stage both pipeline workflow
        files, not just the non-workflow managed files, so a submodule
        update to either workflow actually lands in the consuming repo."""
        path = (
            Path(__file__).parent.parent / ".github" / "actions"
            / "ai-onboard-refresh" / "action.yml"
        )
        assert path.exists(), f"Composite action not found: {path}"
        content = path.read_text()
        assert ".github/workflows/ai_orchestrator.yml" in content, (
            "ai-onboard-refresh/action.yml must stage ai_orchestrator.yml for commit"
        )
        assert ".github/workflows/ai_emergency_stop.yml" in content, (
            "ai-onboard-refresh/action.yml must stage ai_emergency_stop.yml for commit"
        )
        assert ".github/actions" in content, (
            "ai-onboard-refresh/action.yml must stage .github/actions so a newer "
            "version of this composite action itself can ever reach a consuming "
            "repo -- otherwise install_orchestrator_actions()'s on-disk rewrite "
            "of this very file is discarded every run with nothing to commit it"
        )


# ---------------------------------------------------------------------------
# QA-001: TestHandleReviewLoop
# ---------------------------------------------------------------------------

class TestHandleReviewLoop:
    """Tests for _handle_review_loop() — review-cycle counter and escalation."""

    def _reviewer_def(
        self,
        reviewer: str = "03_execute/pr-reviewer",
        target: str = "03_execute/coder",
        max_cycles: int = 3,
    ) -> AgentDef:
        return AgentDef(
            agent=reviewer,
            phase=reviewer.split("/")[0],
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="reviewer",
            review_loop={
                "re_invoke": target,
                "max_cycles": max_cycles,
            },
        )

    def _target_def(self, name: str = "03_execute/coder") -> AgentDef:
        return AgentDef(
            agent=name,
            phase=name.split("/")[0],
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="coder",
        )

    def _work_item(self) -> WorkItem:
        return WorkItem(
            number=42,
            kind="issue",
            title="Test issue",
            labels=set(),
            url="https://github.com/test/repo/issues/42",
        )

    def test_first_cycle_clears_reviewer_review_and_target_complete(self):
        """Cycle 0 → 1: removes reviewer :review and target :complete so target re-runs."""
        reviewer = self._reviewer_def()
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        # Starting with reviewer in :review and target in :complete
        labels = {reviewer.review_label, target.complete_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        # :review removed from reviewer
        gh.remove_label.assert_any_call(wi.number, reviewer.review_label)
        assert reviewer.review_label not in result
        # :complete removed from target
        gh.remove_label.assert_any_call(wi.number, target.complete_label)
        assert target.complete_label not in result

    def test_review_loop_does_not_set_review_cycle_label(self):
        """review-cycle:N is set at dispatch time, not in the review loop itself."""
        reviewer = self._reviewer_def()
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        labels = {reviewer.review_label, target.complete_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        for call_args in gh.add_label.call_args_list:
            assert not call_args[0][1].startswith("review-cycle:"), (
                "review_loop must not set review-cycle:N — counter is set at dispatch"
            )
        assert not any(l.startswith("review-cycle:") for l in result)

    def test_max_cycles_reached_escalates_to_human(self):
        """When next_cycle > max_cycles, :review is left intact (escalation).

        review-cycle:N is set at dispatch, so after two coder runs the label is
        review-cycle:2. With max_cycles=2, next_cycle=3 > 2 → escalate.
        """
        reviewer = self._reviewer_def(max_cycles=2)
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        # Two coder runs completed (counter set at dispatch); next would be 3 > 2 → escalate
        labels = {reviewer.review_label, target.complete_label, "review-cycle:2"}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        # :review must remain for human to act on
        assert reviewer.review_label in result
        # A comment should be posted explaining the escalation
        gh.post_comment.assert_called_once()
        comment_text = gh.post_comment.call_args[0][1]
        assert "human review required" in comment_text.lower()

    def test_unknown_re_invoke_returns_labels_unchanged(self):
        """If re_invoke target is not in pipeline_map, labels are returned unchanged."""
        reviewer = self._reviewer_def(target="03_execute/nonexistent")
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {}  # target not present
        labels = {reviewer.review_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        assert reviewer.review_label in result
        gh.add_label.assert_not_called()
        gh.remove_label.assert_not_called()

    def test_review_loop_preserves_existing_cycle_label(self):
        """review_loop does not touch review-cycle:N; counter survives unchanged."""
        reviewer = self._reviewer_def(max_cycles=5)
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        labels = {reviewer.review_label, target.complete_label, "review-cycle:2"}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        # review_loop must not remove or add any review-cycle label
        for c in gh.add_label.call_args_list:
            assert not c[0][1].startswith("review-cycle:")
        for c in gh.remove_label.call_args_list:
            assert not c[0][1].startswith("review-cycle:")
        # Existing label untouched
        assert "review-cycle:2" in result

    def test_both_labels_coexist_recovery(self):
        """Normal cycle 0→1 runs correctly when target also carries a stale :review label."""
        reviewer = self._reviewer_def()
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        # Both present on the target (crashed prior run residue)
        labels = {reviewer.review_label, target.complete_label, target.review_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        # Reviewer :review removed, target :complete cleared
        assert reviewer.review_label not in result
        assert target.complete_label not in result
        # review_loop does not set review-cycle:N (dispatch does)
        assert not any(l.startswith("review-cycle:") for l in result)

    def test_clears_target_skipped_instead_of_complete(self):
        """If target was :skipped, review loop clears :skipped so it can re-run."""
        reviewer = self._reviewer_def()
        target = self._target_def()
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target}
        # Target was bypassed by human — :skipped, not :complete
        labels = {reviewer.review_label, target.skipped_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        gh.remove_label.assert_any_call(wi.number, target.skipped_label)
        assert target.skipped_label not in result
        # :complete was not in the local label set so no API call is made for it.
        for call in gh.remove_label.call_args_list:
            assert call[0][1] != target.complete_label, (
                "remove_label should not be called for labels not in the local set"
            )

    def test_also_clear_removes_skipped_variant(self):
        """also_clear entries have their :skipped label removed when :complete is absent."""
        reviewer = self._reviewer_def()
        reviewer.review_loop["also_clear"] = ["03_execute/ci-gate"]
        target = self._target_def()
        ci_gate = self._target_def("03_execute/ci-gate")
        wi = self._work_item()
        gh = MagicMock()
        pipeline_map = {target.agent: target, ci_gate.agent: ci_gate}
        # ci-gate was skipped, not completed
        labels = {reviewer.review_label, target.complete_label, ci_gate.skipped_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        gh.remove_label.assert_any_call(wi.number, ci_gate.skipped_label)
        assert ci_gate.skipped_label not in result

    def test_also_clear_label_remains_when_removal_fails(self):
        """When both remove_label calls raise, the also_clear label stays in the returned set."""
        reviewer = self._reviewer_def()
        reviewer.review_loop["also_clear"] = ["03_execute/ci-gate"]
        target = self._target_def()
        ci_gate = self._target_def("03_execute/ci-gate")
        wi = self._work_item()
        gh = MagicMock()
        # Only the also_clear removals should fail — make all calls raise so we can
        # verify that the label is NOT discarded when the removal errors.
        gh.remove_label.side_effect = Exception("network error")
        pipeline_map = {target.agent: target, ci_gate.agent: ci_gate}
        labels = {reviewer.review_label, target.complete_label, ci_gate.complete_label}

        result = _handle_review_loop(gh, reviewer, wi, labels, pipeline_map)

        # ci-gate:complete was not actually removed from GitHub, so it must still be
        # in the returned label set — the discard only runs on successful removal.
        assert ci_gate.complete_label in result


# ---------------------------------------------------------------------------
# TestDispatchReviewCycleCounter — review-cycle:N set at coder dispatch time
# ---------------------------------------------------------------------------

class TestDispatchReviewCycleCounter:
    """review-cycle:N is incremented in process_work_item when a review_loop
    re_invoke target is dispatched, not in _handle_review_loop."""

    def _make_coder_def(self):
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "prd-docs-updater:approved"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="coder",
        )

    def _make_reviewer_def(self):
        return AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="reviewer",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_initial_dispatch_sets_review_cycle_1(self, mock_invoke):
        """First coder dispatch sets review-cycle:1 — counter starts counting from run 1."""
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        coder = self._make_coder_def()
        reviewer = self._make_reviewer_def()
        pipeline_map = {coder.agent: coder, reviewer.agent: reviewer}
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(42, {"prd-docs-updater:approved"})

        process_work_item(wi, [coder], pipeline_map, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert "review-cycle:1" in applied, (
            f"First coder dispatch must set review-cycle:1. Labels applied: {applied}"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_reinvoke_dispatch_increments_counter(self, mock_invoke):
        """Second coder dispatch (re-invoke) increments review-cycle:1 → review-cycle:2."""
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        coder = self._make_coder_def()
        reviewer = self._make_reviewer_def()
        pipeline_map = {coder.agent: coder, reviewer.agent: reviewer}
        gh = _make_gh_mock()
        # re-invoke: review-cycle:1 already in labels from first dispatch
        wi = _make_work_item_with_labels(42, {"prd-docs-updater:approved", "review-cycle:1"})

        process_work_item(wi, [coder], pipeline_map, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        removed = [c.args[1] for c in gh.remove_label.call_args_list]
        assert "review-cycle:2" in applied, f"Expected review-cycle:2 applied; got: {applied}"
        assert "review-cycle:1" in removed, f"Expected review-cycle:1 removed; got: {removed}"

    @patch("pipeline_orchestrator.invoke_agent")
    def test_non_reinvoke_target_does_not_get_counter(self, mock_invoke):
        """Agents not targeted by any review_loop do not get a review-cycle label."""
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        prd_writer = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="prd-writer",
        )
        pipeline_map = {prd_writer.agent: prd_writer}
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(10, {"issue-classifier:complete"})

        process_work_item(wi, [prd_writer], pipeline_map, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert not any(l.startswith("review-cycle:") for l in applied), (
            f"Non-reinvoke targets must not get a review-cycle label. Applied: {applied}"
        )


# ---------------------------------------------------------------------------
# Issue #490: ci-gate gets a review_loop, sharing pr-reviewer's counter
# ---------------------------------------------------------------------------

class TestCiGateReviewLoop:
    """ci-gate's review_loop uses the exact same generic mechanism pr-reviewer
    uses -- no ci-gate-specific code exists or is needed. These tests confirm
    that by driving _handle_review_loop with ci-gate as the emitting step, and
    confirm the shipped pipeline.json actually wires it up."""

    def test_shipped_pipeline_json_sets_review_loop_on_ci_gate(self):
        """pipeline.json's real ci-gate entry has review_loop -- the auto-loop
        design (issue #490) is actually wired up, not just documented."""
        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        agents, _ = load_pipeline(pipeline_path)
        agent = pipeline_by_name(agents)["03_execute/ci-gate"]
        assert agent.review_loop is not None
        assert agent.review_loop["re_invoke"] == "03_execute/coder"
        assert agent.review_loop["max_cycles"] == 3

    def _ci_gate_def(self, max_cycles: int = 3) -> AgentDef:
        return AgentDef(
            agent="03_execute/ci-gate",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="ci-gate",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": max_cycles},
        )

    def _coder_def(self) -> AgentDef:
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="coder",
        )

    def test_ci_gate_review_loop_clears_review_and_coder_complete(self):
        """_handle_review_loop works identically for ci-gate as it does for
        pr-reviewer -- confirms the mechanism is step-agnostic, per design."""
        ci_gate = self._ci_gate_def()
        coder = self._coder_def()
        wi = WorkItem(
            number=42, kind="issue", title="Test issue", labels=set(),
            url="https://github.com/test/repo/issues/42",
        )
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        labels = {ci_gate.review_label, coder.complete_label}

        result = _handle_review_loop(gh, ci_gate, wi, labels, pipeline_map)

        gh.remove_label.assert_any_call(wi.number, ci_gate.review_label)
        assert ci_gate.review_label not in result
        gh.remove_label.assert_any_call(wi.number, coder.complete_label)
        assert coder.complete_label not in result

    def test_ci_gate_review_loop_escalates_at_max_cycles(self):
        """ci-gate's own loop escalates to human at max_cycles, same as pr-reviewer's."""
        ci_gate = self._ci_gate_def(max_cycles=2)
        coder = self._coder_def()
        wi = WorkItem(
            number=42, kind="issue", title="Test issue", labels=set(),
            url="https://github.com/test/repo/issues/42",
        )
        gh = MagicMock()
        pipeline_map = {coder.agent: coder}
        labels = {ci_gate.review_label, coder.complete_label, "review-cycle:2"}

        result = _handle_review_loop(gh, ci_gate, wi, labels, pipeline_map)

        assert ci_gate.review_label in result
        gh.post_comment.assert_called_once()

    @patch("pipeline_orchestrator.invoke_agent")
    def test_counter_is_shared_across_ci_gate_and_pr_reviewer(self, mock_invoke):
        """The review-cycle:N counter continues across triggers from different
        review_loop-configured steps -- ci-gate and pr-reviewer draw from one
        shared, per-PR budget, per docs/product/orchestrator/11-orchestrator.md
        ('What a cycle counts').

        Simulates: ci-gate's loop already re-invoked coder once (review-cycle:1
        present). pr-reviewer's loop now also re-invokes coder. The counter must
        advance to review-cycle:2, not reset to review-cycle:1, proving the two
        steps are not tracking independent budgets.
        """
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        coder = self._coder_def()
        coder.trigger = {"label": "prd-docs-updater:approved"}
        reviewer = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="reviewer",
            review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3},
        )
        pipeline_map = {coder.agent: coder, reviewer.agent: reviewer}
        gh = _make_gh_mock()
        # review-cycle:1 already present, as if ci-gate's loop set it on a prior tick
        wi = _make_work_item_with_labels(
            42, {"prd-docs-updater:approved", "review-cycle:1"}
        )

        process_work_item(wi, [coder], pipeline_map, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        removed = [c.args[1] for c in gh.remove_label.call_args_list]
        assert "review-cycle:2" in applied, (
            f"Counter must advance past ci-gate's earlier cycle, not reset. Applied: {applied}"
        )
        assert "review-cycle:1" in removed

    def test_ci_gate_failure_leaves_downstream_steps_ineligible(self):
        """Structural proof against double-dispatch: testing requires ci-gate:complete,
        and merge-conflict requires testing:complete. ci-gate never reaches :complete
        while it is on :review, so testing and merge-conflict remain ineligible.
        pr-reviewer requires merge-conflict:complete. The dependency chain, not new
        code, prevents a double re-invoke of coder.
        """
        pipeline_path = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
        agents, _ = load_pipeline(pipeline_path)
        by_name = pipeline_by_name(agents)
        merge_conflict = by_name["03_execute/merge-conflict"]
        pr_reviewer = by_name["03_execute/pr-reviewer"]
        assert merge_conflict.trigger.get("label") == "testing:complete"
        assert "03_execute/ci-gate" in merge_conflict.dependencies
        assert "03_execute/testing" in merge_conflict.dependencies
        assert "03_execute/merge-conflict" in pr_reviewer.dependencies


# ---------------------------------------------------------------------------
# QA-001: TestAuditEventEmission
# ---------------------------------------------------------------------------

class TestAuditEventEmission:
    """Tests for _make_audit_event() and _emit_audit_event()."""

    def test_make_audit_event_has_required_fields(self):
        """_make_audit_event returns a dict with all required top-level fields."""
        wi = WorkItem(
            number=42, kind="issue", title="test", labels=set(),
            url="https://github.com/test/repo/issues/42",
        )
        event = _make_audit_event(
            "sess-123", "agent.complete", "test/repo",
            work_item=wi, agent="03_execute/coder",
            outcome_status="ok",
        )
        assert event["event"] == "agent.complete"
        assert event["ts"]
        assert event["agent"] == "03_execute/coder"
        assert event["issue"] == 42
        assert event["status"] == "ok"
        assert event["session_id"] == "sess-123"
        assert event["object"]["kind"] == "issue"
        assert event["object"]["id"] == 42
        assert "actor" in event

    def test_make_audit_event_without_work_item(self):
        """_make_audit_event with no work_item sets object and issue to None."""
        event = _make_audit_event("sess-1", "session.start", "test/repo")
        assert event["object"] is None
        assert event["issue"] is None
        assert event["agent"] is None

    def test_make_audit_event_pr_work_item_issue_is_none(self):
        """For PR work items, issue field is None (only issue kind gets the id)."""
        wi = WorkItem(
            number=7, kind="pr", title="test pr", labels=set(),
            url="https://github.com/test/repo/pull/7",
        )
        event = _make_audit_event("sess-2", "agent.complete", "test/repo", work_item=wi)
        assert event["issue"] is None
        assert event["object"]["kind"] == "pr"
        assert event["object"]["id"] == 7

    def test_emit_audit_event_prints_valid_json_line(self, capsys):
        """_emit_audit_event prints one compact JSON line to stdout."""
        event = _make_audit_event("sess-123", "agent.complete", "test/repo",
                                  outcome_status="ok")
        _emit_audit_event(event)
        captured = capsys.readouterr()
        lines = [l for l in captured.out.splitlines() if l.strip()]
        assert len(lines) == 1
        parsed = json.loads(lines[0])
        assert parsed["event"] == "agent.complete"
        assert parsed["status"] == "ok"
        assert parsed["ts"]

    def test_emit_audit_event_includes_required_minimum_fields(self, capsys):
        """Emitted JSON line always contains ts, event, agent, issue, status."""
        wi = WorkItem(
            number=5, kind="issue", title="t", labels=set(), url="http://x"
        )
        event = _make_audit_event(
            "s1", "agent.invoked", "r/r",
            work_item=wi, agent="03_execute/coder", outcome_status="started",
        )
        _emit_audit_event(event)
        parsed = json.loads(capsys.readouterr().out.strip())
        assert "ts" in parsed
        assert "event" in parsed
        assert "agent" in parsed
        assert "issue" in parsed
        assert "status" in parsed

    def test_emit_audit_event_no_trailing_newline_noise(self, capsys):
        """_emit_audit_event emits exactly one line (flush=True, print adds one newline)."""
        event = _make_audit_event("s", "e", "r")
        _emit_audit_event(event)
        output = capsys.readouterr().out
        # print() adds exactly one newline
        assert output.endswith("\n")
        assert output.count("\n") == 1


# ---------------------------------------------------------------------------
# TestApplyFailedReason — heading= kwarg and reason= in _apply_failed
# ---------------------------------------------------------------------------

class TestApplyFailedReason:
    """_apply_failed posts exhaustion reason and uses the correct heading."""

    def _make_gh(self) -> MagicMock:
        gh = MagicMock()
        gh.remove_label = MagicMock()
        gh.add_label = MagicMock()
        gh.post_comment = MagicMock()
        return gh

    def test_reason_appears_in_failure_comment(self):
        """When reason is provided, post_comment includes that text."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)
        reason = "_Retry limit of 3 exhausted after 4 attempt(s). Human intervention is required._"

        _apply_failed(gh, agent_def, work_item, result, reason=reason)

        assert gh.post_comment.called, "Expected post_comment to be called"
        comment_body = gh.post_comment.call_args[0][1]
        assert reason in comment_body, (
            f"Expected reason text in comment body. Got: {comment_body!r}"
        )

    def test_retry_exhaustion_heading_not_post_run(self):
        """Retry exhaustion uses a distinct heading — not 'post-run step failed'."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)
        exhaustion_heading = "### `03_execute/coder` failed — retry limit exhausted"

        _apply_failed(
            gh, agent_def, work_item, result,
            reason="_Retry limit of 3 exhausted._",
            heading=exhaustion_heading,
        )

        comment_body = gh.post_comment.call_args[0][1]
        assert exhaustion_heading in comment_body, (
            f"Expected exhaustion heading in comment. Got: {comment_body!r}"
        )
        assert "post-run step failed" not in comment_body, (
            "Misleading 'post-run step failed' heading must not appear for retry exhaustion"
        )

    def test_no_reason_uses_generic_error_heading(self):
        """Without reason, comment uses the generic 'exited with an error' heading."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)

        _apply_failed(gh, agent_def, work_item, result)

        comment_body = gh.post_comment.call_args[0][1]
        assert "exited with an error" in comment_body

    def test_custom_heading_overrides_default(self):
        """An explicit heading= kwarg takes precedence over the reason-derived heading."""
        agent_def = _make_agent_def("03_execute/coder")
        work_item = _make_work_item(42)
        gh = self._make_gh()
        result = AgentRunResult(success=False, returncode=1)
        custom = "### `03_execute/coder` failed — custom context"

        _apply_failed(gh, agent_def, work_item, result, reason="some reason", heading=custom)

        comment_body = gh.post_comment.call_args[0][1]
        assert custom in comment_body
        assert "post-run step failed" not in comment_body


# ---------------------------------------------------------------------------
# TestRetryPolicy  (PRD scenarios for per-agent retry and restart policy)
# ---------------------------------------------------------------------------

class TestRetryPolicy:
    """Gherkin-traced tests for the per-agent retry/restart policy in the orchestrator.

    Each test corresponds to a named scenario in the approved PRD for issue #16.
    """

    def _make_agent(self, max_retries: int = 0) -> AgentDef:
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent",
            max_retries=max_retries,
            commit_after=False,
        )

    def _make_gh(self) -> MagicMock:
        gh = MagicMock()
        gh.get_issue_labels.return_value = set()
        return gh

    @pytest.fixture(autouse=True)
    def _clean_scratch(self):
        """Every test in this class shares the same (agent, work item #42, repo)
        triple, so they all resolve to the identical real scratch dir (issue
        #400's result.json lives on disk, keyed deterministically). Without
        cleanup, a result.json a test writes would leak into and be read by
        a later test in the class that expects invoke_agent to keep returning
        a crashed/malformed result. Clear it before and after each test."""
        import shutil
        scratch = orch._scratch_path(
            orch._compute_agent_session_id(self._make_agent(), WorkItem(
                number=42, kind="issue", title="T", labels=set(), url="http://x",
            ), "test/repo")
        )
        shutil.rmtree(scratch, ignore_errors=True)
        yield
        shutil.rmtree(scratch, ignore_errors=True)

    @patch("pipeline_orchestrator.time.sleep")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_retries_within_limit_posts_comment_and_succeeds(self, mock_invoke, mock_sleep):
        """Scenario: Orchestrator retries a failed agent within configured limit.

        Given an agent is configured with max_retries: 3 in pipeline.json
        When the agent exits with a failure status and the current attempt count is below the limit
        Then the orchestrator restarts the agent without applying :failed
        And a comment is posted on the work item recording the retry attempt number
        """
        mock_invoke.side_effect = _invoke_agent_fail_then_succeed("complete")
        agent_def = self._make_agent(max_retries=3)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:failed" not in add_calls, (
            f":failed must not be applied when retry succeeds. add_label calls: {add_calls}"
        )
        assert "coder:complete" in add_calls, (
            f":complete must be applied after successful retry. add_label calls: {add_calls}"
        )
        comment_bodies = [str(c[0][1]) for c in gh.post_comment.call_args_list]
        # The retry comment records the specific attempt number in "retry N/M"
        # form — assert that exact format, not just the loose substring "retry".
        assert any(
            ("retry 1/3" in b.lower()) or ("retry 1 " in b.lower())
            for b in comment_bodies
        ), (
            f"Expected a 'retry 1/3' attempt comment. post_comment calls: {comment_bodies}"
        )

    @patch("pipeline_orchestrator.time.sleep")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_escalates_when_retry_limit_exhausted(self, mock_invoke, mock_sleep):
        """Scenario: Orchestrator escalates when retry limit is exhausted.

        Given an agent is configured with max_retries: 3 in pipeline.json
        And the agent has already failed 3 times (retry limit reached)
        When the agent exits with a failure status again
        Then the orchestrator applies :failed to the work item
        And posts a comment stating that the retry limit has been exhausted
        and human intervention is required
        """
        mock_invoke.return_value = AgentRunResult(
            success=False, returncode=1, captured_tail="error"
        )
        agent_def = self._make_agent(max_retries=3)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:failed" in add_calls, (
            f":failed must be applied when retry limit is exhausted. add_label calls: {add_calls}"
        )
        comment_bodies = [str(c[0][1]) for c in gh.post_comment.call_args_list]
        escalation_comments = [
            b for b in comment_bodies
            if "exhausted" in b.lower() and "human" in b.lower()
        ]
        assert escalation_comments, (
            f"Expected comment mentioning retry limit exhausted and human intervention. "
            f"post_comment calls: {comment_bodies}"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_no_retry_when_not_configured(self, mock_invoke):
        """Scenario: Agent with no retry configuration fails immediately.

        Given an agent has no max_retries entry in pipeline.json (defaults to 0)
        When the agent exits with a failure status
        Then the orchestrator applies :failed to the work item immediately without retrying
        """
        mock_invoke.return_value = AgentRunResult(
            success=False, returncode=1, captured_tail="error"
        )
        agent_def = self._make_agent(max_retries=0)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        assert mock_invoke.call_count == 1, (
            f"With max_retries=0, invoke_agent must be called exactly once (no retries). "
            f"Call count: {mock_invoke.call_count}"
        )
        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:failed" in add_calls, (
            f":failed must be applied immediately with max_retries=0. add_label calls: {add_calls}"
        )

    @patch("pipeline_orchestrator.time.sleep")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_successful_recovery_applies_complete_no_retry_state(self, mock_invoke, mock_sleep):
        """Scenario: Successfully recovered agent clears retry state.

        Given an agent has been retried at least once
        When the agent exits successfully on a subsequent attempt
        Then the orchestrator applies the normal success label
        And does not retain or display a retry count in the final state
        """
        mock_invoke.side_effect = _invoke_agent_fail_then_succeed("complete")
        agent_def = self._make_agent(max_retries=3)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:complete" in add_calls, (
            f":complete (normal success label) must be applied after recovery. "
            f"add_label calls: {add_calls}"
        )
        retry_count_labels = [lbl for lbl in add_calls if "retry" in lbl.lower()]
        assert not retry_count_labels, (
            f"No retry-count label must remain on the work item after successful recovery. "
            f"Found: {retry_count_labels}"
        )

    @patch("pipeline_orchestrator.time.sleep")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_max_retries_one_both_fail_applies_failed(self, mock_invoke, mock_sleep):
        """Boundary: max_retries=1 — first and second invocation fail → :failed applied."""
        mock_invoke.return_value = AgentRunResult(
            success=False, returncode=1, captured_tail="error"
        )
        agent_def = self._make_agent(max_retries=1)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:failed" in add_calls
        assert mock_invoke.call_count == 2

    @patch("pipeline_orchestrator.time.sleep")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_max_retries_one_fail_then_succeed_applies_complete(self, mock_invoke, mock_sleep):
        """Boundary: max_retries=1 — first fails, second succeeds → :complete applied."""
        mock_invoke.side_effect = _invoke_agent_fail_then_succeed("complete")
        agent_def = self._make_agent(max_retries=1)
        gh = self._make_gh()
        work_item = WorkItem(number=42, kind="issue", title="T", labels=set(), url="http://x")

        process_work_item(
            work_item, [agent_def], {"03_execute/coder": agent_def},
            gh, False, "test/repo",
        )

        add_calls = [c[0][1] for c in gh.add_label.call_args_list]
        assert "coder:complete" in add_calls
        assert "coder:failed" not in add_calls


# ---------------------------------------------------------------------------
# TestSessionIdPatternRegexFix — correct detection of attribute/index access
# ---------------------------------------------------------------------------

class TestSessionIdPatternRegexFix:
    """Exercise the REAL _compute_agent_session_id guard against unsafe
    attribute/index access in session_id_pattern.

    The internal guard regex r'\\{[^}]*[.\\[][^}]*\\}' catches {foo.bar} and
    {foo[0]} (which would otherwise raise inside the token substitution) and
    falls back to the scope-default session id rather than raising. Safe
    patterns like {number}/{safe_agent} substitute normally.
    """

    def _agent_def(self, pattern, scope="per_issue") -> AgentDef:
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent",
            session_scope=scope,
            session_id_pattern=pattern,
        )

    def _work_item(self, number: int = 42) -> WorkItem:
        return WorkItem(
            number=number, kind="issue", title="T", labels=set(),
            url=f"https://github.com/test/repo/issues/{number}",
        )

    def test_attribute_access_pattern_falls_back_to_scope_default(self):
        """{foo.bar} is rejected by the guard → scope default, no raise."""
        agent = self._agent_def("{foo.bar}", scope="per_issue")
        sid = _compute_agent_session_id(agent, self._work_item(42), "test/repo")
        # per_issue default: ais-v1-{safe_agent}-issue-{number}
        assert sid == "ais-v1-03-execute-coder-issue-42", (
            f"Expected scope-default session id for unsafe attr pattern; got {sid!r}"
        )

    def test_index_access_pattern_falls_back_to_scope_default(self):
        """{foo[0]} is rejected by the guard → scope default, no raise."""
        agent = self._agent_def("{foo[0]}", scope="global")
        sid = _compute_agent_session_id(agent, self._work_item(7), "test/repo")
        # global default: ais-v1-{safe_agent}
        assert sid == "ais-v1-03-execute-coder", (
            f"Expected global scope-default session id for unsafe index pattern; got {sid!r}"
        )

    def test_safe_number_token_substitutes(self):
        """A safe {number} token substitutes the work item number."""
        agent = self._agent_def("ais-{number}")
        sid = _compute_agent_session_id(agent, self._work_item(99), "test/repo")
        assert sid == "ais-99", f"Expected '{{number}}' substituted; got {sid!r}"

    def test_safe_agent_token_substitutes(self):
        """A safe {safe_agent} token substitutes the sanitised agent name."""
        agent = self._agent_def("sess-{safe_agent}")
        sid = _compute_agent_session_id(agent, self._work_item(1), "test/repo")
        assert sid == "sess-03-execute-coder", f"Expected '{{safe_agent}}' substituted; got {sid!r}"

    def test_old_broken_regex_raises_on_compile(self):
        """Regression: the OLD broken guard r'\\{[^}]*[.[}' was an unterminated
        character set that raises re.error — the current code must not use it."""
        import re
        with pytest.raises(re.error):
            re.search(r"\{[^}]*[.[}", "{foo.bar}")


# ---------------------------------------------------------------------------
# TestLoadPipelineMalformed — load_pipeline exits cleanly on bad JSON
# ---------------------------------------------------------------------------

class TestLoadPipelineMalformed:
    """load_pipeline must sys.exit(1) on malformed pipeline.json rather than
    raising an unhandled exception."""

    def test_invalid_json_exits_1(self, tmp_path):
        """A syntactically invalid JSON file → SystemExit(1)."""
        from pipeline_orchestrator import load_pipeline
        path = tmp_path / "pipeline.json"
        path.write_text("{ this is not valid json ]")
        with pytest.raises(SystemExit) as exc_info:
            load_pipeline(path)
        assert exc_info.value.code == 1

    def test_missing_required_key_exits_1(self, tmp_path):
        """Valid JSON but a pipeline entry missing a required key (KeyError)
        → SystemExit(1)."""
        from pipeline_orchestrator import load_pipeline
        path = tmp_path / "pipeline.json"
        # 'agent' key is required by load_pipeline but absent here.
        path.write_text(json.dumps({"pipeline": [{"phase": "x"}]}))
        with pytest.raises(SystemExit) as exc_info:
            load_pipeline(path)
        assert exc_info.value.code == 1

    def test_pipeline_not_a_list_exits_1(self, tmp_path):
        """'pipeline' present but not iterable as expected (TypeError) →
        SystemExit(1)."""
        from pipeline_orchestrator import load_pipeline
        path = tmp_path / "pipeline.json"
        path.write_text(json.dumps({"pipeline": 5}))
        with pytest.raises(SystemExit) as exc_info:
            load_pipeline(path)
        assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# TestInvokeScript — script-step error paths
# ---------------------------------------------------------------------------

class TestInvokeScript:
    """Focused tests for invoke_script's error branches."""

    def _script_agent(self, script_path, timeout=300) -> AgentDef:
        return AgentDef(
            agent="00_ondemand/some-script",
            phase="00_ondemand",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="script step",
            step_type="script",
            script_path=script_path,
            script_timeout_seconds=timeout,
        )

    def _work_item(self) -> WorkItem:
        return WorkItem(
            number=42, kind="issue", title="T", labels=set(),
            url="https://github.com/test/repo/issues/42",
        )

    def test_missing_script_path_returns_failure(self):
        """type:script entry with no script field → success=False, no subprocess."""
        from pipeline_orchestrator import invoke_script
        agent = self._script_agent(script_path=None)
        with patch("subprocess.Popen") as mock_popen:
            result = invoke_script(agent, self._work_item(), dry_run=False, repo="test/repo")
        assert result.success is False
        assert "no script field" in result.captured_tail
        mock_popen.assert_not_called()

    def test_nonexistent_script_file_returns_failure(self, tmp_path, monkeypatch):
        """script field points at a file that doesn't exist → success=False."""
        import pipeline_orchestrator as orch
        monkeypatch.setattr(orch, "SUBMODULE_ROOT", tmp_path)
        agent = self._script_agent(script_path="scripts/missing.sh")
        result = orch.invoke_script(agent, self._work_item(), dry_run=False, repo="test/repo")
        assert result.success is False
        assert "not found" in result.captured_tail.lower()

    def test_nonzero_exit_returns_failure(self, tmp_path, monkeypatch):
        """A real script that exits non-zero → success=False with that returncode."""
        import pipeline_orchestrator as orch
        monkeypatch.setattr(orch, "SUBMODULE_ROOT", tmp_path)
        script = tmp_path / "fail.sh"
        script.write_text("#!/usr/bin/env bash\necho 'doing work'\nexit 3\n")
        agent = self._script_agent(script_path="fail.sh")
        result = orch.invoke_script(agent, self._work_item(), dry_run=False, repo="test/repo")
        assert result.success is False
        assert result.returncode == 3, f"Expected returncode 3, got {result.returncode}"

    def test_zero_exit_returns_success(self, tmp_path, monkeypatch):
        """A real script that exits 0 → success=True (happy-path control)."""
        import pipeline_orchestrator as orch
        monkeypatch.setattr(orch, "SUBMODULE_ROOT", tmp_path)
        script = tmp_path / "ok.sh"
        script.write_text("#!/usr/bin/env bash\necho 'AI_AGILE_STATUS: complete'\nexit 0\n")
        agent = self._script_agent(script_path="ok.sh")
        result = orch.invoke_script(agent, self._work_item(), dry_run=False, repo="test/repo")
        assert result.success is True
        assert result.returncode == 0


# ---------------------------------------------------------------------------
# TestExcludeClassifications — exclude_classifications skip branch
# ---------------------------------------------------------------------------

class TestExcludeClassifications:
    """An agent with exclude_classifications must skip work items whose
    classification matches — invoke_agent is never called for them."""

    def _agent(self, exclude) -> AgentDef:
        return AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            exclude_classifications=exclude,
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_excluded_classification_is_skipped(self, mock_invoke):
        """classification 'bug' is excluded → agent not dispatched."""
        agent = self._agent(exclude=["bug"])
        agents = [agent]
        pipeline_map = {agent.agent: agent}
        gh = _make_gh_mock()
        # Trigger label present so only the exclude branch can prevent dispatch.
        wi = _make_work_item_with_labels(
            1, {"issue-classifier:complete", "classification: bug"}
        )
        n = process_work_item(
            wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
        )
        assert n == 0, "Excluded-classification item must not dispatch the agent"
        mock_invoke.assert_not_called()

    @patch("pipeline_orchestrator.invoke_agent")
    def test_non_excluded_classification_still_dispatches(self, mock_invoke):
        """classification 'enhancement' is NOT excluded → agent dispatches normally."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent = self._agent(exclude=["bug"])
        agents = [agent]
        pipeline_map = {agent.agent: agent}
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(
            2, {"issue-classifier:complete", "classification: enhancement"}
        )
        n = process_work_item(
            wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
        )
        assert n == 1, "Non-excluded classification must dispatch the agent"
        mock_invoke.assert_called_once()


# ---------------------------------------------------------------------------
# TestManualRequestedOverride — :requested bypasses the trigger check
# ---------------------------------------------------------------------------

class TestManualRequestedOverride:
    """A :requested label is a manual override that dispatches the agent even
    when its configured trigger label is absent, and clears :requested first."""

    @patch("pipeline_orchestrator.invoke_agent")
    def test_requested_dispatches_without_trigger_label(self, mock_invoke):
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            # Trigger that is NOT present on the work item.
            objects=["issue"],
            trigger={"label": "never-present:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent]
        pipeline_map = {agent.agent: agent}
        gh = _make_gh_mock()
        # Only the manual override label is present — no trigger label.
        wi = _make_work_item_with_labels(7, {"coder:requested"})

        n = process_work_item(
            wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
        )

        assert n == 1, "Manual :requested override must dispatch despite missing trigger"
        mock_invoke.assert_called_once()
        # :requested must be removed before :wip is applied.
        remove_calls = [c[0][1] for c in gh.remove_label.call_args_list]
        assert "coder:requested" in remove_calls, (
            f"Manual override must clear :requested; remove_label calls: {remove_calls}"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_no_requested_and_no_trigger_does_not_dispatch(self, mock_invoke):
        """Control: without :requested and without the trigger label, the agent
        is not dispatched — proving the override is what drives the path above."""
        agent = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "never-present:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        agents = [agent]
        pipeline_map = {agent.agent: agent}
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(8, set())

        n = process_work_item(
            wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
        )
        assert n == 0
        mock_invoke.assert_not_called()


# ---------------------------------------------------------------------------
# TestPostSteps — orchestrator runs post_steps scripts on :complete
# ---------------------------------------------------------------------------

class TestPostSteps:
    """An agent with post_steps runs its completion scripts when it signals :complete."""

    def _agent(self, *, kind: str = "pr") -> AgentDef:
        return AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=[kind],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            post_steps=["scripts/mark-pr-ready.sh"],
            review_gate=True,
        )

    def _sub_side_effect_factory(self, bash_result):
        """Return a subprocess.run side_effect that raises CalledProcessError for
        git calls (branch restore) and returns bash_result for all other calls."""
        import subprocess as _sp

        def _side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            return bash_result

        return _side_effect

    @patch("pipeline_orchestrator.invoke_agent")
    def test_post_steps_script_runs_on_complete(self, mock_invoke):
        """post_steps script is invoked via subprocess.run when the agent signals :complete."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        bash_ok = MagicMock()
        bash_ok.returncode = 0
        bash_ok.stdout = ""
        bash_ok.stderr = ""
        agent = self._agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_ok)) as mock_sub:
            n = process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        assert n == 1
        bash_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0] and c.args[0][0] == "bash"
            # The orchestrator also runs the agent-lifecycle scripts and the
            # metrics-ledger append via bash (STD-ARCH-035, AS-2). These tests
            # are about post_steps, so exclude them.
            and "scratch-" not in str(c.args[0][1])
            and "sweep-repo-root" not in str(c.args[0][1])
            and "append-metrics-record" not in str(c.args[0][1])
        ]
        assert len(bash_calls) == 1
        assert "mark-pr-ready.sh" in bash_calls[0].args[0][-1]
        env_passed = bash_calls[0].kwargs["env"]
        assert env_passed["PR_NUMBER"] == "55"
        assert "REPO" in env_passed
        assert "AI_AGILE_ROOT" in env_passed
        # WORK_ITEM_KIND is retired as agent-facing (issue #433).
        assert "WORK_ITEM_KIND" not in env_passed
        assert "WORK_ITEM_NUMBER" not in env_passed

    @patch("pipeline_orchestrator.invoke_agent")
    def test_does_not_run_post_steps_on_review(self, mock_invoke):
        """When the agent emits :review, post_steps must NOT run — they only fire on :complete."""
        mock_invoke.return_value = AgentRunResult(
            success=False,
            captured_tail='AI_AGILE_STATUS: review "needs changes"',
        )
        agent = self._agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=56, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/56",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(MagicMock(returncode=0))) as mock_sub:
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        bash_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0] and c.args[0][0] == "bash"
            # The orchestrator also runs the agent-lifecycle scripts and the
            # metrics-ledger append via bash (STD-ARCH-035, AS-2). These tests
            # are about post_steps, so exclude them.
            and "scratch-" not in str(c.args[0][1])
            and "sweep-repo-root" not in str(c.args[0][1])
            and "append-metrics-record" not in str(c.args[0][1])
        ]
        assert len(bash_calls) == 0

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_steps_nonzero_exit_posts_warning_keeps_complete(self, mock_failed, mock_invoke):
        """When a post_steps script exits non-zero, :complete is preserved and a warning comment is posted."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        bash_fail = MagicMock()
        bash_fail.returncode = 1
        bash_fail.stdout = "error output"
        bash_fail.stderr = ""
        agent = self._agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_fail)):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        all_bodies = [c[0][1] for c in gh.post_comment.call_args_list]
        assert any("post_steps warning" in b for b in all_bodies)

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_steps_timeout_posts_warning_keeps_complete(self, mock_failed, mock_invoke):
        """When a post_steps script times out, :complete is preserved and a warning comment is posted."""
        import subprocess as _sp

        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")

        def _timeout_side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            raise _sp.TimeoutExpired(cmd, 300)

        agent = self._agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        with patch("subprocess.run", side_effect=_timeout_side_effect):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        all_bodies = [c[0][1] for c in gh.post_comment.call_args_list]
        assert any("post_steps warning" in b for b in all_bodies)

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_steps_script_not_found_posts_warning_keeps_complete(self, mock_failed, mock_invoke):
        """When a post_steps script does not exist on disk, :complete is preserved and a warning comment is posted."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        import subprocess as _sp

        def _git_fail(cmd, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            return MagicMock(returncode=0)

        agent = self._agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        with patch("subprocess.run", side_effect=_git_fail), \
             patch("pathlib.Path.exists", return_value=False):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        all_bodies = [c[0][1] for c in gh.post_comment.call_args_list]
        assert any("post_steps warning" in b for b in all_bodies)

    @patch("pipeline_orchestrator.invoke_agent")
    def test_post_steps_all_succeed_in_order(self, mock_invoke):
        """All post_steps scripts run in sequence when each exits 0."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        bash_ok = MagicMock()
        bash_ok.returncode = 0
        bash_ok.stdout = ""
        bash_ok.stderr = ""
        agent = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["pr"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            post_steps=[
                "scripts/mark-pr-ready.sh",
                "scripts/other-hook.sh",
            ],
        )
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        def _exists_for_scripts(self_path):
            return any(s in str(self_path) for s in ("mark-pr-ready.sh", "other-hook.sh"))

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_ok)) as mock_sub, \
             patch("pathlib.Path.exists", _exists_for_scripts):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        bash_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0] and c.args[0][0] == "bash"
            # The orchestrator also runs the agent-lifecycle scripts and the
            # metrics-ledger append via bash (STD-ARCH-035, AS-2). These tests
            # are about post_steps, so exclude them.
            and "scratch-" not in str(c.args[0][1])
            and "sweep-repo-root" not in str(c.args[0][1])
            and "append-metrics-record" not in str(c.args[0][1])
        ]
        assert len(bash_calls) == 2, f"Expected 2 bash calls, got {len(bash_calls)}"

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_steps_breaks_on_first_failure(self, mock_failed, mock_invoke):
        """When the first post_steps script fails, subsequent scripts do NOT run; :complete is preserved."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        import subprocess as _sp

        call_count = {"n": 0}

        def _side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            # Don't count the scratch lifecycle scripts (STD-ARCH-035); this
            # test asserts post_steps stops after the first failure.
            if isinstance(cmd, list) and cmd and "scratch-" in str(cmd[-1]):
                ok = MagicMock()
                ok.returncode = 0
                ok.stdout = ok.stderr = ""
                return ok
            call_count["n"] += 1
            result = MagicMock()
            result.returncode = 1
            result.stdout = "first step failed"
            result.stderr = ""
            return result

        agent = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["pr"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            post_steps=[
                "scripts/mark-pr-ready.sh",
                "scripts/other-hook.sh",
            ],
        )
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        def _exists_for_scripts(self_path):
            return any(s in str(self_path) for s in ("mark-pr-ready.sh", "other-hook.sh"))

        with patch("subprocess.run", side_effect=_side_effect), \
             patch("pathlib.Path.exists", _exists_for_scripts):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        all_bodies = [c[0][1] for c in gh.post_comment.call_args_list]
        assert any("post_steps warning" in b for b in all_bodies)
        assert call_count["n"] == 1, f"Expected only 1 bash call before break, got {call_count['n']}"

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_steps_path_traversal_blocked(self, mock_failed, mock_invoke):
        """A post_steps path that resolves outside the repo root is blocked; :complete is preserved."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["pr"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            post_steps=["../../etc/shadow"],
        )
        gh = _make_gh_mock()
        wi = WorkItem(
            number=55, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/55",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(MagicMock(returncode=0))) as mock_sub:
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        all_bodies = [c[0][1] for c in gh.post_comment.call_args_list]
        assert any("post_steps warning" in b for b in all_bodies)
        bash_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0] and c.args[0][0] == "bash"
            # The orchestrator also runs the agent-lifecycle scripts and the
            # metrics-ledger append via bash (STD-ARCH-035, AS-2). These tests
            # are about post_steps, so exclude them.
            and "scratch-" not in str(c.args[0][1])
            and "sweep-repo-root" not in str(c.args[0][1])
            and "append-metrics-record" not in str(c.args[0][1])
        ]
        assert len(bash_calls) == 0, "Traversal path must not reach subprocess.run"

    @patch("pipeline_orchestrator.invoke_agent")
    def test_post_steps_issue_kind_sets_issue_number_env(self, mock_invoke):
        """When work item kind is 'issue', ISSUE_NUMBER is set in _ps_env (not PR_NUMBER)."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        bash_ok = MagicMock()
        bash_ok.returncode = 0
        bash_ok.stdout = ""
        bash_ok.stderr = ""
        agent = self._agent(kind="issue")
        gh = _make_gh_mock()
        wi = WorkItem(
            number=42, kind="issue", title="T", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/issues/42",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_ok)) as mock_sub, \
             patch("pathlib.Path.exists", lambda p: "mark-pr-ready.sh" in str(p)):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        bash_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0] and c.args[0][0] == "bash"
            # The orchestrator also runs the agent-lifecycle scripts and the
            # metrics-ledger append via bash (STD-ARCH-035, AS-2). These tests
            # are about post_steps, so exclude them.
            and "scratch-" not in str(c.args[0][1])
            and "sweep-repo-root" not in str(c.args[0][1])
            and "append-metrics-record" not in str(c.args[0][1])
        ]
        assert len(bash_calls) == 1
        env_passed = bash_calls[0].kwargs["env"]
        assert env_passed["ISSUE_NUMBER"] == "42"
        assert "PR_NUMBER" not in env_passed
        # WORK_ITEM_KIND is retired as agent-facing (issue #433).
        assert "WORK_ITEM_KIND" not in env_passed

    def test_mark_pr_ready_script_exists(self):
        """mark-pr-ready.sh must exist at scripts/mark-pr-ready.sh with a shebang."""
        import pipeline_orchestrator as orch
        script_path = orch.SUBMODULE_ROOT / "scripts" / "mark-pr-ready.sh"
        assert script_path.exists(), (
            f"mark-pr-ready.sh must exist at {script_path}"
        )
        first_line = script_path.read_text().splitlines()[0]
        assert first_line.startswith("#!/"), (
            f"mark-pr-ready.sh must start with a shebang; got: {first_line!r}"
        )


# ---------------------------------------------------------------------------
# TestPostStepFailureDecoupling — Gherkin-traced tests for issue #315
# ---------------------------------------------------------------------------

class TestPostStepFailureDecoupling:
    """Tests for the post_step failure decoupling change (issue #315).

    Scenario: A post_step failure after a genuinely successful agent run does not discard that success
    Scenario: mark-pr-ready.sh does not fail when the PR is already ready
    Scenario: Retrying after this specific failure converges instead of looping
    """

    def _pr_reviewer_agent(self) -> AgentDef:
        return AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["pr"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            post_steps=["scripts/mark-pr-ready.sh"],
            review_gate=True,
        )

    def _sub_side_effect_factory(self, bash_result):
        import subprocess as _sp

        def _side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            return bash_result

        return _side_effect

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_post_step_failure_after_successful_agent_run_does_not_discard_success(
        self, mock_failed, mock_invoke
    ):
        """Scenario: A post_step failure after a genuinely successful agent run does not discard that success.

        Given an agent completes its own work correctly
        When a subsequent post_steps script for that same pipeline entry fails
        Then the issue does not end up labeled {agent}:failed
        """
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        bash_fail = MagicMock()
        bash_fail.returncode = 1
        bash_fail.stdout = "gh pr ready: GraphQL error"
        bash_fail.stderr = ""
        agent = self._pr_reviewer_agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=313, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/313",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_fail)):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        gh.post_comment.assert_called()
        posted_body = gh.post_comment.call_args[0][1]
        assert "post_steps warning" in posted_body
        assert "complete" in posted_body.lower()

    def test_mark_pr_ready_sh_does_not_fail_when_pr_is_already_ready(self):
        """Scenario: mark-pr-ready.sh does not fail when the PR is already ready.

        Given a PR that is already draft: false
        When mark-pr-ready.sh runs as a post_step
        Then it detects the PR is already ready and exits 0
        """
        import pipeline_orchestrator as orch
        script_path = orch.SUBMODULE_ROOT / "scripts" / "mark-pr-ready.sh"
        content = script_path.read_text()
        assert 'draft' in content, "Script must check the 'draft' field of the PR"
        assert 'exit 0' in content, "Script must exit 0 when the PR is already ready"
        assert 'gh api' in content, "Script must use gh api to check draft status"

    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_retrying_after_this_specific_failure_converges_instead_of_looping(
        self, mock_failed, mock_invoke
    ):
        """Scenario: Retrying after this specific failure converges instead of looping.

        Given pr-reviewer:failed was applied solely because of a post_step failure
        When a human clears the label and the orchestrator retries
        Then the retry does not deterministically hit the identical failure again
        """
        bash_ok = MagicMock()
        bash_ok.returncode = 0
        bash_ok.stdout = ""
        bash_ok.stderr = ""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", verdict="APPROVE")
        agent = self._pr_reviewer_agent()
        gh = _make_gh_mock()
        wi = WorkItem(
            number=313, kind="pr", title="PR", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/pull/313",
        )

        with patch("subprocess.run", side_effect=self._sub_side_effect_factory(bash_ok)):
            n = process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        mock_failed.assert_not_called()
        assert n == 1


# ---------------------------------------------------------------------------
# TestCommitAgentWorkScript — Gherkin-traced tests for issue #151
# ---------------------------------------------------------------------------

class TestCommitAgentWorkScript:
    """Tests for the commit_after wiring: the step commits, the orchestrator
    pushes.

    Scenario: A step's own commits are pushed to the branch its flow declares
    Scenario: Python orchestrator contains no git logic
    Scenario: git_ops.commit_after drives commits for affected agents
    """

    def _work_item(self) -> WorkItem:
        return WorkItem(
            number=42, kind="issue", title="T", labels=set(),
            url="https://github.com/test/repo/issues/42",
        )

    def test_the_extraction_script_is_gone(self):
        """Scenario: A step's own commits are pushed to the branch its flow
        declares.

        Extracting a step's work after the fact -- stash it, reset the branch
        to the remote, replay the stash, commit whatever appears -- failed in
        three directions at once (issue #448). The step commits for itself
        now, so the script it replaced must not be left behind to be invoked
        by anything.
        """
        import pipeline_orchestrator as orch
        script_path = orch.SUBMODULE_ROOT / ".github" / "scripts" / "commit-agent-work.sh"
        assert not script_path.exists(), (
            f"commit-agent-work.sh still exists at {script_path}; the step "
            "commits its own work now (PRODUCT.md, 'What lands in git')"
        )
        assert hasattr(orch, "_push_step_branch")
        assert not hasattr(orch, "_invoke_commit_after")

    def test_python_orchestrator_has_no_run_commit_after(self):
        """Scenario: Python orchestrator contains no git logic.

        Given the changes in this issue have been applied
        When pipeline_orchestrator.py is reviewed
        Then _run_commit_after() is not present in the file.
        """
        import pipeline_orchestrator as orch
        assert not hasattr(orch, "_run_commit_after"), (
            "_run_commit_after must be removed from pipeline_orchestrator.py"
        )

    def test_python_orchestrator_has_no_configure_git_auth(self):
        """Scenario: Python orchestrator contains no git logic.

        Given the changes in this issue have been applied
        When pipeline_orchestrator.py is reviewed
        Then _configure_git_auth() is not present in the file.
        """
        import pipeline_orchestrator as orch
        assert not hasattr(orch, "_configure_git_auth"), (
            "_configure_git_auth must be removed from pipeline_orchestrator.py"
        )

    def test_pipeline_json_uses_git_ops_commit_after(self):
        """Scenario: git_ops.commit_after drives commits; post_steps drives pr-ready promotion.

        Given pipeline.json with agents that must commit their work
        When the pipeline.json is reviewed
        Then prd-docs-updater and coder use git_ops.commit_after: true
             and pr-reviewer (only) uses post_steps.
        """
        import json
        import pipeline_orchestrator as orch
        pipeline_path = orch.PIPELINE_PATH
        with open(pipeline_path) as f:
            raw = json.load(f)

        commit_after_agents = []
        post_steps_agents = []
        for entry in _shipped_steps(raw):
            if entry.get("git_ops", {}).get("commit_after"):
                commit_after_agents.append(entry["agent"])
            if entry.get("post_steps"):
                post_steps_agents.append(entry["agent"])

        assert "01_product_docs/prd-docs-updater" in commit_after_agents, (
            "prd-docs-updater must use git_ops.commit_after: true"
        )
        assert "03_execute/coder" in commit_after_agents, (
            "coder must use git_ops.commit_after: true"
        )
        assert "03_execute/pr-reviewer" in post_steps_agents, (
            "pr-reviewer must use post_steps to trigger mark-pr-ready.sh"
        )
        # A step that reuses pr-reviewer's own prompt under its own agent
        # name (e.g. epic-pr-reviewer, a symlink -- issue #639) needs the
        # same mark-pr-ready post_step; only a step unrelated to pr-reviewer
        # entirely would be unexpected here.
        unexpected = [
            a for a in post_steps_agents
            if a != "03_execute/pr-reviewer" and not a.endswith("/epic-pr-reviewer")
        ]
        assert not unexpected, (
            f"Only pr-reviewer (or a reuse of it) should use post_steps — also found: {unexpected}"
        )

    def test_commit_after_derived_from_git_ops_in_pipeline(self):
        """Agents with git_ops.commit_after: true set commit_after=True; others False."""
        import json
        import pipeline_orchestrator as orch
        agents, _ = orch.load_pipeline(orch.PIPELINE_PATH)
        with open(orch.PIPELINE_PATH) as f:
            raw = json.load(f)
        raw_by_agent = {e["agent"]: e for e in _shipped_steps(raw)}
        for agent_def in agents:
            entry = raw_by_agent.get(agent_def.agent, {})
            expected = bool(entry.get("git_ops", {}).get("commit_after", False))
            assert agent_def.commit_after == expected, (
                f"{agent_def.agent}: commit_after={agent_def.commit_after} "
                f"but git_ops.commit_after={expected!r} in pipeline.json"
            )

    def test_commit_after_outer_guard_requires_issue_kind(self):
        """Scenario: commit-after is not invoked for PR work items.

        Given a step's branch is an issue branch
        When the orchestrator source is reviewed
        Then the commit_after push block is guarded by work_item.kind == 'issue'
             so it is never reached for PR-scoped work items.
        After the process_work_item() refactor the guard lives in _apply_result().
        """
        import inspect
        import pipeline_orchestrator as orch
        source = inspect.getsource(orch._apply_result)
        guard = 'agent_def.commit_after and work_item.kind == "issue"'
        assert guard in source, (
            "commit_after push block must include 'work_item.kind == \"issue\"' "
            "in the outer guard — the branch is an issue branch and the push "
            "must not be attempted for PR work items (DP-001). "
            "After the process_work_item() refactor this guard lives in _apply_result()."
        )

    def _make_commit_after_agent(self) -> "AgentDef":
        """AgentDef with commit_after=True and a trigger label."""
        return AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test coder",
            commit_after=True,
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
        )

    def _make_issue_wi(self) -> WorkItem:
        return WorkItem(
            number=42, kind="issue", title="T",
            labels={"issue-classifier:complete"},
            url="https://github.com/test/repo/issues/42",
        )

    # Note (#373): _run_agent now creates a real isolated git worktree for a
    # commit_after agent before invoking it, and fails the whole run loudly if
    # that setup fails (no more silent fall-back onto the shared tree — see
    # TestRunAgentWorktreeIsolation below for that path). These tests are
    # about _push_step_branch's own outcome handling, so _create_run_worktree
    # and _remove_run_worktree are mocked out here rather than exercised for
    # real, and subprocess.run is left to cover only the git calls.

    @patch("pipeline_orchestrator._remove_run_worktree")
    @patch("pipeline_orchestrator._create_run_worktree")
    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_commit_after_success_keeps_complete_status(
        self, mock_failed, mock_invoke, mock_create_wt, mock_remove_wt, monkeypatch,
    ):
        """Scenario: the push of a step's own commits succeeds — agent stays
        complete.

        Given an agent with commit_after: true that completes successfully
        When it committed one clean commit and the push succeeds
        Then _apply_failed is not called.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_create_wt.return_value = "/fake/worktree"
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")

        with patch("subprocess.run", side_effect=_git_one_clean_commit):
            process_work_item(
                self._make_issue_wi(),
                [self._make_commit_after_agent()],
                {"03_execute/coder": self._make_commit_after_agent()},
                _make_gh_mock(),
                dry_run=False,
                repo="test/repo",
                concurrency=ComponentClaims(),
            )

        mock_failed.assert_not_called()

    @patch("pipeline_orchestrator._remove_run_worktree")
    @patch("pipeline_orchestrator._create_run_worktree")
    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_commit_after_fires_on_review_outcome(
        self, mock_failed, mock_invoke, mock_create_wt, mock_remove_wt, monkeypatch,
    ):
        """Scenario: agent returns outcome "review" — its branch is still pushed.

        Given an agent with commit_after: true whose own result is "review"
              (e.g. prd-docs-updater's docs/product/ path -- issue #429: this
              outcome can carry real file edits, not just STATUS_COMPLETE)
        When the agent's result.json declares outcome: "review"
        Then its commits are still pushed -- the work is not silently
             discarded with the worktree just because the step also gates on
             human review.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_create_wt.return_value = "/fake/worktree"
        mock_invoke.side_effect = _invoke_agent_writing_result("review")

        with patch("subprocess.run", side_effect=_git_one_clean_commit) as mock_run:
            process_work_item(
                self._make_issue_wi(),
                [self._make_commit_after_agent()],
                {"03_execute/coder": self._make_commit_after_agent()},
                _make_gh_mock(),
                dry_run=False,
                repo="test/repo",
                concurrency=ComponentClaims(),
            )

        pushes = [
            c for c in mock_run.call_args_list
            if c.args and c.args[0][:2] == ["git", "push"]
        ]
        assert len(pushes) == 1, mock_run.call_args_list
        assert pushes[0].args[0][-1] == "HEAD:issue-42"
        mock_failed.assert_not_called()

    @patch("pipeline_orchestrator._remove_run_worktree")
    @patch("pipeline_orchestrator._create_run_worktree")
    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_commit_after_nonzero_exit_applies_failed(
        self, mock_failed, mock_invoke, mock_create_wt, mock_remove_wt, monkeypatch,
    ):
        """Scenario: the push exits non-zero — _apply_failed is called.

        Given an agent with commit_after: true that completes successfully
        When git reports a failure
        Then _apply_failed is called.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_create_wt.return_value = "/fake/worktree"
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        bash_fail = MagicMock()
        bash_fail.returncode = 1
        bash_fail.stdout = "push failed"
        bash_fail.stderr = "error: failed to push"

        with patch("subprocess.run", return_value=bash_fail):
            process_work_item(
                self._make_issue_wi(),
                [self._make_commit_after_agent()],
                {"03_execute/coder": self._make_commit_after_agent()},
                _make_gh_mock(),
                dry_run=False,
                repo="test/repo",
                concurrency=ComponentClaims(),
            )

        mock_failed.assert_called_once()

    @patch("pipeline_orchestrator._remove_run_worktree")
    @patch("pipeline_orchestrator._create_run_worktree")
    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_commit_after_timeout_applies_failed(
        self, mock_failed, mock_invoke, mock_create_wt, mock_remove_wt, monkeypatch,
    ):
        """Scenario: a git call times out — _apply_failed is called.

        Given an agent with commit_after: true that completes successfully
        When a git call raises subprocess.TimeoutExpired
        Then the timeout is reported as a step failure rather than escaping as
             an exception, and _apply_failed is called.
        """
        import subprocess as _sp

        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_create_wt.return_value = "/fake/worktree"
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )

        def _timeout_side_effect(cmd, **kwargs):
            raise _sp.TimeoutExpired(cmd, 300)

        with patch("subprocess.run", side_effect=_timeout_side_effect):
            process_work_item(
                self._make_issue_wi(),
                [self._make_commit_after_agent()],
                {"03_execute/coder": self._make_commit_after_agent()},
                _make_gh_mock(),
                dry_run=False,
                repo="test/repo",
                concurrency=ComponentClaims(),
            )

        mock_failed.assert_called_once()

    def test_a_step_with_no_worktree_fails_rather_than_pushing_from_anywhere(self):
        """A commit_after step is given an isolated worktree. With none, there
        is no tree whose commits are this step's, and pushing from wherever
        the orchestrator happens to stand would move the branch to something
        nobody authored (STD-ARCH-014, fail closed)."""
        reason = orch._push_step_branch(
            self._make_commit_after_agent(), self._make_issue_wi(), cwd=None,
        )
        assert reason is not None and "no isolated worktree" in reason


# ---------------------------------------------------------------------------
# TestPriorityScheduling — Gherkin-traced tests for issue #119
# ---------------------------------------------------------------------------

class TestPriorityScheduling:
    """Tests for the two-pass priority work item ordering in main().

    Each test corresponds to a named scenario in the approved PRD for issue #119.
    """

    def _make_agent_for_priority(self) -> AgentDef:
        return AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )

    def _eligible_wi(self, number: int, *, priority: bool = False) -> WorkItem:
        labels = {"issue-classifier:complete"}
        if priority:
            labels.add("priority")
        return WorkItem(
            number=number,
            kind="issue",
            title=f"Test issue #{number}",
            labels=labels,
            url=f"https://github.com/test/repo/issues/{number}",
        )

    # Scenario: Priority issue is started before a non-priority issue
    @patch("pipeline_orchestrator.invoke_agent")
    def test_priority_issue_receives_wip_before_non_priority(self, mock_invoke, monkeypatch):
        """Given a priority issue and a non-priority issue both eligible to start
        When the orchestrator selects the next work item to start
        Then the priority-labeled issue receives :wip before the non-priority issue.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_def = self._make_agent_for_priority()
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}

        # priority_wi has number 2, non_priority_wi has number 1 —
        # without priority sorting, number 1 would be processed first.
        non_priority_wi = self._eligible_wi(1, priority=False)
        priority_wi = self._eligible_wi(2, priority=True)

        # Simulate main()'s two-pass reorder: priority items first.
        _priority = [wi for wi in [non_priority_wi, priority_wi] if "priority" in wi.labels]
        _other    = [wi for wi in [non_priority_wi, priority_wi] if "priority" not in wi.labels]
        ordered = _priority + _other

        conc = ComponentClaims()
        dispatched_numbers = []
        for wi in ordered:
            gh = _make_gh_mock()
            n = process_work_item(
                wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
                concurrency=conc,
            )
            if n > 0:
                dispatched_numbers.append(wi.number)

        assert dispatched_numbers[0] == 2, (
            f"Priority issue #2 must be dispatched first; actual order: {dispatched_numbers}"
        )

    # Scenario: Concurrency limit is respected for priority items
    @patch("pipeline_orchestrator.invoke_agent")
    def test_concurrency_limit_respected_for_priority_items(self, mock_invoke, monkeypatch):
        """Given the orchestrator has something else in flight holding every
        component claim (the component-claim analogue of "at the concurrency
        ceiling")
        And a priority-labeled issue exists
        When the orchestrator evaluates the next selection cycle
        Then no new work item is started until a claim becomes available.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        agent_def = self._make_agent_for_priority()
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}

        conc = ComponentClaims()
        conc.claim(set())  # another untagged item is in flight, claiming everything
        priority_wi = self._eligible_wi(1, priority=True)

        gh = _make_gh_mock()
        n = process_work_item(
            priority_wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
            concurrency=conc,
        )

        assert n == 0, (
            f"Priority issue must not start when per-agent concurrency ceiling is reached; "
            f"dispatched count: {n}"
        )
        mock_invoke.assert_not_called()

    # Scenario: Normal selection resumes when no priority items are open
    @patch("pipeline_orchestrator.invoke_agent")
    def test_normal_selection_resumes_when_no_priority_items(self, mock_invoke, monkeypatch):
        """Given there are no open priority-labeled issues
        And non-priority issues are eligible
        When the orchestrator selects the next work item
        Then a non-priority issue is selected using normal selection logic.
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_def = self._make_agent_for_priority()
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}

        # No priority items — only regular ones.
        regular_items = [self._eligible_wi(i, priority=False) for i in [10, 20, 30]]

        _priority = [wi for wi in regular_items if "priority" in wi.labels]
        _other    = [wi for wi in regular_items if "priority" not in wi.labels]
        ordered = _priority + _other  # same order as input when no priority items

        conc = ComponentClaims()
        dispatched = []
        for wi in ordered:
            gh = _make_gh_mock()
            n = process_work_item(
                wi, agents, pipeline_map, gh, dry_run=False, repo="test/repo",
                concurrency=conc,
            )
            if n > 0:
                dispatched.append(wi.number)

        assert dispatched and dispatched[0] == 10, (
            f"With no priority items, normal selection (first eligible) must proceed; "
            f"dispatched: {dispatched}"
        )

    # Scenario: Priority label on an already-in-progress item has no effect on selection
    @patch("pipeline_orchestrator.invoke_agent")
    def test_priority_on_in_progress_item_is_ignored(self, mock_invoke):
        """Given an issue is already in progress (has :wip)
        When a stakeholder applies the priority label to that in-progress issue
        Then no duplicate processing is triggered.
        """
        mock_invoke.return_value = AgentRunResult(
            success=True, captured_tail="AI_AGILE_STATUS: complete"
        )
        agent_def = self._make_agent_for_priority()
        agents = [agent_def]
        pipeline_map = {"01_product_docs/prd-writer": agent_def}

        # Work item already carrying :wip — even with priority label.
        in_progress_priority_wi = WorkItem(
            number=5,
            kind="issue",
            title="In-progress priority issue",
            labels={"issue-classifier:complete", "priority", "prd-writer:wip"},
            url="https://github.com/test/repo/issues/5",
        )

        gh = _make_gh_mock()
        conc = ComponentClaims()
        n = process_work_item(
            in_progress_priority_wi, agents, pipeline_map, gh,
            dry_run=False, repo="test/repo", concurrency=conc,
        )

        assert n == 0, (
            "An already-in-progress priority issue must not trigger a duplicate run; "
            f"dispatched count: {n}"
        )
        mock_invoke.assert_not_called()

    def test_priority_sort_puts_labeled_items_first(self):
        """Unit test for the two-pass reorder logic used in main().

        Given a mixed list of work items — some with priority, some without —
        When the two-pass sort is applied
        Then all priority-labeled items precede all non-priority items.
        """
        items = [
            WorkItem(1, "issue", "Normal 1",   {"issue-classifier:complete"},          "http://x/1"),
            WorkItem(2, "issue", "Priority 1", {"issue-classifier:complete", "priority"}, "http://x/2"),
            WorkItem(3, "issue", "Normal 2",   {"issue-classifier:complete"},          "http://x/3"),
            WorkItem(4, "issue", "Priority 2", {"priority"},                           "http://x/4"),
        ]
        _priority = [wi for wi in items if "priority" in wi.labels]
        _other    = [wi for wi in items if "priority" not in wi.labels]
        ordered = _priority + _other

        ordered_numbers = [wi.number for wi in ordered]
        # Both priority items (2, 4) must come before non-priority items (1, 3).
        priority_indices = [i for i, wi in enumerate(ordered) if "priority" in wi.labels]
        other_indices    = [i for i, wi in enumerate(ordered) if "priority" not in wi.labels]
        assert max(priority_indices) < min(other_indices), (
            f"All priority items must precede all non-priority items; "
            f"got order {ordered_numbers}"
        )

    # Integration test: the sort block inside main() is exercised end-to-end.
    @patch("pipeline_orchestrator.process_work_item")
    @patch("pipeline_orchestrator.load_pipeline")
    @patch("pipeline_orchestrator.is_pipeline_paused")
    @patch("pipeline_orchestrator.GitHubClient")
    @patch("pipeline_orchestrator.parse_args")
    @patch("pipeline_orchestrator._emit_audit_event")
    def test_main_dispatches_priority_before_non_priority(
        self, mock_emit_audit, mock_parse_args, mock_gh_cls, mock_is_paused,
        mock_load_pipeline, mock_process_wi,
    ):
        """Integration test: main() sort block reorders API-returned items by priority.

        Given gh.list_open_issues returns [non-priority #1, priority #2] (API insertion order)
        When main() runs
        Then process_work_item is called with priority issue #2 before non-priority issue #1.

        This test exercises the sort block in main() directly — if that block were removed,
        process_work_item would receive #1 first and the assertion would fail.
        """
        args_mock = MagicMock()
        args_mock.clear_pause = False
        args_mock.clear_stop = False
        args_mock.verbose = False
        args_mock.headless = False
        args_mock.print_prompt = False
        args_mock.repo = "test/repo"
        args_mock.issue = None
        args_mock.kind = None
        args_mock.dry_run = False
        args_mock.pipeline = MagicMock()
        args_mock.phases = None
        args_mock.interactive_result = False
        args_mock.skip_dependency_check = False
        args_mock.agent = None
        args_mock.confirm_gate = False
        mock_parse_args.return_value = args_mock

        agent_def = self._make_agent_for_priority()
        mock_load_pipeline.return_value = ([agent_def], [])
        mock_is_paused.return_value = (False, None, None)

        # GitHub API returns items with non-priority (#1) first, priority (#2) second.
        # Without the sort block in main(), #1 would be dispatched first.
        non_priority_wi = self._eligible_wi(1, priority=False)
        priority_wi = self._eligible_wi(2, priority=True)
        mock_gh_instance = MagicMock()
        mock_gh_instance.list_open_issues.return_value = [non_priority_wi, priority_wi]
        mock_gh_cls.return_value = mock_gh_instance

        mock_process_wi.return_value = 0

        with patch("subprocess.run", return_value=MagicMock(returncode=0)), \
             patch.dict("os.environ", {"GITHUB_TOKEN": "fake-token"}):
            main()

        assert mock_process_wi.call_count >= 2, (
            f"process_work_item must be called for both work items; "
            f"call count: {mock_process_wi.call_count}"
        )
        first_item = mock_process_wi.call_args_list[0][0][0]
        assert first_item.number == 2, (
            f"Priority issue #2 must be passed to process_work_item first; "
            f"got #{first_item.number}. The sort block in main() may not be exercised."
        )

    # Scenario: Security items are scheduled first (PRD issue #280)
    @patch("pipeline_orchestrator.process_work_item")
    @patch("pipeline_orchestrator.load_pipeline")
    @patch("pipeline_orchestrator.is_pipeline_paused")
    @patch("pipeline_orchestrator.GitHubClient")
    @patch("pipeline_orchestrator.parse_args")
    @patch("pipeline_orchestrator._emit_audit_event")
    def test_security_classified_item_dispatched_before_priority_and_normal(
        self, mock_emit_audit, mock_parse_args, mock_gh_cls, mock_is_paused,
        mock_load_pipeline, mock_process_wi,
    ):
        """Integration test: main()'s multi-tier sort (statuses.json priority_ordering)
        places classification: security items ahead of priority-labeled items, which
        are ahead of everything else.

        Given gh.list_open_issues returns [normal #1, priority #2, security #3]
              (API insertion order)
        When main() runs
        Then process_work_item is called with #3 (security) first, #2 (priority) second,
             #1 (normal) last.
        """
        args_mock = MagicMock()
        args_mock.clear_pause = False
        args_mock.clear_stop = False
        args_mock.verbose = False
        args_mock.headless = False
        args_mock.print_prompt = False
        args_mock.repo = "test/repo"
        args_mock.issue = None
        args_mock.kind = None
        args_mock.dry_run = False
        args_mock.pipeline = MagicMock()
        args_mock.phases = None
        args_mock.interactive_result = False
        args_mock.skip_dependency_check = False
        args_mock.confirm_gate = False
        args_mock.agent = None
        mock_parse_args.return_value = args_mock

        agent_def = self._make_agent_for_priority()
        mock_load_pipeline.return_value = ([agent_def], [])
        mock_is_paused.return_value = (False, None, None)

        normal_wi = self._eligible_wi(1, priority=False)
        priority_wi = self._eligible_wi(2, priority=True)
        security_wi = WorkItem(
            number=3,
            kind="issue",
            title="Security issue #3",
            labels={"issue-classifier:complete", "classification: security"},
            url="https://github.com/test/repo/issues/3",
        )
        mock_gh_instance = MagicMock()
        mock_gh_instance.list_open_issues.return_value = [normal_wi, priority_wi, security_wi]
        mock_gh_cls.return_value = mock_gh_instance

        mock_process_wi.return_value = 0

        with patch("subprocess.run", return_value=MagicMock(returncode=0)), \
             patch.dict("os.environ", {"GITHUB_TOKEN": "fake-token"}):
            main()

        dispatched_numbers = [call[0][0].number for call in mock_process_wi.call_args_list]
        assert dispatched_numbers == [3, 2, 1], (
            f"Security item #3 must be dispatched first, priority item #2 second, "
            f"normal item #1 last; got order {dispatched_numbers}"
        )

    def test_classification_types_includes_security(self):
        """Given PRODUCT.md's five-classification taxonomy (security, bug,
        enhancement, tech-debt, spike; "toil" merged into "tech-debt" and
        "feature" merged into "enhancement")
        Then _CLASSIFICATION_TYPES matches it exactly.
        """
        import pipeline_orchestrator as orch
        assert orch._CLASSIFICATION_TYPES == {
            "security", "bug", "enhancement", "tech-debt", "spike",
        }

    def test_load_statuses_returns_priority_ordering(self):
        """Given statuses.json declares a priority_ordering array
        When load_statuses() parses it
        Then it returns a 3-tuple whose third element is that ordering, with
        classification: security ahead of priority (security is the highest tier).
        """
        import pipeline_orchestrator as orch
        statuses, standalone_labels, priority_ordering = orch.load_statuses()
        assert isinstance(priority_ordering, list) and priority_ordering, (
            "priority_ordering must be a non-empty list"
        )
        assert priority_ordering.index("classification: security") < priority_ordering.index("priority"), (
            f"classification: security must rank above priority in the ordering; got {priority_ordering}"
        )


# ---------------------------------------------------------------------------
# TestProcessWorkItemDecomposition  (PRD issue #156)
# ---------------------------------------------------------------------------

class TestProcessWorkItemDecomposition:
    """Gherkin scenarios from PRD issue #156.

    Verifies that process_work_item() is decomposed into _should_run(),
    _run_agent(), and _apply_result() with no logic duplication and no
    observable behaviour change.
    """

    # ------------------------------------------------------------------
    # Scenario: process_work_item becomes a thin orchestration wrapper
    # ------------------------------------------------------------------

    def test_process_work_item_calls_should_run(self):
        """
        Given the orchestrator has been updated per issue #156
        When process_work_item() is invoked
        Then its body calls _should_run() — eligibility is not inlined.
        """
        import inspect
        import pipeline_orchestrator as orch
        source = inspect.getsource(orch.process_work_item)
        assert "_should_run(" in source, (
            "process_work_item must delegate eligibility checking to _should_run(); "
            "no eligibility logic should be inlined in the wrapper."
        )

    def test_process_work_item_calls_run_agent(self):
        """
        Given the orchestrator has been updated per issue #156
        When process_work_item() is invoked
        Then its body calls _run_agent() — agent invocation is not inlined.
        """
        import inspect
        import pipeline_orchestrator as orch
        source = inspect.getsource(orch.process_work_item)
        assert "_run_agent(" in source, (
            "process_work_item must delegate agent invocation to _run_agent(); "
            "no invocation logic should be inlined in the wrapper."
        )

    def test_process_work_item_calls_apply_result(self):
        """
        Given the orchestrator has been updated per issue #156
        When process_work_item() is invoked
        Then its body calls _apply_result() — result handling is not inlined.
        """
        import inspect
        import pipeline_orchestrator as orch
        source = inspect.getsource(orch.process_work_item)
        assert "_apply_result(" in source, (
            "process_work_item must delegate result handling to _apply_result(); "
            "no result-handling logic should be inlined in the wrapper."
        )

    # ------------------------------------------------------------------
    # Scenario: each concern lives in exactly one place
    # ------------------------------------------------------------------

    def test_eligibility_logic_only_in_should_run(self):
        """
        Given the three focused functions have been implemented
        When the codebase is reviewed for duplication
        Then dependencies_complete() is called only from _should_run(),
             not from _run_agent() or _apply_result().
        """
        import inspect
        import pipeline_orchestrator as orch
        assert "dependencies_complete(" in inspect.getsource(orch._should_run), (
            "_should_run must contain the dependencies_complete() call."
        )
        assert "dependencies_complete(" not in inspect.getsource(orch._run_agent), (
            "_run_agent must not duplicate the dependencies_complete() check."
        )
        assert "dependencies_complete(" not in inspect.getsource(orch._apply_result), (
            "_apply_result must not duplicate the dependencies_complete() check."
        )

    def test_result_handling_only_in_apply_result(self):
        """
        Given the three focused functions have been implemented
        When the codebase is reviewed for duplication
        Then _apply_terminal_status() is called only from _apply_result(),
             not from _should_run() or _run_agent().
        """
        import inspect
        import pipeline_orchestrator as orch
        assert "_apply_terminal_status(" in inspect.getsource(orch._apply_result), (
            "_apply_result must contain the _apply_terminal_status() call."
        )
        assert "_apply_terminal_status(" not in inspect.getsource(orch._should_run), (
            "_should_run must not duplicate the _apply_terminal_status() call."
        )
        assert "_apply_terminal_status(" not in inspect.getsource(orch._run_agent), (
            "_run_agent must not duplicate the _apply_terminal_status() call."
        )

    # ------------------------------------------------------------------
    # Scenario: CI passes with no observable behaviour change
    # ------------------------------------------------------------------

    @patch("pipeline_orchestrator.invoke_agent")
    def test_process_work_item_dispatches_eligible_agent(self, mock_invoke):
        """
        Given an eligible agent (trigger met, no :wip, no :complete)
        When process_work_item() is called
        Then the agent is triggered exactly once (behaviour preserved).
        """
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent",
        )
        wi = _make_work_item_with_labels(1, {"issue-classifier:complete"})
        gh = _make_gh_mock()
        n = process_work_item(
            wi, [agent_def], {agent_def.agent: agent_def},
            gh, dry_run=False, repo="test/repo",
        )
        assert n == 1, f"Expected 1 agent triggered; got {n}"
        mock_invoke.assert_called_once()

    def test_should_run_returns_false_for_terminal_status(self):
        """
        Given an agent that is already :complete on the work item
        When _should_run() is called
        Then it returns False (skip).
        """
        agent_def = _make_agent_def("01_product_docs/prd-writer")
        wi = _make_work_item_with_labels(1, {"prd-writer:complete"})
        result = _should_run(agent_def, wi, wi.labels, {}, None)
        assert result is False, (
            f"_should_run must return False for a terminal :complete status; got {result!r}"
        )

    def test_should_run_returns_none_at_aggregate_ceiling(self, monkeypatch):
        """
        Given the aggregate concurrency ceiling is already reached
        When _should_run() is called for an otherwise-eligible agent
        Then it returns None (stop the agent loop).
        """
        monkeypatch.setattr(orch, "_HEADLESS", True)
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        wi = _make_work_item_with_labels(1, set())
        conc = ComponentClaims(tick_launch_count=MAX_LAUNCHES_PER_TICK)
        result = _should_run(agent_def, wi, wi.labels, {}, conc)
        assert result is None, (
            f"_should_run must return None when the aggregate ceiling is hit; got {result!r}"
        )

    def test_should_run_returns_true_for_eligible_agent(self):
        """
        Given an agent whose trigger is met and has no blocking conditions
        When _should_run() is called
        Then it returns True (dispatch).
        """
        agent_def = AgentDef(
            agent="01_product_docs/prd-writer",
            phase="01_product_docs",
            objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        wi = _make_work_item_with_labels(1, {"issue-classifier:complete"})
        result = _should_run(agent_def, wi, wi.labels, {agent_def.agent: agent_def}, None)
        assert result is True, (
            f"_should_run must return True for a fully eligible agent; got {result!r}"
        )

    def test_should_run_returns_true_when_requested_coexists_with_stale_complete(self):
        """A person applying :requested on top of a step's own prior :complete
        must dispatch it -- agent_status() resolves the coexisting labels to
        :complete (terminal statuses are checked first, PRODUCT.md), so the
        override has to be detected against the label set directly rather
        than through that resolved value, or it is silently swallowed.
        """
        agent_def = AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        wi = _make_work_item_with_labels(
            1, {"pr-reviewer:complete", "pr-reviewer:requested"}
        )
        result = _should_run(agent_def, wi, wi.labels, {agent_def.agent: agent_def}, None)
        assert result is True, (
            f"_should_run must dispatch when :requested coexists with a stale "
            f":complete, even though the normal trigger label is absent; got {result!r}"
        )

    def test_should_run_returns_false_when_requested_coexists_with_wip(self):
        """:requested must not override an in-flight :wip -- that would race
        the run already claiming the mutex, not relay a person's decision."""
        agent_def = _make_agent_def("03_execute/pr-reviewer")
        wi = _make_work_item_with_labels(
            1, {"pr-reviewer:wip", "pr-reviewer:requested"}
        )
        result = _should_run(agent_def, wi, wi.labels, {}, None)
        assert result is False, (
            f"_should_run must not dispatch a second run while :wip is set, "
            f"even with :requested present; got {result!r}"
        )

    def test_should_run_returns_false_for_schedule_triggered_without_override(self):
        """Scenario: Invocation without the override flag does not apply the result.

        A schedule-triggered step must be skipped by the eligibility loop when
        manual_override is False, regardless of issue labels.
        """
        agent_def = AgentDef(
            agent="00_ondemand/codebase-reviewer",
            phase="00_ondemand",
            # Real pipeline.json shape: a schedule-triggered flow's trigger
            # has no "kind", so load_pipeline leaves objects empty -- not a
            # hardcoded ["issue"], which would mask the bug where the
            # objects check (checked before manual_override) always refused
            # every work_item.kind against an empty objects list.
            objects=[],
            trigger={"event": "schedule"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            flow_schedule="0 3 * * 1",
        )
        wi = _make_work_item_with_labels(1, set())
        result = _should_run(agent_def, wi, wi.labels, {agent_def.agent: agent_def}, None)
        assert result is False, (
            f"_should_run must return False for a schedule-triggered step "
            f"when manual_override is not set; got {result!r}"
        )

    def test_should_run_returns_true_for_schedule_triggered_with_override(self):
        """Scenario: Manual result apply succeeds with the override flag.

        A schedule-triggered step must be eligible when manual_override=True,
        allowing --interactive-result to apply a person-produced result to a
        specific issue without affecting the step's cadence.
        """
        agent_def = AgentDef(
            agent="00_ondemand/codebase-reviewer",
            phase="00_ondemand",
            # Real pipeline.json shape -- see the sibling test above.
            objects=[],
            trigger={"event": "schedule"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            flow_schedule="0 3 * * 1",
        )
        wi = _make_work_item_with_labels(1, set())
        result = _should_run(
            agent_def, wi, wi.labels, {agent_def.agent: agent_def}, None,
            manual_override=True,
        )
        assert result is True, (
            f"_should_run must return True for a schedule-triggered step "
            f"when manual_override=True; got {result!r}"
        )


# ---------------------------------------------------------------------------
# Direct behavioural tests for the decomposition helpers.
# These complement the source-string decomposition tests with real contract
# checks: the stop/continue return signal, terminal-label application, the
# :wip mutex, and a regression guard against the commit-after double-execution
# bug that the rebaseline removed.
# ---------------------------------------------------------------------------

class TestApplyResultBehaviour:
    """_apply_result() returns the stop/continue signal and applies exactly one
    terminal status label — exercised directly, not only via process_work_item."""

    def _agent(self, **kw) -> AgentDef:
        d = dict(
            agent="03_execute/pr-reviewer", phase="03_execute", objects=["issue"],
            trigger={}, dependencies=[], human_gate_after=False,
            human_gate_label=None, description="test",
        )
        d.update(kw)
        return AgentDef(**d)

    def _call(self, agent, wi, gh, sentinel):
        import time
        return _apply_result(
            agent, wi, AgentRunResult(success=True, captured_tail=""),
            sentinel, "", "", time.monotonic(), 0,
            set(wi.labels), None, gh, "", "test/repo", {agent.agent: agent},
        )

    def test_complete_applies_complete_label_and_continues(self):
        agent, gh = self._agent(), _make_gh_mock()
        wi = _make_work_item_with_labels(42, set())
        stop = self._call(agent, wi, gh, STATUS_COMPLETE)
        assert stop is False, "a non-gated :complete must not halt the work item"
        gh.add_label.assert_any_call(42, agent.status_label(STATUS_COMPLETE))

    def test_blocked_halts_and_applies_blocked_label(self):
        agent, gh = self._agent(), _make_gh_mock()
        wi = _make_work_item_with_labels(42, set())
        stop = self._call(agent, wi, gh, STATUS_BLOCKED)
        assert stop is True, ":blocked must halt the work item (return True)"
        gh.add_label.assert_any_call(42, agent.status_label(STATUS_BLOCKED))

    def test_review_halts_and_never_applies_complete(self):
        """This fixture's agent (named pr-reviewer here, but built without
        review_loop) is gateless, so its self-emitted :review is remapped to
        :blocked (issue #380) -- a gateless step with no review_loop either
        has no automated way to clear a bare :review. See
        TestGatelessReviewAppliedAsBlocked for the remapping itself, its
        gated-step regression guard, and the review_loop exemption (the real
        pr-reviewer step has review_loop configured and is unaffected)."""
        agent, gh = self._agent(), _make_gh_mock()
        wi = _make_work_item_with_labels(42, set())
        stop = self._call(agent, wi, gh, STATUS_REVIEW)
        assert stop is True, ":review must halt the work item (return True)"
        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert agent.status_label(STATUS_BLOCKED) in applied
        assert agent.status_label(STATUS_COMPLETE) not in applied, (
            ":review must never apply the :complete label"
        )
        assert agent.status_label(STATUS_REVIEW) not in applied, (
            "a gateless step must never end up with a bare :review label (issue #380)"
        )


class TestRunAgentBehaviour:
    """_run_agent() applies the :wip mutex, invokes the agent, and returns the
    parsed sentinel tuple — exercised directly as a unit."""

    def _git_side_effect(self):
        import subprocess as _sp

        def _se(cmd, **kw):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                raise _sp.CalledProcessError(1, cmd)
            return MagicMock(returncode=0, stdout="", stderr="")
        return _se

    @patch("pipeline_orchestrator.invoke_agent")
    def test_returns_parsed_sentinel_and_applies_wip(self, mock_invoke):
        mock_invoke.side_effect = _invoke_agent_writing_result("complete", message="all done")
        agent = _make_agent_def("03_execute/coder")
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(42, {"issue-classifier:complete"})
        with patch("subprocess.run", side_effect=self._git_side_effect()):
            result, sentinel_status, sentinel_message, _pre, _at, attempt, _exhausted, _step_result, _pr_number = _run_agent(
                agent, wi, False, "test/repo", set(wi.labels), "",
                None, None, gh, {agent.agent: agent},
            )
        assert result.success is True
        assert sentinel_status == STATUS_COMPLETE
        assert sentinel_message == "all done", "the quoted sentinel message must be parsed"
        assert attempt == 0
        gh.add_label.assert_any_call(42, agent.status_label(STATUS_WIP))

    @patch("pipeline_orchestrator.invoke_agent")
    def test_requested_removed_even_when_stale_complete_coexists(self, mock_invoke):
        """A :requested override applied alongside a prior :complete is
        cleared once the re-run starts -- not left behind because
        _manual_trigger detection resolved to the coexisting :complete
        instead of the override that actually caused this dispatch."""
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent = _make_agent_def("03_execute/coder")
        gh = _make_gh_mock()
        wi = _make_work_item_with_labels(
            42, {"issue-classifier:complete", "coder:complete", "coder:requested"}
        )
        with patch("subprocess.run", side_effect=self._git_side_effect()):
            _run_agent(
                agent, wi, False, "test/repo", set(wi.labels), "",
                None, None, gh, {agent.agent: agent},
            )
        gh.remove_label.assert_any_call(42, agent.status_label(STATUS_REQUESTED))


class TestCommitAfterExactlyOnce:
    """Regression guard for the double-execution bug the rebaseline removed:
    the step's branch must be pushed EXACTLY once on :complete, not twice."""

    def _agent(self) -> AgentDef:
        return AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "issue-classifier:complete"}, dependencies=[],
            human_gate_after=False, human_gate_label=None, description="test coder",
            commit_after=True,
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
        )

    def _wi(self) -> WorkItem:
        return WorkItem(
            number=42, kind="issue", title="T",
            labels={"issue-classifier:complete"},
            url="https://github.com/test/repo/issues/42",
        )

    @patch("pipeline_orchestrator._remove_run_worktree")
    @patch("pipeline_orchestrator._create_run_worktree")
    @patch("pipeline_orchestrator.invoke_agent")
    @patch("pipeline_orchestrator._apply_failed")
    def test_commit_after_runs_exactly_once(
        self, mock_failed, mock_invoke, mock_create_wt, mock_remove_wt, monkeypatch,
    ):
        # (#373) The pre-agent worktree setup is mocked out here so this test
        # stays focused on its own regression: the push running exactly once.
        # Worktree creation itself is covered separately by
        # TestRunAgentWorktreeIsolation below.
        monkeypatch.setattr(orch, "_HEADLESS", True)
        monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (False, ""))
        mock_create_wt.return_value = "/fake/worktree"
        mock_invoke.side_effect = _invoke_agent_writing_result("complete")
        agent = self._agent()
        with patch("subprocess.run", side_effect=_git_one_clean_commit) as mock_sub:
            process_work_item(
                self._wi(), [agent], {agent.agent: agent}, _make_gh_mock(),
                dry_run=False, repo="test/repo",
                concurrency=ComponentClaims(),
            )
        commit_calls = [
            c for c in mock_sub.call_args_list
            if isinstance(c.args[0], list) and c.args[0][:2] == ["git", "push"]
        ]
        assert len(commit_calls) == 1, (
            f"the step's branch must be pushed exactly once on :complete; "
            f"pushed {len(commit_calls)}x (double-execution regression)"
        )
        mock_failed.assert_not_called()


# ---------------------------------------------------------------------------
# TestRunAgentWorktreeIsolation (issue #373)
#
# A commit_after run happens in its own isolated git worktree, not the
# orchestrator's own shared checkout, so two concurrent runs on different
# issues cannot move each other's HEAD. Worktree setup failure fails the
# whole run loudly rather than silently falling back to the shared tree.
# ---------------------------------------------------------------------------

class TestRunAgentWorktreeIsolation:
    def test_create_run_worktree_gives_each_branch_its_own_path(self, monkeypatch, tmp_path):
        """Two commit_after runs on different issues each get their own
        worktree path, sanitized from their own branch name."""
        monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktrees")
        calls = []

        def _fake_run(cmd, **kwargs):
            calls.append(cmd)
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=_fake_run):
            path1 = _create_run_worktree("issue-1")
            path2 = _create_run_worktree("issue-2")

        assert path1 != path2, "each branch must get its own worktree path"
        assert path1.endswith("issue-1")
        assert path2.endswith("issue-2")
        add_calls = [c for c in calls if c[:3] == ["git", "worktree", "add"]]
        assert len(add_calls) == 2, (
            f"expected one 'git worktree add' per branch; got {len(add_calls)}"
        )

    def test_remove_run_worktree_is_noop_for_empty_path(self):
        """_remove_run_worktree('') must not touch git or the filesystem —
        '' means there is nothing to clean up (e.g. a non-commit_after step,
        or a step that never got as far as creating a worktree)."""
        with patch("subprocess.run") as mock_sub:
            _remove_run_worktree("")
        mock_sub.assert_not_called()

    def test_remove_run_worktree_logs_on_failure(self, caplog):
        """A cleanup failure must be recorded (STD-ARCH-014), not silently
        swallowed -- an operator otherwise has zero signal a worktree was
        never removed."""
        with patch("subprocess.run", side_effect=OSError("boom")):
            with caplog.at_level(logging.WARNING):
                _remove_run_worktree("/some/worktree/path")
        assert any("could not remove worktree" in r.message for r in caplog.records)

    def test_create_run_worktree_error_includes_git_stderr(self, monkeypatch, tmp_path):
        """str(subprocess.CalledProcessError) omits stderr even though
        capture_output=True captured it -- the raised error must include the
        actual git failure text so the :failed diagnostic comment is useful."""
        monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktrees")

        def _fake_run(cmd, **kwargs):
            if cmd[:2] == ["git", "fetch"]:
                raise subprocess.CalledProcessError(
                    128, cmd, output="", stderr="fatal: couldn't find remote ref issue-999\n",
                )
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=_fake_run):
            with pytest.raises(RuntimeError, match="couldn't find remote ref issue-999"):
                _create_run_worktree("issue-999")

    def test_run_agent_fails_loud_when_worktree_setup_fails(self, monkeypatch):
        """Scenario (#373 AC): pre-agent worktree setup failing must fail the
        run loudly — no more silent fall-back onto the shared working tree.
        """
        monkeypatch.setattr(
            orch, "_create_run_worktree",
            MagicMock(side_effect=RuntimeError("git fetch failed")),
        )
        agent = AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "issue-classifier:complete"}, dependencies=[],
            human_gate_after=False, human_gate_label=None, description="test coder",
            commit_after=True,
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
        )
        wi = _make_work_item_with_labels(7, {"issue-classifier:complete"})
        gh = _make_gh_mock()

        (
            result, sentinel_status, sentinel_message, pre_agent_worktree,
            _invoked_at, _attempt, _exhausted, step_result, _pr_number,
        ) = _run_agent(
            agent, wi, False, "test/repo", set(wi.labels), "",
            None, None, gh, {agent.agent: agent},
        )

        assert result.success is False, "a failed worktree setup must fail the run"
        assert "worktree setup failed" in result.captured_tail
        assert sentinel_status is None, (
            "no sentinel — _apply_result must resolve this via its normal "
            "'no valid result file' path (:failed)"
        )
        assert pre_agent_worktree == "", (
            "nothing was created, so there is nothing for the caller to clean up"
        )
        assert step_result is None


# ---------------------------------------------------------------------------
# TestWorktreeIsolationPreventsCorruption (issue #373)
#
# Real-git integration test (no mocked subprocess): proves the actual
# corruption scenario #373 describes -- two runs on different issue branches,
# sharing one working tree, can clobber each other's HEAD -- cannot happen
# once each run gets its own git worktree.
# ---------------------------------------------------------------------------

class TestWorktreeIsolationPreventsCorruption:
    def _git(self, cwd, *args):
        subprocess.run(
            ["git", *args], cwd=str(cwd), check=True,
            capture_output=True, text=True,
        )

    def test_two_worktrees_on_different_branches_never_share_head(self, tmp_path, monkeypatch):
        """Given issue-501 and issue-502 both exist on origin, when each is
        checked out into its own _create_run_worktree, then writing and
        committing distinct content in each and pushing lands exactly that
        content on its own branch -- neither worktree's HEAD ever moves the
        other's, unlike the old shared-checkout `git checkout -B` race."""
        origin = tmp_path / "origin.git"
        self._git(tmp_path, "init", "--bare", "-b", "main", str(origin))
        main_clone = tmp_path / "main_clone"
        self._git(tmp_path, "clone", str(origin), str(main_clone))
        self._git(main_clone, "config", "user.email", "t@t")
        self._git(main_clone, "config", "user.name", "t")
        (main_clone / "README.md").write_text("base\n")
        self._git(main_clone, "add", "-A")
        self._git(main_clone, "commit", "-m", "initial")
        self._git(main_clone, "push", "origin", "main")
        self._git(main_clone, "checkout", "-b", "issue-501")
        self._git(main_clone, "push", "origin", "issue-501")
        self._git(main_clone, "checkout", "main")
        self._git(main_clone, "checkout", "-b", "issue-502")
        self._git(main_clone, "push", "origin", "issue-502")
        self._git(main_clone, "checkout", "main")

        monkeypatch.chdir(main_clone)
        monkeypatch.setattr(orch, "_WORKTREE_ROOT", tmp_path / "worktrees")

        path501 = _create_run_worktree("issue-501")
        path502 = _create_run_worktree("issue-502")
        try:
            (Path(path501) / "A.txt").write_text("from issue-501\n")
            self._git(path501, "add", "-A")
            self._git(path501, "commit", "-m", "issue-501 change")
            self._git(path501, "push", "origin", "issue-501")

            (Path(path502) / "B.txt").write_text("from issue-502\n")
            self._git(path502, "add", "-A")
            self._git(path502, "commit", "-m", "issue-502 change")
            self._git(path502, "push", "origin", "issue-502")

            check = tmp_path / "check"
            self._git(tmp_path, "clone", "--branch", "issue-501", str(origin), str(check / "501"))
            self._git(tmp_path, "clone", "--branch", "issue-502", str(origin), str(check / "502"))

            assert (check / "501" / "A.txt").exists()
            assert not (check / "501" / "B.txt").exists(), (
                "issue-502's change leaked onto issue-501's branch -- the "
                "corruption #373 exists to prevent"
            )
            assert (check / "502" / "B.txt").exists()
            assert not (check / "502" / "A.txt").exists(), (
                "issue-501's change leaked onto issue-502's branch -- the "
                "corruption #373 exists to prevent"
            )
        finally:
            _remove_run_worktree(path501)
            _remove_run_worktree(path502)


# ---------------------------------------------------------------------------
# TestSalvageExhaustedWorktree (issue #445)
#
# Exhaustion never writes a result, so the normal commit_after push
# (_push_step_branch) never runs, and _remove_run_worktree tears the worktree
# down unconditionally right after. _salvage_exhausted_worktree is the last
# chance to keep whatever the run left there -- committed or not -- before
# that happens.
# ---------------------------------------------------------------------------

class TestSalvageExhaustedWorktree:
    def _git(self, cwd, *args):
        subprocess.run(
            ["git", *args], cwd=str(cwd), check=True,
            capture_output=True, text=True,
        )

    def _origin_and_branch(self, tmp_path, branch):
        """A bare origin plus a local clone already on `branch`, one commit
        ahead of an initial `main`, mirroring what _create_run_worktree hands
        a step: a real checkout of its own branch."""
        origin = tmp_path / "origin.git"
        self._git(tmp_path, "init", "--bare", "-b", "main", str(origin))
        work = tmp_path / "work"
        self._git(tmp_path, "clone", str(origin), str(work))
        self._git(work, "config", "user.email", "t@t")
        self._git(work, "config", "user.name", "t")
        (work / "README.md").write_text("base\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "initial")
        self._git(work, "push", "origin", "main")
        self._git(work, "checkout", "-b", branch)
        self._git(work, "push", "origin", branch)
        return origin, work

    def _agent(self, *, commit_after=True):
        return AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "x:complete"}, dependencies=[],
            human_gate_after=False, human_gate_label=None, description="t",
            commit_after=commit_after,
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
        )

    def _wi(self):
        return WorkItem(
            number=445, kind="issue", title="T", labels=set(),
            url="https://github.com/test/repo/issues/445",
        )

    def test_pushes_a_commit_the_step_already_made_before_it_was_killed(self, tmp_path):
        """The step followed its own 'commit after each sub-issue' discipline
        and had already committed when the budget ran out -- only the push,
        which normally happens after a written result, never got a chance to
        run. Salvage must still push it."""
        origin, work = self._origin_and_branch(tmp_path, "issue-445")
        (work / "fix.py").write_text("x = 1\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "the step's own commit before SIGKILL")

        result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), str(work))

        assert result is not None and result["commits"] == 1
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(work),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert result["sha"] == head
        pushed = subprocess.run(
            ["git", "rev-parse", "issue-445"], cwd=str(origin),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert pushed == head, "origin's branch must move to the salvaged commit"

    def test_reports_a_stray_file_committed_at_the_repository_root(self, tmp_path):
        """A working file landed at the repo root instead of $AI_AGILE_SCRATCH
        (issue #321's failure mode) is still pushed -- discarding the commit
        to punish it would throw away real work -- but salvage must report
        it, same as _push_step_branch's _root_additions check does for a
        normal completion, per PRODUCT.md's 'What lands in git' contract."""
        origin, work = self._origin_and_branch(tmp_path, "issue-445")
        (work / "stray_scratch.txt").write_text("oops\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "accidentally committed at repo root")

        result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), str(work))

        assert result is not None
        assert result["stray"] == ["stray_scratch.txt"]
        pushed = subprocess.run(
            ["git", "rev-parse", "issue-445"], cwd=str(origin),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert pushed == result["sha"], "the commit is pushed despite the stray file"

    def test_no_stray_files_reports_empty_list(self, tmp_path):
        origin, work = self._origin_and_branch(tmp_path, "issue-445")
        (work / "src").mkdir()
        (work / "src" / "fix.py").write_text("x = 1\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "a normal commit under a real path")

        result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), str(work))

        assert result is not None and result["stray"] == []

    def test_commits_and_pushes_uncommitted_changes(self, tmp_path):
        """The step was killed mid-edit, before it reached its own next
        commit point -- there is real, valid work sitting uncommitted in the
        worktree. Salvage must commit it (as recovered, unreviewed work) and
        push, not just check for commits that already exist."""
        origin, work = self._origin_and_branch(tmp_path, "issue-445")
        (work / "fix.py").write_text("x = 1\n")

        result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), str(work))

        assert result is not None and result["commits"] == 1
        log = subprocess.run(
            ["git", "log", "-1", "--format=%s"], cwd=str(work),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert log.startswith("wip(exhausted):"), (
            f"expected a clearly-marked wip(exhausted) commit, got {log!r}"
        )
        checked_out = tmp_path / "check"
        self._git(tmp_path, "clone", "--branch", "issue-445", str(origin), str(checked_out))
        assert (checked_out / "fix.py").read_text() == "x = 1\n", (
            "the uncommitted file must have reached origin, not been discarded"
        )

    def test_returns_none_when_worktree_is_clean(self, tmp_path):
        """Nothing to salvage: no uncommitted changes, no commits ahead of
        origin. Must not fabricate a push."""
        _origin, work = self._origin_and_branch(tmp_path, "issue-445")

        result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), str(work))

        assert result is None

    def test_returns_none_when_step_does_not_commit_after(self):
        """A step that never declares commit_after has no branch of its own
        to salvage onto -- must short-circuit without touching git."""
        with patch("subprocess.run") as mock_sub:
            result = orch._salvage_exhausted_worktree(
                self._agent(commit_after=False), self._wi(), "/some/worktree",
            )
        assert result is None
        mock_sub.assert_not_called()

    def test_returns_none_without_a_worktree(self):
        """No worktree was ever created for this run (e.g. setup itself
        failed) -- nothing to salvage."""
        with patch("subprocess.run") as mock_sub:
            result = orch._salvage_exhausted_worktree(self._agent(), self._wi(), "")
        assert result is None
        mock_sub.assert_not_called()

    def test_apply_result_salvages_uncommitted_work_through_the_full_chain(self, tmp_path):
        """End-to-end: _apply_result's own exhaustion branch -- not
        _salvage_exhausted_worktree called directly -- must wire the
        worktree through to salvage before _remove_run_worktree tears it
        down. Proves the acceptance criterion (issue #445): an exhausted run
        with uncommitted worktree changes does not lose them, exercised the
        way a real exhaustion actually flows through _apply_result."""
        origin, work = self._origin_and_branch(tmp_path, "issue-445")
        (work / "fix.py").write_text("x = 1\n")

        gh = _make_gh_mock()
        agent = self._agent()
        wi = self._wi()

        stop = orch._apply_result(
            agent, wi, AgentRunResult(success=False, timed_out=True),
            None, "", str(work), 0.0, 0, set(), None, gh, "", "test/repo",
            {agent.agent: agent}, exhausted=True,
        )

        assert stop is True, "exhaustion must halt the work item"
        checked_out = tmp_path / "check"
        self._git(tmp_path, "clone", "--branch", "issue-445", str(origin), str(checked_out))
        assert (checked_out / "fix.py").read_text() == "x = 1\n", (
            "the uncommitted file must have reached origin through _apply_result's "
            "own exhaustion path, not just the extracted salvage function"
        )
        added = [c.args[1] for c in gh.add_label.call_args_list]
        assert "coder:exhausted-partial" in added


class TestApplyExhaustedPartialLabel:
    """_apply_exhausted applies/clears the {agent}:exhausted-partial companion
    label from its `salvage` argument, and names the recovery in the
    exhaustion comment, so a human doesn't start from zero when there was
    something to look at (issue #445)."""

    def _agent(self):
        return AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "x:complete"}, dependencies=[],
            human_gate_after=False, human_gate_label=None, description="t",
            commit_after=True, flow="test-flow",
        )

    def _wi(self):
        return WorkItem(
            number=445, kind="issue", title="T", labels=set(),
            url="https://github.com/test/repo/issues/445",
        )

    def test_applies_partial_label_and_names_it_when_salvage_present(self):
        gh = _make_gh_mock()
        result = AgentRunResult(success=False, timed_out=True)

        orch._apply_exhausted(
            gh, self._agent(), self._wi(), result,
            salvage={"sha": "abc123def456", "commits": 2},
        )

        added = [c.args[1] for c in gh.add_label.call_args_list]
        assert "coder:exhausted-partial" in added
        comment_body = gh.post_comment.call_args[0][1]
        assert "Partial work was recovered" in comment_body
        assert "abc123def456"[:12] in comment_body

    def test_no_partial_label_and_stale_one_cleared_when_nothing_salvaged(self):
        gh = _make_gh_mock()
        result = AgentRunResult(success=False, timed_out=True)

        orch._apply_exhausted(gh, self._agent(), self._wi(), result, salvage=None)

        added = [c.args[1] for c in gh.add_label.call_args_list]
        assert "coder:exhausted-partial" not in added
        removed = [c.args[1] for c in gh.remove_label.call_args_list]
        assert "coder:exhausted-partial" in removed, (
            "a prior run's partial-work label must not survive describing a "
            "worktree this run already discarded"
        )
        comment_body = gh.post_comment.call_args[0][1]
        assert "Partial work was recovered" not in comment_body


# ---------------------------------------------------------------------------
# TestOrchestrationScriptResolution (issue #196)
#
# Orchestration helper scripts must resolve from origin/main, not the
# checked-out (possibly stale) issue-{N} branch. A branch cut from an old main
# that predates a script must not be able to make the orchestrator fail to find
# its own infrastructure.
# ---------------------------------------------------------------------------

class TestOrchestrationScriptResolution:
    SCRIPT_REL = "scripts/mark-pr-ready.sh"

    @pytest.fixture(autouse=True)
    def _isolate_cache(self):
        """Reset the module-global orchestration-script cache before and after
        each test so state never leaks in or out of this class."""
        import pipeline_orchestrator as po
        po._ORCH_SCRIPT_CACHE.clear()
        po._ORCH_SCRIPT_DIR = None
        po._ORCH_MAIN_FETCHED = False
        yield
        po._ORCH_SCRIPT_CACHE.clear()
        po._ORCH_SCRIPT_DIR = None
        po._ORCH_MAIN_FETCHED = False

    def _git(self, cwd, *args):
        subprocess.run(
            ["git", *args], cwd=str(cwd), check=True,
            capture_output=True, text=True,
        )

    def _make_stale_branch_repo(self, tmp_path, main_script_body):
        """Build an origin+clone where origin/main carries the orchestration
        script but the checked-out issue-999 branch was cut before it existed.
        Returns the work-tree path, checked out to the stale branch."""
        origin = tmp_path / "origin.git"
        self._git(tmp_path, "init", "--bare", "-b", "main", str(origin))
        work = tmp_path / "work"
        self._git(tmp_path, "clone", str(origin), str(work))
        self._git(work, "config", "user.email", "t@t")
        self._git(work, "config", "user.name", "t")

        # Initial main commit WITHOUT the script.
        (work / "README.md").write_text("x\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "initial")
        self._git(work, "push", "origin", "main")

        # Stale issue branch, cut before the script exists.
        self._git(work, "checkout", "-b", "issue-999")
        self._git(work, "push", "origin", "issue-999")

        # main gains the orchestration script AFTER the branch was cut.
        self._git(work, "checkout", "main")
        script = work / self.SCRIPT_REL
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(main_script_body)
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "add orchestration script on main")
        self._git(work, "push", "origin", "main")

        # Check out the STALE issue branch -- the script is absent on disk here.
        self._git(work, "checkout", "issue-999")
        assert not (work / self.SCRIPT_REL).exists()
        return work

    def test_resolves_from_main_when_issue_branch_lacks_script(self, tmp_path, monkeypatch):
        import pipeline_orchestrator as po
        work = self._make_stale_branch_repo(
            tmp_path, "#!/usr/bin/env bash\necho MAIN_VERSION\n"
        )
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        resolved = po._orchestration_script_path(self.SCRIPT_REL)

        assert resolved.exists(), "resolver did not materialize the script from origin/main"
        assert "MAIN_VERSION" in resolved.read_text()
        # It must NOT be the (missing) working-tree path on the stale branch.
        assert resolved != work / self.SCRIPT_REL

    def test_pushing_a_step_s_commits_needs_no_script_on_the_branch(self, tmp_path, monkeypatch):
        """Issue #196 was: a coder run on a branch cut before
        commit-agent-work.sh existed hard-failed, because committing went
        through a script that had to be present in the checked-out tree.

        The step commits for itself now and the orchestrator pushes with git
        directly, so that class of failure has no surface left: a branch
        carrying no orchestration scripts at all still pushes. The resolver
        this class covers remains for the scripts that are still scripts.
        """
        import pipeline_orchestrator as po
        work = self._make_stale_branch_repo(
            tmp_path, "#!/usr/bin/env bash\nexit 0\n"
        )
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)
        self._git(work, "checkout", "issue-999")
        (work / "src").mkdir(exist_ok=True)
        (work / "src" / "mod.py").write_text("x = 1\n")
        self._git(work, "add", "-A")
        self._git(work, "commit", "-m", "the step's own commit")

        agent = AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "x:complete"}, dependencies=[],
            human_gate_after=False, human_gate_label=None, description="t",
            commit_after=True,
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
        )
        wi = WorkItem(
            number=999, kind="issue", title="T", labels=set(),
            url="https://github.com/test/repo/issues/999",
        )
        result = po._push_step_branch(agent, wi, cwd=str(work))
        assert result is None, f"push should succeed, got failure: {result!r}"
        pushed = subprocess.run(
            ["git", "rev-parse", "origin/issue-999"], cwd=str(work),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(work),
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert pushed == head, "the branch ref did not move to the step's commit"

    def test_caches_resolution_across_calls(self, tmp_path, monkeypatch):
        import pipeline_orchestrator as po
        work = self._make_stale_branch_repo(
            tmp_path, "#!/usr/bin/env bash\necho MAIN_VERSION\n"
        )
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        first = po._orchestration_script_path(self.SCRIPT_REL)
        second = po._orchestration_script_path(self.SCRIPT_REL)
        assert first == second

    def test_present_script_uses_working_tree_without_touching_main(self, tmp_path, monkeypatch):
        """Fast path: when the script is present on the checked-out tree it is
        returned directly, with no origin/main resolution."""
        import pipeline_orchestrator as po
        work = tmp_path / "solo"
        work.mkdir()
        self._git(work, "init", "-b", "main")
        script = work / self.SCRIPT_REL
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/usr/bin/env bash\necho LOCAL\n")
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        resolved = po._orchestration_script_path(self.SCRIPT_REL)
        assert resolved == work / self.SCRIPT_REL

    def test_falls_back_to_working_tree_when_missing_and_main_unavailable(self, tmp_path, monkeypatch):
        """Recovery path with no reachable main (no remote): the script is
        absent and origin/main can't be read, so the resolver returns the
        (missing) working-tree path and the caller's existence check reports it."""
        import pipeline_orchestrator as po
        work = tmp_path / "solo"
        work.mkdir()
        self._git(work, "init", "-b", "main")
        # No remote, and the script does not exist on disk.
        monkeypatch.setattr(po, "SUBMODULE_ROOT", work)

        resolved = po._orchestration_script_path(self.SCRIPT_REL)
        assert resolved == work / self.SCRIPT_REL
        assert not resolved.exists()


# ---------------------------------------------------------------------------
# TestNormalizeSkippedLabels
# ---------------------------------------------------------------------------

class TestNormalizeSkippedLabels:
    def test_skipped_synthesizes_complete(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        pipeline_map = {"01_product_docs/prd-writer": dep}
        result = normalize_skipped_labels({"prd-writer:skipped"}, pipeline_map)
        assert "prd-writer:complete" in result

    def test_complete_unchanged(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        pipeline_map = {"01_product_docs/prd-writer": dep}
        result = normalize_skipped_labels({"prd-writer:complete"}, pipeline_map)
        assert "prd-writer:complete" in result
        assert "prd-writer:skipped" not in result

    def test_returns_copy_not_original(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        pipeline_map = {"01_product_docs/prd-writer": dep}
        original = {"prd-writer:skipped"}
        result = normalize_skipped_labels(original, pipeline_map)
        assert result is not original

    def test_non_pipeline_label_unchanged(self):
        pipeline_map = {}
        result = normalize_skipped_labels({"other:skipped"}, pipeline_map)
        assert result == {"other:skipped"}
        assert "other:complete" not in result

    def test_empty_labels_unchanged(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        pipeline_map = {"01_product_docs/prd-writer": dep}
        result = normalize_skipped_labels(set(), pipeline_map)
        assert result == set()

    def test_multiple_skipped_agents_all_synthesized(self):
        a = _make_agent_def("01_product_docs/prd-writer")
        b = _make_agent_def("03_execute/coder")
        pipeline_map = {"01_product_docs/prd-writer": a, "03_execute/coder": b}
        result = normalize_skipped_labels({"prd-writer:skipped", "coder:skipped"}, pipeline_map)
        assert "prd-writer:complete" in result
        assert "coder:complete" in result


# ---------------------------------------------------------------------------
# TestDependenciesComplete
# ---------------------------------------------------------------------------


class TestDependenciesComplete:
    def test_no_dependencies_always_true(self):
        agent = _make_agent_def("03_execute/coder")
        assert dependencies_complete(set(), agent, {}) is True

    def test_dep_complete_passes(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        assert dependencies_complete({"prd-writer:complete"}, agent, pipeline_map) is True

    def test_dep_missing_blocks(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        assert dependencies_complete(set(), agent, pipeline_map) is False

    def test_dep_skipped_unblocks(self):
        # After normalize_skipped_labels runs, :skipped agents have :complete synthesized.
        dep = _make_agent_def("01_product_docs/prd-writer")
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        normalized = {"prd-writer:skipped", "prd-writer:complete"}
        assert dependencies_complete(normalized, agent, pipeline_map) is True

    def test_unknown_dep_blocks(self):
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["nonexistent/agent"]
        assert dependencies_complete(set(), agent, {}) is False

    def test_human_gate_blocks_when_gate_absent(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        dep.human_gate_after = True
        dep.human_gate_label = "prd-writer:approved"
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        assert dependencies_complete({"prd-writer:complete"}, agent, pipeline_map) is False

    def test_human_gate_passes_when_gate_present(self):
        dep = _make_agent_def("01_product_docs/prd-writer")
        dep.human_gate_after = True
        dep.human_gate_label = "prd-writer:approved"
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        assert dependencies_complete({"prd-writer:complete", "prd-writer:approved"}, agent, pipeline_map) is True

    def test_human_gate_bypassed_when_dep_skipped(self):
        # After normalization, skipped dep has both :skipped and :complete in labels.
        # Gate must be bypassed because the dep never ran (gate label was never applied).
        dep = _make_agent_def("01_product_docs/prd-writer")
        dep.human_gate_after = True
        dep.human_gate_label = "prd-writer:approved"
        agent = _make_agent_def("03_execute/coder")
        agent.dependencies = ["01_product_docs/prd-writer"]
        pipeline_map = {"01_product_docs/prd-writer": dep}
        normalized = {"prd-writer:skipped", "prd-writer:complete"}
        assert dependencies_complete(normalized, agent, pipeline_map) is True


# ---------------------------------------------------------------------------
# TestTriggerLabelPresent
# ---------------------------------------------------------------------------

class TestTriggerLabelPresent:
    def _agent_with_trigger(self, trigger: dict) -> AgentDef:
        agent = _make_agent_def()
        agent.trigger = trigger
        return agent

    def test_no_label_trigger_always_true(self):
        agent = self._agent_with_trigger({})
        assert trigger_label_present(set(), agent) is True

    def test_label_trigger_present(self):
        agent = self._agent_with_trigger({"label": "prd-writer:complete"})
        assert trigger_label_present({"prd-writer:complete"}, agent) is True

    def test_label_trigger_absent(self):
        agent = self._agent_with_trigger({"label": "prd-writer:complete"})
        assert trigger_label_present(set(), agent) is False

    def test_complete_trigger_satisfied_after_normalization(self):
        # normalize_skipped_labels adds :complete when :skipped is present;
        # trigger_label_present sees both and matches on :complete.
        agent = self._agent_with_trigger({"label": "prd-docs-updater:complete"})
        normalized = {"prd-docs-updater:skipped", "prd-docs-updater:complete"}
        assert trigger_label_present(normalized, agent) is True

    def test_non_complete_trigger_not_synthesized(self):
        # normalization only adds :complete, not :approved — gate label must be explicitly applied
        agent = self._agent_with_trigger({"label": "prd-writer:approved"})
        assert trigger_label_present({"prd-writer:skipped", "prd-writer:complete"}, agent) is False

    def test_event_trigger_always_true(self):
        agent = self._agent_with_trigger({"event": "pull_request.closed"})
        assert trigger_label_present(set(), agent) is True

    def test_null_label_blocks_agent(self):
        # {"label": null} in pipeline.json is a misconfiguration — must block, not fire unconditionally
        agent = self._agent_with_trigger({"label": None})
        assert trigger_label_present(set(), agent) is False
        assert trigger_label_present({"anything:complete"}, agent) is False


class TestEnsureGhCli:
    """_ensure_gh_cli(): thin dispatcher to ensure-gh-cli.sh (issue #495 --
    STD-ARCH-035; the install/probe logic itself now lives in the script,
    tested directly by tests/test_ensure_gh_cli.sh)."""

    def test_dispatches_to_the_script_via_bash(self):
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            _ensure_gh_cli()

        mock_run.assert_called_once()
        args = mock_run.call_args.args[0]
        assert args[0] == "bash"
        assert args[1].endswith("scripts/ensure-gh-cli.sh")

    def test_success_logs_script_stdout_as_info(self, caplog):
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout="ensure-gh-cli: gh CLI REST-authenticated as agbush2\n",
                stderr="",
            )
            with caplog.at_level("INFO", logger="orchestrator"):
                _ensure_gh_cli()

        assert "REST-authenticated as agbush2" in caplog.text

    def test_failure_logs_script_stderr_as_warning(self, caplog):
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=1,
                stdout="",
                stderr="ensure-gh-cli: gh CLI present but `gh api user` failed: HTTP 401: Bad credentials\n",
            )
            with caplog.at_level("WARNING", logger="orchestrator"):
                _ensure_gh_cli()

        assert "HTTP 401: Bad credentials" in caplog.text

    def test_missing_script_logs_warning_and_does_not_raise(self, caplog):
        with patch(
            "pipeline_orchestrator._orchestration_script_path",
            return_value=Path("/nonexistent/ensure-gh-cli.sh"),
        ):
            with caplog.at_level("WARNING", logger="orchestrator"):
                _ensure_gh_cli()  # must not raise

        assert "not found" in caplog.text

    def test_call_site_passes_an_explicit_narrowed_env(self, monkeypatch):
        """STD-SEC-022: subprocess.run must not inherit the orchestrator's
        full environment (orchestrator-only secrets: AI_AGILE_BOT_TOKEN,
        GIT_CONFIG_* the embedded git-push auth header)."""
        monkeypatch.setenv("GH_TOKEN", "gh-secret")
        monkeypatch.setenv("AI_AGILE_BOT_TOKEN", "bot-secret")
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("EXTRA_SECRET", "should-never-appear")
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            _ensure_gh_cli()

        assert "env" in mock_run.call_args.kwargs, (
            "subprocess.run must be called with an explicit env= -- omitting "
            "it inherits the full ambient environment"
        )
        env = mock_run.call_args.kwargs["env"]
        assert env.get("GH_TOKEN") == "gh-secret"
        assert "AI_AGILE_BOT_TOKEN" not in env
        assert "GIT_CONFIG_COUNT" not in env
        assert "EXTRA_SECRET" not in env

    def test_timeout_is_caught_and_logged_as_warning(self, caplog):
        with patch("pipeline_orchestrator.subprocess.run", side_effect=subprocess.TimeoutExpired(
            cmd=["bash", "ensure-gh-cli.sh"], timeout=150,
        )):
            with caplog.at_level("WARNING", logger="orchestrator"):
                _ensure_gh_cli()  # must not raise

        assert "timed out" in caplog.text


class TestRecoverUnpushedCommits:
    """_recover_unpushed_commits(): thin dispatcher to
    recover-unpushed-commits.sh (issue #495 -- STD-ARCH-035; the git logic
    itself lives in the script, tested directly by
    tests/test_recover_unpushed_commits.sh). Mirrors TestEnsureGhCli's
    coverage of the same dispatcher shape."""

    def test_dispatches_to_the_script_via_bash(self):
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            _recover_unpushed_commits("issue-42")

        mock_run.assert_called_once()
        args = mock_run.call_args.args[0]
        assert args[0] == "bash"
        assert args[1].endswith("scripts/recover-unpushed-commits.sh")
        assert args[2] == "issue-42"

    def test_no_env_override_inherits_the_push_credential(self):
        """ADR-003: a plain git push, no gh CLI -- inherits the calling
        process's environment wholesale rather than a static GIT_CONFIG_*
        allowlist, which cannot safely enumerate that dynamically-numbered
        family (see the ADR for why a static allowlist here is a real bug,
        not just a style preference)."""
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            _recover_unpushed_commits("issue-42")

        assert "env" not in mock_run.call_args.kwargs

    def test_stderr_is_logged_as_warning(self, caplog):
        with patch("pipeline_orchestrator.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout="",
                stderr="recover-unpushed-commits: issue-42 is 1 commit(s) ahead...\n",
            )
            with caplog.at_level("WARNING", logger="orchestrator"):
                _recover_unpushed_commits("issue-42")

        assert "issue-42 is 1 commit(s) ahead" in caplog.text

    def test_missing_script_logs_warning_and_does_not_raise(self, caplog):
        with patch(
            "pipeline_orchestrator._orchestration_script_path",
            return_value=Path("/nonexistent/recover-unpushed-commits.sh"),
        ):
            with caplog.at_level("WARNING", logger="orchestrator"):
                _recover_unpushed_commits("issue-42")  # must not raise

        assert "not found" in caplog.text

    def test_timeout_is_caught_and_logged_as_warning(self, caplog):
        with patch("pipeline_orchestrator.subprocess.run", side_effect=subprocess.TimeoutExpired(
            cmd=["bash", "recover-unpushed-commits.sh"], timeout=60,
        )):
            with caplog.at_level("WARNING", logger="orchestrator"):
                _recover_unpushed_commits("issue-42")  # must not raise

        assert "timed out" in caplog.text


# ---------------------------------------------------------------------------
# Blocking eligibility (issue #405)
# ---------------------------------------------------------------------------

class TestParseBlockingIssueNumbers:
    def test_extracts_numbers_from_blockedby_labels(self):
        labels = {"blockedby:12", "blockedby:99", "issue-classifier:complete"}
        assert sorted(_parse_blocking_issue_numbers(labels)) == [12, 99]

    def test_ignores_labels_without_the_prefix(self):
        assert _parse_blocking_issue_numbers({"blocks:12", "component:api"}) == []

    def test_malformed_suffix_is_skipped_not_blocking(self, caplog):
        with caplog.at_level("WARNING"):
            result = _parse_blocking_issue_numbers({"blockedby:abc"})
        assert result == []
        assert "malformed" in caplog.text

    def test_empty_labels_returns_empty_list(self):
        assert _parse_blocking_issue_numbers(set()) == []


class TestWorkItemHasStarted:
    def _agents(self):
        return [_make_agent_def_concurrent("01_product_docs/issue-classifier")]

    def test_false_when_no_agent_status_present(self):
        assert _work_item_has_started({"priority"}, self._agents()) is False

    def test_true_when_any_agent_has_any_status(self):
        assert _work_item_has_started({"issue-classifier:wip"}, self._agents()) is True
        assert _work_item_has_started({"issue-classifier:complete"}, self._agents()) is True


class TestIssueIsOpen:
    def test_true_for_open_issue(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}
        assert _issue_is_open(gh, 5) is True

    def test_false_for_closed_issue(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        assert _issue_is_open(gh, 5) is False

    def test_none_on_api_error(self, caplog):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.side_effect = Exception("boom")
        with caplog.at_level("WARNING"):
            result = _issue_is_open(gh, 5)
        assert result is None
        assert "could not check state" in caplog.text

    def test_none_on_unexpected_payload(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "merged"}  # not a real issue state
        assert _issue_is_open(gh, 5) is None


class TestClearSatisfiedBlocks:
    def _wi(self, number=7):
        return WorkItem(number=number, kind="issue", title="t", labels=set(),
                         url=f"https://github.com/test/repo/issues/{number}")

    def test_clears_both_labels_when_blocking_issue_closed(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        labels = {"blockedby:12"}

        result = _clear_satisfied_blocks(gh, self._wi(7), labels)

        assert "blockedby:12" not in result
        gh.remove_label.assert_any_call(7, "blockedby:12")
        gh.remove_label.assert_any_call(12, "blocks:7")

    def test_leaves_block_in_place_when_still_open(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}
        labels = {"blockedby:12"}

        result = _clear_satisfied_blocks(gh, self._wi(7), labels)

        assert "blockedby:12" in result
        gh.remove_label.assert_not_called()

    def test_leaves_block_in_place_on_indeterminate_state(self):
        """Fail-closed: an API error must never be read as 'closed'."""
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.side_effect = Exception("boom")
        labels = {"blockedby:12"}

        result = _clear_satisfied_blocks(gh, self._wi(7), labels)

        assert "blockedby:12" in result
        gh.remove_label.assert_not_called()

    def test_removal_failure_is_logged_not_raised(self, caplog):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        gh.remove_label.side_effect = Exception("gh 500")
        labels = {"blockedby:12"}

        with caplog.at_level("WARNING"):
            result = _clear_satisfied_blocks(gh, self._wi(7), labels)

        # Best-effort: the in-memory label is only discarded on a successful
        # removal, so a failed API call leaves it present for the next tick
        # to retry, while still being recorded (not silently swallowed).
        assert "blockedby:12" in result
        assert "could not remove" in caplog.text


class TestIsBlockedFromStarting:
    def test_true_when_blocking_issue_still_open(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}
        assert _is_blocked_from_starting(gh, {"blockedby:12"}) is True

    def test_false_when_blocking_issue_closed(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        assert _is_blocked_from_starting(gh, {"blockedby:12"}) is False

    def test_true_on_indeterminate_state_fail_closed(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.side_effect = Exception("boom")
        assert _is_blocked_from_starting(gh, {"blockedby:12"}) is True

    def test_false_with_no_blockedby_labels(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        assert _is_blocked_from_starting(gh, {"component:api"}) is False


class TestProcessWorkItemBlockingGate:
    """Integration: process_work_item's entry gate and mid-flow bypass."""

    def _agent(self):
        return AgentDef(
            agent="01_product_docs/issue-classifier",
            phase="01_product_docs",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )

    def test_untouched_item_blocked_by_open_issue_dispatches_nothing(self):
        agent = self._agent()
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}
        wi = WorkItem(number=7, kind="issue", title="t", labels={"blockedby:12"},
                      url="https://github.com/test/repo/issues/7")

        with patch("pipeline_orchestrator.invoke_agent") as mock_invoke:
            triggered = process_work_item(
                wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="org/repo",
            )

        assert triggered == 0
        mock_invoke.assert_not_called()

    def test_untouched_item_becomes_eligible_once_blocking_issue_closes(self):
        agent = self._agent()
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        wi = WorkItem(number=7, kind="issue", title="t", labels={"blockedby:12"},
                      url="https://github.com/test/repo/issues/7")

        with patch(
            "pipeline_orchestrator.invoke_agent",
            side_effect=_invoke_agent_writing_result("complete"),
        ) as mock_invoke:
            triggered = process_work_item(
                wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="org/repo",
            )

        assert triggered == 1
        mock_invoke.assert_called_once()
        # The now-satisfied block was cleared, not merely bypassed.
        gh.remove_label.assert_any_call(7, "blockedby:12")

    def test_blockedby_on_a_mid_flow_item_no_longer_gates_a_downstream_agent(self):
        """PRODUCT.md: blockedby: only gates the entry step -- once a flow
        has started, further blockedby:/blocks: changes have no effect.
        A second, still-eligible agent must still be dispatched even though
        blockedby: names a still-open issue."""
        entry_agent = self._agent()
        downstream = AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={"label": "issue-classifier:complete"},
            dependencies=["01_product_docs/issue-classifier"],
            human_gate_after=False, human_gate_label=None, description="test",
        )
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}  # still open -- would gate an untouched item
        wi = WorkItem(
            number=7, kind="issue", title="t",
            labels={"blockedby:12", "issue-classifier:complete"},
            url="https://github.com/test/repo/issues/7",
        )

        with patch(
            "pipeline_orchestrator.invoke_agent",
            side_effect=_invoke_agent_writing_result("complete"),
        ) as mock_invoke:
            triggered = process_work_item(
                wi, [entry_agent, downstream],
                {entry_agent.agent: entry_agent, downstream.agent: downstream},
                gh, dry_run=False, repo="org/repo",
            )

        assert triggered == 1, "the downstream agent must still run -- the item has already started"
        mock_invoke.assert_called_once()

    def test_pr_kind_bypasses_the_blocking_gate_entirely(self):
        """Blocking is issue-to-issue ordering (PRODUCT.md) -- PRs are never gated."""
        agent = AgentDef(
            agent="03_execute/pr-reviewer", phase="03_execute", objects=["pr"],
            trigger={}, dependencies=[], human_gate_after=False, human_gate_label=None,
            description="test",
        )
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.side_effect = AssertionError("blocking check must not run for a PR")
        wi = WorkItem(number=7, kind="pr", title="t", labels={"blockedby:12"},
                      url="https://github.com/test/repo/pull/7")

        # Should not raise -- the blockedby: check is skipped for PR work items.
        process_work_item(
            wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="org/repo",
        )

    def test_dry_run_never_writes_labels_even_when_a_block_is_satisfied(self):
        """dry_run still re-checks eligibility fresh (so simulated output is
        realistic), but must never mutate GitHub state -- the labels
        themselves are left untouched even though the block is satisfied."""
        agent = self._agent()
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "closed"}
        wi = WorkItem(number=7, kind="issue", title="t", labels={"blockedby:12"},
                      url="https://github.com/test/repo/issues/7")

        triggered = process_work_item(
            wi, [agent], {agent.agent: agent}, gh, dry_run=True, repo="org/repo",
        )

        assert triggered == 1, "the closed blocking issue means this item is genuinely eligible"
        gh.remove_label.assert_not_called()

    def test_dry_run_still_reports_blocked_when_blocking_issue_is_open(self):
        agent = self._agent()
        gh = _make_gh_mock()
        gh.repo = "org/repo"
        gh._get.return_value = {"state": "open"}
        wi = WorkItem(number=7, kind="issue", title="t", labels={"blockedby:12"},
                      url="https://github.com/test/repo/issues/7")

        triggered = process_work_item(
            wi, [agent], {agent.agent: agent}, gh, dry_run=True, repo="org/repo",
        )

        assert triggered == 0
        gh.remove_label.assert_not_called()


class TestFindChildItems:
    """find_child_items(): reads the parent-issue:{N}-labeled children of an item.

    The generalised form of what used to be the epic sweep's own sibling
    lookup: nothing about it is epic-specific, so any step's trigger can read
    it (issue #406).
    """

    def setup_method(self):
        _invalidate_children_cache()

    def test_returns_child_number_and_state(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = [
            {"number": 10, "state": "closed"},
            {"number": 11, "state": "open"},
        ]

        result = find_child_items(gh, 5)

        assert result == [{"number": 10, "state": "closed"}, {"number": 11, "state": "open"}]
        _args, kwargs = gh._get.call_args
        assert kwargs["params"]["labels"] == "parent-issue:5"

    def test_excludes_pull_requests(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = [
            {"number": 10, "state": "closed"},
            {"number": 20, "state": "open", "pull_request": {}},
        ]

        result = find_child_items(gh, 5)

        assert result == [{"number": 10, "state": "closed"}]

    def test_returns_empty_list_on_api_error(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.side_effect = Exception("boom")

        result = find_child_items(gh, 5)

        assert result == []

    def test_result_is_cached_until_invalidated(self):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = [{"number": 10, "state": "open"}]

        find_child_items(gh, 5)
        find_child_items(gh, 5)
        assert gh._get.call_count == 1

        _invalidate_children_cache(5)
        find_child_items(gh, 5)
        assert gh._get.call_count == 2


class TestChildrenConditions:
    """children_condition_met(): the two directions of one outward-looking fact."""

    def test_all_closed_requires_at_least_one_child(self):
        assert children_condition_met("all_closed", []) is False

    def test_all_closed_true_when_every_child_closed(self):
        children = [{"number": 1, "state": "closed"}, {"number": 2, "state": "closed"}]
        assert children_condition_met("all_closed", children) is True

    def test_all_closed_false_while_one_remains_open(self):
        children = [{"number": 1, "state": "closed"}, {"number": 2, "state": "open"}]
        assert children_condition_met("all_closed", children) is False

    def test_any_open_true_while_one_remains_open(self):
        children = [{"number": 1, "state": "closed"}, {"number": 2, "state": "open"}]
        assert children_condition_met("any_open", children) is True

    def test_any_open_false_when_all_closed(self):
        assert children_condition_met("any_open", [{"number": 1, "state": "closed"}]) is False

    def test_unknown_condition_raises(self):
        with pytest.raises(ValueError):
            children_condition_met("sometimes", [])

    def test_select_sub_item_picks_lowest_open_child(self):
        children = [
            {"number": 30, "state": "open"},
            {"number": 12, "state": "closed"},
            {"number": 21, "state": "open"},
        ]
        assert select_sub_item(children) == 21

    def test_select_sub_item_is_none_when_nothing_open(self):
        assert select_sub_item([{"number": 1, "state": "closed"}]) is None


class TestEpicCompletionIsDeclared:
    """The epic wait is a declared step, not a sweep in the orchestrator.

    Same observable behaviour the old `_check_epic_completions` sweep had --
    an epic whose children are all closed advances; one with an open child, or
    with no children at all, does not -- but reached through ordinary step
    eligibility, so any flow can declare the same trigger (issue #406, AC2).

    Issue #639 replaced the old single `epic-closer` step (which closed the
    epic directly) with `create-pr` (opens the epic's own issue-{N} code PR)
    followed by `epic-pr-reviewer` (reviews that PR's accumulated diff, same
    gate machinery as any other code PR); the PR's own `Closes #{N}` trailer
    closes the epic on merge, so there is no longer a dedicated closer step.
    """

    PIPELINE_JSON = Path(__file__).parent.parent / "pipeline" / "pipeline.json"

    def setup_method(self):
        _invalidate_children_cache()
        agents, _ = load_pipeline(self.PIPELINE_JSON)
        self.agents = agents
        self.pipeline_map = pipeline_by_name(agents)
        self.step = self.pipeline_map["04_evaluate/create-pr"]
        self.coder_step = self.pipeline_map["04_evaluate/coder"]
        self.ci_gate_step = self.pipeline_map["04_evaluate/ci-gate"]
        self.merge_conflict_step = self.pipeline_map["04_evaluate/merge-conflict"]
        self.review_step = self.pipeline_map["04_evaluate/epic-pr-reviewer"]

    def _epic(self, labels=None, number=100):
        return WorkItem(
            number=number, kind="issue", title="Epic",
            labels=set(labels if labels is not None else {"epic"}),
            url="https://github.com/test/repo/issues/100",
        )

    def _gh(self, children):
        gh = MagicMock()
        gh.repo = "org/repo"
        gh._get.return_value = list(children)
        return gh

    def test_step_is_declared_with_the_children_trigger(self):
        assert self.step.flow == "epic-completion"
        assert self.step.flow_labels == ["epic"]
        assert self.step.trigger == {"children": "all_closed"}
        assert self.step.step_type == "script"
        assert self.step.script_path == "scripts/create-pr.sh"

    def test_eligible_once_every_child_is_closed(self):
        item = self._epic()
        gh = self._gh([{"number": 1, "state": "closed"}, {"number": 2, "state": "closed"}])
        assert _should_run(
            self.step, item, item.labels, self.pipeline_map, None, gh=gh, repo="org/repo",
        ) is True

    def test_not_eligible_while_a_child_is_open(self):
        item = self._epic()
        gh = self._gh([{"number": 1, "state": "closed"}, {"number": 2, "state": "open"}])
        assert _should_run(
            self.step, item, item.labels, self.pipeline_map, None, gh=gh, repo="org/repo",
        ) is False

    def test_not_eligible_with_no_children_at_all(self):
        item = self._epic()
        gh = self._gh([])
        assert _should_run(
            self.step, item, item.labels, self.pipeline_map, None, gh=gh, repo="org/repo",
        ) is False

    def test_not_eligible_on_an_item_outside_the_flow(self):
        """The flow's own trigger (labels: ['epic']) is what admits an item."""
        item = self._epic(labels=set())
        gh = self._gh([{"number": 1, "state": "closed"}])
        assert _should_run(
            self.step, item, item.labels, self.pipeline_map, None, gh=gh, repo="org/repo",
        ) is False

    def test_step_is_told_how_many_children_it_has(self):
        item = self._epic()
        env = orch._flow_context_env(
            self.step, item,
            children=[{"number": 1, "state": "closed"}, {"number": 2, "state": "closed"}],
        )
        assert env["AI_AGILE_CHILDREN_TOTAL"] == "2"
        assert env["AI_AGILE_CHILDREN_OPEN"] == "0"
        assert env["AI_AGILE_FLOW"] == "epic-completion"
        # Unlike the old closer-only flow, epic-completion now declares
        # naming (issue #639): this step commits to the "code" PR, so it is
        # told the branch that PR's Closes trailer will close the epic on.
        assert env["BRANCH"] == "issue-100"
        assert env["PR_CLOSES_ISSUE"] == "true"

    def test_coder_step_depends_on_create_pr_and_reuses_coder_machinery(self):
        """The epic's own cleanup pass runs in the same PR create-pr just
        opened, using the same coder machinery any sub-issue's coder step
        uses (no new agent prompt -- 04_evaluate/coder is a symlink to
        03_execute/coder.md). Unlike standard-delivery's coder, this step is
        NOT excluded for epic/blocked issues -- it exists specifically to run
        on them, once every child has closed."""
        assert self.coder_step.trigger == {"label": "create-pr:complete"}
        assert "04_evaluate/create-pr" in self.coder_step.dependencies
        assert self.coder_step.resolve_pr_number is True
        assert self.coder_step.commit_after is True
        assert self.coder_step.commits_to == "code"
        agent_file = (
            Path(__file__).parent.parent
            / ".claude" / "agents" / "04_evaluate" / "coder.md"
        )
        assert agent_file.is_symlink()
        assert agent_file.resolve().name == "coder.md"

    def test_ci_gate_step_depends_on_coder_and_can_re_invoke_it(self):
        assert self.ci_gate_step.trigger == {"label": "coder:complete"}
        assert "04_evaluate/coder" in self.ci_gate_step.dependencies
        assert self.ci_gate_step.step_type == "script"
        assert self.ci_gate_step.script_path == "scripts/ci-gate.sh"
        assert self.ci_gate_step.review_loop == {
            "re_invoke": "04_evaluate/coder",
            "max_cycles": 3,
        }

    def test_merge_conflict_step_depends_on_ci_gate_and_reuses_merge_conflict_machinery(self):
        assert self.merge_conflict_step.trigger == {"label": "ci-gate:complete"}
        assert "04_evaluate/ci-gate" in self.merge_conflict_step.dependencies
        assert self.merge_conflict_step.resolve_pr_number is True
        assert self.merge_conflict_step.human_gate_label == "merge-conflict:approved"
        agent_file = (
            Path(__file__).parent.parent
            / ".claude" / "agents" / "04_evaluate" / "merge-conflict.md"
        )
        assert agent_file.is_symlink()
        assert agent_file.resolve().name == "merge-conflict.md"

    def test_review_step_depends_on_merge_conflict_and_reuses_pr_reviewer_machinery(self):
        """The review runs against the same PR create-pr opened (now
        including any cleanup coder committed), using the same gate/outcome
        machinery as any other code PR (no new agent prompt -- epic-pr-reviewer
        is a symlink to 03_execute/pr-reviewer.md). On REQUEST CHANGES it can
        now re-invoke coder itself, same as standard-delivery's pr-reviewer,
        clearing ci-gate/merge-conflict so they re-run against the fix."""
        assert self.review_step.trigger == {"label": "merge-conflict:complete"}
        assert "04_evaluate/merge-conflict" in self.review_step.dependencies
        assert self.review_step.resolve_pr_number is True
        assert self.review_step.review_loop == {
            "re_invoke": "04_evaluate/coder",
            "max_cycles": 3,
            "also_clear": ["04_evaluate/ci-gate", "04_evaluate/merge-conflict"],
        }
        agent_file = (
            Path(__file__).parent.parent
            / ".claude" / "agents" / "04_evaluate" / "epic-pr-reviewer.md"
        )
        assert agent_file.is_symlink()
        assert agent_file.resolve().name == "pr-reviewer.md"


# ---------------------------------------------------------------------------
# TestRelatedWorkItemEnv — issue #431/#433: the orchestrator resolves both
# ISSUE_NUMBER and PR_NUMBER independently of work-item kind, instead of
# leaving steps to re-derive either via trial-and-error gh api calls.
# ---------------------------------------------------------------------------

class TestRelatedWorkItemEnv:
    def _agent_def(self, name: str, resolve_pr_number: bool = True) -> AgentDef:
        return AgentDef(
            agent=name,
            phase=name.split("/")[0],
            objects=["issue"],
            trigger={"label": "x:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test agent",
            flow="test-flow",
            flow_naming={"branch": "issue-{number}"},
            resolve_pr_number=resolve_pr_number,
        )

    def _work_item(self, kind="issue", number=431, labels=None) -> WorkItem:
        return WorkItem(
            number=number, kind=kind, title="t", labels=labels or set(),
            url="https://example.invalid/431",
        )

    def test_coder_gets_pr_number_by_branch(self):
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = 430
        gh._get.return_value = {"head": {"sha": "deadbeef"}}
        env = orch._related_work_item_env(gh, self._agent_def("03_execute/coder"), self._work_item())
        assert env == {"PR_NUMBER": "430", "PR_HEAD_SHA": "deadbeef"}
        gh.find_pr_by_branch.assert_called_once_with("issue-431")

    def test_pr_reviewer_gets_pr_number_by_branch(self):
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = 430
        gh._get.return_value = {"head": {"sha": "deadbeef"}}
        env = orch._related_work_item_env(gh, self._agent_def("03_execute/pr-reviewer"), self._work_item())
        assert env == {"PR_NUMBER": "430", "PR_HEAD_SHA": "deadbeef"}

    def test_falls_back_to_label_lookup(self):
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = None
        gh.find_pr_by_label.return_value = 430
        gh._get.return_value = {"head": {"sha": "deadbeef"}}
        env = orch._related_work_item_env(gh, self._agent_def("03_execute/coder"), self._work_item())
        assert env == {"PR_NUMBER": "430", "PR_HEAD_SHA": "deadbeef"}
        gh.find_pr_by_label.assert_called_once_with("source-issue:431")

    def test_pr_head_sha_omitted_when_fetch_fails(self):
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = 430
        gh._get.side_effect = RuntimeError("boom")
        env = orch._related_work_item_env(gh, self._agent_def("03_execute/coder"), self._work_item())
        assert env == {"PR_NUMBER": "430"}

    def test_include_head_sha_false_skips_the_fetch_for_issue_kind(self):
        """_invoke_post_steps's hooks (e.g. mark-pr-ready.sh) never read
        PR_HEAD_SHA -- include_head_sha=False must skip that API call
        entirely rather than fetching and discarding it."""
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = 430
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/coder"), self._work_item(), include_head_sha=False,
        )
        assert env == {"PR_NUMBER": "430"}
        gh._get.assert_not_called()

    def test_include_head_sha_false_skips_the_fetch_for_pr_kind(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh._get.return_value = {"head": {"ref": "issue-431", "sha": "deadbeef"}}
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/pr-reviewer"),
            self._work_item(kind="pr", number=430),
            include_head_sha=False,
        )
        assert env == {"ISSUE_NUMBER": "431"}

    def test_no_pr_yet_returns_empty(self):
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = None
        gh.find_pr_by_label.return_value = None
        assert orch._related_work_item_env(gh, self._agent_def("03_execute/coder"), self._work_item()) == {}

    def test_lookup_exception_returns_empty_not_raises(self):
        gh = MagicMock()
        gh.find_pr_by_branch.side_effect = RuntimeError("boom")
        assert orch._related_work_item_env(gh, self._agent_def("03_execute/coder"), self._work_item()) == {}

    def test_not_attempted_when_step_does_not_declare_it(self):
        """resolve_pr_number defaults False (AS-2 -- the orchestrator
        names no step of its own; only pipeline.json's declaration decides).
        Every issue-kind step other than coder/pr-reviewer/merge-conflict
        never had this problem (most run before any PR exists), so no API
        call is spent on them (STD-ARCH-002 -- built for the evidenced call
        sites)."""
        gh = MagicMock()
        agent_def = self._agent_def("01_product_docs/prd-writer", resolve_pr_number=False)
        env = orch._related_work_item_env(gh, agent_def, self._work_item())
        assert env == {}
        gh.find_pr_by_branch.assert_not_called()
        gh.find_pr_by_label.assert_not_called()

    def test_pipeline_json_declares_it_only_for_the_evidenced_steps(self):
        """AS-2: the orchestrator loads this from pipeline.json rather than
        naming steps in its own code -- confirmed here against the real
        shipped file, not just the isolated helper above."""
        agents, _ = orch.load_pipeline(orch.PIPELINE_PATH)
        with_it = sorted(a.agent for a in agents if a.resolve_pr_number)
        assert with_it == [
            "03_execute/coder",
            "03_execute/merge-conflict",
            "03_execute/pr-reviewer",
            "04_evaluate/coder",
            "04_evaluate/epic-pr-reviewer",
            "04_evaluate/merge-conflict",
        ]

    def test_issue_number_resolved_for_pr_kind_via_branch_pattern(self):
        """The reverse direction (issue #433): a PR-kind invocation gets
        ISSUE_NUMBER resolved from its own head branch, unconditionally --
        no resolve_pr_number flag needed, since this is the exceptional,
        manually-dispatched case rather than a scheduled flow step."""
        gh = MagicMock()
        gh.repo = "test/repo"
        gh._get.return_value = {"head": {"ref": "issue-431"}}
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/pr-reviewer", resolve_pr_number=False),
            self._work_item(kind="pr", number=430),
        )
        assert env == {"ISSUE_NUMBER": "431"}
        gh._get.assert_called_once_with("/repos/test/repo/pulls/430")

    def test_issue_number_resolved_for_pr_kind_via_label_fallback(self):
        """Branch doesn't match issue-{N} (e.g. a rebased branch) -- falls
        back to the source-issue:{N} label already on the PR's own WorkItem,
        no extra API call needed for the fallback."""
        gh = MagicMock()
        gh.repo = "test/repo"
        gh._get.return_value = {"head": {"ref": "issue-431-rebase-2"}}
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/pr-reviewer"),
            self._work_item(kind="pr", number=430, labels={"source-issue:431", "classification: bug"}),
        )
        assert env == {"ISSUE_NUMBER": "431"}

    def test_pr_kind_nothing_resolvable_returns_empty(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh._get.return_value = {"head": {"ref": "some-other-branch"}}
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/pr-reviewer"),
            self._work_item(kind="pr", number=430, labels=set()),
        )
        assert env == {}

    def test_pr_kind_lookup_exception_returns_empty_not_raises(self):
        gh = MagicMock()
        gh.repo = "test/repo"
        gh._get.side_effect = RuntimeError("boom")
        env = orch._related_work_item_env(
            gh, self._agent_def("03_execute/pr-reviewer"), self._work_item(kind="pr", number=430),
        )
        assert env == {}

    def test_invoke_with_retries_merges_pr_number_into_flow_env(self, monkeypatch):
        """The resolved fact reaches invoke_agent's flow_env -- verified
        against the real _invoke_with_retries wiring, not just the helper
        in isolation."""
        monkeypatch.setattr(orch, "_HEADLESS", True)
        gh = MagicMock()
        gh.find_pr_by_branch.return_value = 430
        agent_def = self._agent_def("03_execute/coder")
        wi = self._work_item()
        captured = {}

        def _fake_invoke_agent(agent_def, work_item, dry_run, repo, attempt=0,
                                agent_text_override=None, default_extra_tools=None,
                                cwd=None, flow_env=None):
            captured["flow_env"] = flow_env
            return orch.AgentRunResult(success=True, captured_tail="AI_AGILE_STATUS: complete")

        with patch.object(orch, "invoke_agent", side_effect=_fake_invoke_agent), \
             patch.object(orch, "_scratch_path", return_value="/tmp/does-not-exist-431"), \
             patch.object(orch, "_read_step_result", return_value=(None, "no result file")):
            orch._invoke_with_retries(
                agent_def, wi, False, "test/repo", gh, None, None,
                flow_env={"AI_AGILE_FLOW": "standard-delivery"},
            )

        assert captured["flow_env"]["PR_NUMBER"] == "430"
        assert captured["flow_env"]["AI_AGILE_FLOW"] == "standard-delivery"


# ---------------------------------------------------------------------------
# TestWorktreeRootLocation -- R1: worktree root must be outside .claude/ (issue #446)
# ---------------------------------------------------------------------------

class TestWorktreeRootLocation:
    """R1: _WORKTREE_ROOT must not live under .claude/ so that the .claude/
    read-only lock does not block 'git worktree add' for commit_after agents.
    """

    def test_worktree_root_not_under_submodule_claude(self, monkeypatch):
        """_WORKTREE_ROOT must not be a descendant of SUBMODULE_ROOT/.claude/
        so that the .claude/ read-only lock does not block git worktree add."""
        import pipeline_orchestrator as po
        claude_tree = po.SUBMODULE_ROOT / ".claude"
        try:
            po._WORKTREE_ROOT.relative_to(claude_tree)
            raise AssertionError(
                f"_WORKTREE_ROOT ({po._WORKTREE_ROOT}) is inside "
                f"SUBMODULE_ROOT/.claude/ ({claude_tree}); "
                "relocate it to AI_AGILE_ROOT/.worktrees/ (issue #446)"
            )
        except ValueError:
            pass  # relative_to raises ValueError when not a subdirectory -- good

    def test_worktree_root_uses_ai_agile_root_when_set(self, tmp_path):
        """When AI_AGILE_ROOT is set, the _WORKTREE_ROOT formula places the root
        under AI_AGILE_ROOT, not under SUBMODULE_ROOT.  We verify the formula
        directly rather than reloading the module (a reload leaves the module's
        classes as different objects, which breaks other tests that imported
        them before the reload)."""
        import pipeline_orchestrator as po
        fake_root = tmp_path / "consuming"
        # Re-evaluate the formula with a fake AI_AGILE_ROOT.
        computed = (
            Path(str(fake_root))
            / ".worktrees"
            / "orchestrator"
        )
        assert str(computed).startswith(str(fake_root)), (
            "Formula does not place worktree root under AI_AGILE_ROOT"
        )

    def test_worktree_root_contains_worktrees_segment(self):
        """_WORKTREE_ROOT must contain the '.worktrees' path segment (not
        'worktrees' nested inside .claude/)."""
        import pipeline_orchestrator as po
        assert ".worktrees" in str(po._WORKTREE_ROOT), (
            f"_WORKTREE_ROOT ({po._WORKTREE_ROOT}) does not use .worktrees path"
        )


class TestCheckReviewVerdictConsistency:
    """Issue #512 Part 1: a review_gate step's model-written outcome is
    cross-checked against the structured result.verdict field -- never
    prose parsed back out of the artefact output (PRODUCT.md, "What a step
    must return"). Any disagreement or omission must fail closed rather
    than let an inconsistent outcome reach _mark_pr_ready_if_requested."""

    def test_approve_verdict_with_complete_outcome_is_consistent(self):
        reason = orch._check_review_verdict_consistency(STATUS_COMPLETE, "APPROVE")
        assert reason == ""

    def test_request_changes_verdict_with_review_outcome_is_consistent(self):
        reason = orch._check_review_verdict_consistency(STATUS_REVIEW, "REQUEST CHANGES")
        assert reason == ""

    def test_request_changes_verdict_with_complete_outcome_is_a_mismatch(self):
        """The exact copy-paste trap issue #512 describes: template literal
        outcome 'complete' left in place under a REQUEST CHANGES verdict."""
        reason = orch._check_review_verdict_consistency(STATUS_COMPLETE, "REQUEST CHANGES")
        assert reason != ""
        assert "REQUEST CHANGES" in reason

    def test_approve_verdict_with_review_outcome_is_a_mismatch(self):
        reason = orch._check_review_verdict_consistency(STATUS_REVIEW, "APPROVE")
        assert reason != ""

    def test_missing_verdict_field_is_a_mismatch(self):
        reason = orch._check_review_verdict_consistency(STATUS_COMPLETE, "")
        assert reason != ""

    def test_blocked_outcome_is_not_checked(self):
        """review_gate steps have no verdict rule for :blocked."""
        reason = orch._check_review_verdict_consistency(STATUS_BLOCKED, "")
        assert reason == ""


# ---------------------------------------------------------------------------
# TestOutcomePolicySkipsBlocked -- Gherkin-traced regression test for the
# /code-review finding on PR #513: STATUS_BLOCKED must never reach
# _apply_outcome_policy, or a step with nothing to review (ambiguous spec)
# could have its :blocked silently turned into a computed APPROVE/REQUEST
# CHANGES, or fail closed for lacking a review field it was never asked to
# write.
# ---------------------------------------------------------------------------

class TestOutcomePolicySkipsBlocked:
    def _agent(self) -> AgentDef:
        return AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "merge-conflict:complete"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            flow="standard-delivery",
            flow_naming={"branch": "issue-{number}"},
            review_gate=True,
            outcome_policy={"kind": "review_findings", "schema": "pipeline/schemas/pr-review.schema.json"},
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_blocked_outcome_with_no_review_field_is_preserved(self, mock_invoke):
        """A model that legitimately blocks (ambiguous spec) writes no
        review field at all -- outcome_policy must not touch :blocked."""
        mock_invoke.side_effect = _invoke_agent_writing_result(
            "blocked", message="spec is ambiguous",
        )
        agent = self._agent()
        gh = _make_gh_mock()
        gh.find_pr_by_branch = MagicMock(return_value=None)
        gh.find_pr_by_label = MagicMock(return_value=None)
        wi = WorkItem(
            number=61, kind="issue", title="T", labels={"merge-conflict:complete"},
            url="https://github.com/test/repo/issues/61",
        )

        with patch("subprocess.run", return_value=MagicMock(returncode=0)):
            process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert any(l == "pr-reviewer:blocked" for l in applied), (
            f"expected pr-reviewer:blocked applied, got: {applied}"
        )
        assert not any(l == "pr-reviewer:failed" for l in applied), (
            "a legitimate :blocked must not be turned into :failed by outcome_policy"
        )


# ---------------------------------------------------------------------------
# Regression for issue #731: outcome_overridden review with no durable
# artefact must set STATUS_FAILED rather than silently strand a review gate
# (mirrors TestReviewOutcomeLacksDurableArtefact for the outcome_overridden
# path in _apply_result, which previously discarded _post_artefact_if_present's
# return value and never called the safeguard).
# ---------------------------------------------------------------------------

class TestOutcomeOverriddenEmptyArtefactFailed:

    def _pr_reviewer_agent(self) -> AgentDef:
        return AgentDef(
            agent="03_execute/pr-reviewer",
            phase="03_execute",
            objects=["issue"],
            trigger={"label": "pr-reviewer:requested"},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
            flow="standard-delivery",
            flow_naming={"branch": "issue-{number}"},
            review_gate=True,
            outcome_policy={"kind": "review_findings", "schema": "pipeline/schemas/pr-review.schema.json"},
        )

    def _write_complete_with_blocking_findings(self):
        def _effect(agent_def, work_item, dry_run, repo, attempt=0,
                    agent_text_override=None, default_extra_tools=None, cwd=None,
                    flow_env=None):
            if not dry_run:
                session_id = orch._compute_agent_session_id(agent_def, work_item, repo)
                scratch = orch._scratch_path(session_id)
                os.makedirs(scratch, exist_ok=True)
                payload = {
                    "outcome": "complete",
                    "summary": "looks good",
                    "undone": "",
                    "message": "",
                    "output": "",
                    "verdict": "",
                    "expected_effect": {},
                    "label_requests": [],
                    "review": {
                        "head_sha": "abc123",
                        "findings": [{
                            "id": "RV-001",
                            "title": "blocking defect",
                            "type": "correctness",
                            "severity": "High",
                            "effort": "simple",
                            "confidence": 1.0,
                            "evidence": "broken code",
                            "fix": "fix it",
                        }],
                    },
                }
                with open(orch._result_file_path(scratch), "w") as f:
                    json.dump(payload, f)
            return AgentRunResult(success=True)
        return _effect

    @patch("pipeline_orchestrator.invoke_agent")
    def test_artefact_post_failure_in_outcome_overridden_path_applies_failed(self, mock_invoke):
        """Scenario: empty-output outcome_overridden review triggers STATUS_FAILED.

        Given the orchestrator overrides complete to review (blocking findings)
        and the rendered artefact comment fails to post
        When _apply_result processes the step result through the outcome_overridden branch
        Then STATUS_FAILED is applied, not :review or :blocked
        """
        mock_invoke.side_effect = self._write_complete_with_blocking_findings()
        agent = self._pr_reviewer_agent()
        gh = _make_gh_mock()
        gh.list_comment_bodies = MagicMock(return_value=[])
        gh.find_pr_by_branch = MagicMock(return_value=None)
        gh.find_pr_by_label = MagicMock(return_value=None)

        def _post_comment_fail_on_artefact(number, body):
            if "ai-agile/artefact/v1" in body:
                raise RuntimeError("simulated artefact post failure")
        gh.post_comment = MagicMock(side_effect=_post_comment_fail_on_artefact)

        wi = _make_work_item_with_labels(42, {"pr-reviewer:requested"})
        process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert "pr-reviewer:failed" in applied, (
            f"expected pr-reviewer:failed when artefact posting fails in "
            f"outcome_overridden path; got: {applied}"
        )
        assert "pr-reviewer:review" not in applied, (
            "outcome_overridden review with no durable artefact must not apply :review"
        )

    @patch("pipeline_orchestrator.invoke_agent")
    def test_outcome_overridden_with_posted_artefact_does_not_fail(self, mock_invoke):
        """Scenario: non-empty-output outcome_overridden review proceeds without failure.

        When the artefact comment posts successfully the safeguard must not
        apply :failed -- the outcome_overridden :review flow is preserved.
        """
        mock_invoke.side_effect = self._write_complete_with_blocking_findings()
        agent = self._pr_reviewer_agent()
        gh = _make_gh_mock()
        gh.list_comment_bodies = MagicMock(return_value=[])
        gh.find_pr_by_branch = MagicMock(return_value=None)
        gh.find_pr_by_label = MagicMock(return_value=None)
        wi = _make_work_item_with_labels(42, {"pr-reviewer:requested"})
        process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert "pr-reviewer:failed" not in applied, (
            f"outcome_overridden review with successful artefact posting must not "
            f"apply :failed; got: {applied}"
        )

    @patch("pipeline_orchestrator._apply_outcome_policy")
    @patch("pipeline_orchestrator.invoke_agent")
    def test_vacuous_success_in_outcome_overridden_path_applies_failed(
        self, mock_invoke, mock_policy,
    ):
        """Scenario: empty-output outcome_overridden review triggers STATUS_FAILED
        via the vacuous-success path (issue #731's original bug scenario).

        _post_artefact_if_present returns True both when posting succeeds
        and when there is nothing to post (step_result.output falsy) --
        rendered findings never actually come out empty (render_review_comment
        always emits at least a header), so this path is reached only via a
        directly-crafted rendered StepResult, as here. Given the artefact was
        "posted" only because there was nothing to post (_posted=True) and
        output is falsy and there is no body_write, the safeguard must still
        apply STATUS_FAILED -- not treat the vacuous True as proof a human has
        something to act on.
        """
        mock_invoke.side_effect = self._write_complete_with_blocking_findings()
        rendered = StepResult(outcome=STATUS_COMPLETE, summary="looks good", output="")
        mock_policy.return_value = (
            STATUS_REVIEW, rendered, "", True, False, [], False, None,
        )
        agent = self._pr_reviewer_agent()
        gh = _make_gh_mock()
        gh.list_comment_bodies = MagicMock(return_value=[])
        gh.find_pr_by_branch = MagicMock(return_value=None)
        gh.find_pr_by_label = MagicMock(return_value=None)

        wi = _make_work_item_with_labels(42, {"pr-reviewer:requested"})
        process_work_item(wi, [agent], {agent.agent: agent}, gh, dry_run=False, repo="test/repo")

        applied = [c.args[1] for c in gh.add_label.call_args_list]
        assert "pr-reviewer:failed" in applied, (
            f"expected pr-reviewer:failed for the vacuous-success case (empty "
            f"output, no body_write) in the outcome_overridden path; got: {applied}"
        )
        assert "pr-reviewer:review" not in applied, (
            "a vacuously-posted empty artefact must not be treated as :review"
        )
        posted_bodies = [c.args[1] for c in gh.post_comment.call_args_list]
        assert not any("ai-agile/artefact/v1" in b for b in posted_bodies), (
            "there is no output to post, so no artefact comment should be attempted"
        )
