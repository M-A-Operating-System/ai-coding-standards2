"""Tests for issue #565: sizer gating in standard-delivery.

Covers the two scenarios added to docs/features/pipeline.md:

  - build-affecting steps blocked while sizer is pending or in progress
  - issue flows through standard-delivery after sizer pass-through

Sizing is NOT duplicated as a second step inside standard-delivery (the
00_ondemand/sizer agent stays a single step, in its own standalone "sizer"
flow -- agent names are a global key throughout the orchestrator, including
pipeline_map, so the same agent cannot safely appear in two flows). Instead:

  - A new scripted step, 01_product_docs/request-sizing, triggers right
    after issue-classifier:complete and applies sizer:requested on every
    issue, instead of requiring a human to apply the label. It is a script
    step, not an agent's own label_request (a lifecycle status label like
    sizer:requested is only the orchestrator's to write) and not a
    post_steps hook (post_steps is reserved for pr-reviewer's
    mark-pr-ready.sh, per test_orchestrator_logic.py's own invariant).
  - prd-writer's trigger moves from issue-classifier:complete to
    sizer:complete, so build never starts while sizing is pending.

The structural tests verify pipeline.json encodes this correctly. The
eligibility tests verify _should_run behaviour against the scenarios.
"""
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

from pipeline_orchestrator import (
    AgentDef,
    WorkItem,
    _should_run,
    _post_sizer_epic_setup,
    _apply_epic_integration,
    _apply_result,
    _create_epic_integration_branch,
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    STATUS_REVIEW,
    StepResult,
    load_pipeline,
    pipeline_by_name,
)

PIPELINE_PATH = Path(__file__).parent.parent / "pipeline" / "pipeline.json"


def _agents_by_name():
    agents, _ = load_pipeline(PIPELINE_PATH)
    return {a.agent: a for a in agents}


def _all_agents():
    agents, _ = load_pipeline(PIPELINE_PATH)
    return agents


def _wi(labels):
    return WorkItem(
        number=1, kind="issue", title="t",
        labels=set(labels), url="https://github.com/x/y/issues/1",
    )


def _noop_gh():
    gh = MagicMock()
    gh._get.return_value = []
    return gh


# ---------------------------------------------------------------------------
# Structural: pipeline.json wires sizer before prd-writer in standard-delivery
# ---------------------------------------------------------------------------

class TestSizerGatingStructure:
    """Verify pipeline.json encodes the correct sizer->prd-writer chain
    without duplicating 00_ondemand/sizer across flows."""

    def test_sizer_is_not_duplicated_into_standard_delivery(self):
        """00_ondemand/sizer stays a single step, in its own standalone flow --
        not a second copy inside standard-delivery. Agent names are a global
        key throughout the orchestrator (pipeline_map, validate.py, the
        Mermaid generator); duplicating one across flows breaks all three."""
        import json
        raw = json.loads(PIPELINE_PATH.read_text())
        sd_agents = [s["agent"] for s in raw["flows"]["standard-delivery"]["steps"]]
        assert "00_ondemand/sizer" not in sd_agents

    def test_issue_classifier_does_not_request_sizing_itself(self):
        """sizer:requested is a lifecycle status label -- only the
        orchestrator may write it (pipeline/validate.py's lifecycle-label
        check); issue-classifier's own allowed_labels must not include it."""
        a = _agents_by_name()
        allowed = a["01_product_docs/issue-classifier"].allowed_labels.get("add", [])
        assert "sizer:requested" not in allowed

    def test_request_sizing_step_requests_sizing(self):
        """The scripted 01_product_docs/request-sizing step (not an agent's
        own label_request, not a post_steps hook -- post_steps is reserved
        for pr-reviewer's mark-pr-ready.sh) is what actually applies
        sizer:requested, triggered right after issue-classifier completes."""
        a = _agents_by_name()
        step = a["01_product_docs/request-sizing"]
        assert step.trigger["label"] == "issue-classifier:complete"
        assert step.dependencies == ["01_product_docs/issue-classifier"]

    def test_prd_writer_triggers_on_sizer_complete(self):
        """prd-writer must trigger on sizer:complete, not issue-classifier:complete."""
        a = _agents_by_name()
        assert a["01_product_docs/prd-writer"].trigger["label"] == "sizer:complete"

    def test_prd_writer_depends_on_request_sizing(self):
        """prd-writer's dependencies stay same-flow (request-sizing, not the
        cross-flow 00_ondemand/sizer -- pipeline.json's dependency validator
        requires a step's dependencies to be steps of its own flow); the
        actual sizer gate is expressed via trigger label."""
        a = _agents_by_name()
        assert a["01_product_docs/prd-writer"].dependencies == ["01_product_docs/request-sizing"]

    def test_standalone_sizer_flow_unchanged(self):
        """The standalone sizer flow's own trigger (sizer:requested) and
        self-gating behaviour are untouched by this fix."""
        import json
        raw = json.loads(PIPELINE_PATH.read_text())
        sizer_step = next(s for s in raw["flows"]["sizer"]["steps"]
                           if s["agent"] == "00_ondemand/sizer")
        assert sizer_step["trigger"]["label"] == "sizer:requested"
        assert sizer_step.get("self_gates") is True


# ---------------------------------------------------------------------------
# Scenario: build-affecting steps blocked while sizer is pending or in progress
# ---------------------------------------------------------------------------

class TestBuildAffectingStepsBlockedDuringSizing:
    """Feature: pipeline / Scenario: build-affecting steps blocked while sizer
    is pending or in progress.

    Given an issue has been classified (a classification: * label is present)
    and sizer has not yet reached a terminal outcome
    When the pipeline orchestrator evaluates which standard-delivery steps are
    eligible to run
    Then all build-affecting standard-delivery steps from prd-writer onward are
    ineligible to run
    """

    def _prd_writer(self):
        agents, _ = load_pipeline(PIPELINE_PATH)
        return next(a for a in agents
                    if a.agent == "01_product_docs/prd-writer"
                    and a.flow == "standard-delivery")

    def _pipeline_map(self):
        agents, _ = load_pipeline(PIPELINE_PATH)
        return pipeline_by_name(agents)

    def test_prd_writer_not_eligible_after_classification_only(self):
        """issue-classifier:complete alone must not unlock prd-writer."""
        agent = self._prd_writer()
        pm = self._pipeline_map()
        wi = _wi({"classification: bug", "issue-classifier:complete"})
        result = _should_run(agent, wi, wi.labels, pm, None, gh=_noop_gh(), repo="x/y")
        assert result is False

    def test_prd_writer_not_eligible_while_sizer_is_in_progress(self):
        """prd-writer must remain ineligible while sizer:wip is on the issue."""
        agent = self._prd_writer()
        pm = self._pipeline_map()
        wi = _wi({
            "classification: bug", "issue-classifier:complete",
            "request-sizing:complete", "sizer:wip",
        })
        result = _should_run(agent, wi, wi.labels, pm, None, gh=_noop_gh(), repo="x/y")
        assert result is False

    def test_prd_writer_not_eligible_while_sizer_is_in_review(self):
        """prd-writer must remain ineligible while sizer:review is on the issue
        (decomposition proposed, awaiting human approval)."""
        agent = self._prd_writer()
        pm = self._pipeline_map()
        wi = _wi({
            "classification: bug", "issue-classifier:complete",
            "request-sizing:complete", "sizer:review",
        })
        result = _should_run(agent, wi, wi.labels, pm, None, gh=_noop_gh(), repo="x/y")
        assert result is False


# ---------------------------------------------------------------------------
# Scenario: issue flows through standard-delivery after sizer pass-through
# ---------------------------------------------------------------------------

class TestIssueFlowsAfterSizerPassThrough:
    """Feature: pipeline / Scenario: issue flows through standard-delivery after
    sizer pass-through.

    Given an issue has been classified and sizer has determined it fits one
    development cycle (sizer reached a terminal outcome without applying the
    epic label)
    When the pipeline orchestrator evaluates which standard-delivery steps are
    eligible next
    Then prd-writer becomes eligible and the issue proceeds through
    standard-delivery without added waiting
    """

    def _prd_writer(self):
        agents, _ = load_pipeline(PIPELINE_PATH)
        return next(a for a in agents
                    if a.agent == "01_product_docs/prd-writer"
                    and a.flow == "standard-delivery")

    def _pipeline_map(self):
        agents, _ = load_pipeline(PIPELINE_PATH)
        return pipeline_by_name(agents)

    def test_prd_writer_eligible_after_sizer_passthrough(self):
        """After sizer:complete without epic, prd-writer must be eligible."""
        agent = self._prd_writer()
        pm = self._pipeline_map()
        wi = _wi({
            "classification: bug",
            "issue-classifier:complete",
            "request-sizing:complete",
            "sizer:complete",
        })
        result = _should_run(agent, wi, wi.labels, pm, None, gh=_noop_gh(), repo="x/y")
        assert result is True

    def test_prd_writer_blocked_by_epic_after_sizer_decomposition(self):
        """After sizer decomposes (applies epic), prd-writer must be excluded."""
        agent = self._prd_writer()
        pm = self._pipeline_map()
        wi = _wi({
            "classification: bug",
            "issue-classifier:complete",
            "request-sizing:complete",
            "sizer:complete",
            "epic",
        })
        result = _should_run(agent, wi, wi.labels, pm, None, gh=_noop_gh(), repo="x/y")
        assert result is False


# ---------------------------------------------------------------------------
# Conformance: sizer.md contains the in-flight coder progress guard (issue #637)
# ---------------------------------------------------------------------------

class TestSizerInflightGuard:
    """Conformance tests verifying sizer.md contains Step 0b -- the in-flight
    coder progress guard that blocks decomposition when the coder has already
    committed work or a code PR exists.

    Traced scenarios (docs/features/sizer.md):
      - Sizer blocks when code branch has commits past the placeholder (R1)
      - Sizer blocks when an open or merged code PR exists (R2)
      - Sizer proceeds normally when no coder progress exists (R3)
    """

    SIZER_MD = Path(__file__).parent.parent / ".claude" / "agents" / "00_ondemand" / "sizer.md"

    def _text(self) -> str:
        assert self.SIZER_MD.exists(), f"sizer agent not found: {self.SIZER_MD}"
        return self.SIZER_MD.read_text()

    def _guard_section(self, text: str) -> str:
        """Extract the Step 0b guard section text."""
        start = text.find("Step 0b")
        assert start != -1, "Step 0b not found in sizer.md"
        end = text.find("## Step 1", start)
        return text[start:end] if end != -1 else text[start:]

    def test_guard_step_present(self):
        """sizer.md must contain Step 0b -- the in-flight coder progress guard."""
        assert "Step 0b" in self._text()

    def test_guard_checks_branch_commit_count(self):
        """Guard must check commit count on the code branch (R1: branch commits)."""
        section = self._guard_section(self._text())
        assert "ahead_by" in section

    def test_guard_checks_placeholder_commit(self):
        """Guard must distinguish the placeholder commit from real coder commits (R1)."""
        section = self._guard_section(self._text())
        assert "placeholder" in section.lower()

    def test_guard_checks_open_pr(self):
        """Guard must check for an open code PR on the issue branch (R2)."""
        section = self._guard_section(self._text())
        assert "state=open" in section

    def test_guard_checks_merged_pr(self):
        """Guard must check for a merged code PR by inspecting merged_at (R2)."""
        section = self._guard_section(self._text())
        assert "merged_at" in section

    def test_guard_writes_blocked_outcome(self):
        """Guard must write outcome: blocked when in-flight work is detected (R1, R2)."""
        section = self._guard_section(self._text())
        assert '"blocked"' in section

    def test_guard_no_epic_label_request(self):
        """Guard blocked result must not request the epic label (R1, R2)."""
        section = self._guard_section(self._text())
        assert '"epic"' not in section

    def test_guard_no_label_requests_at_all(self):
        """Guard blocked result must request neither epic nor blocked labels
        (AC1) -- the correct result.json example carries no label_requests
        field at all, so this covers both without a string match on
        'blocked', which also appears legitimately in the outcome field."""
        section = self._guard_section(self._text())
        assert "label_requests" not in section

    def test_guard_appears_before_step_4(self):
        """Guard must appear before Step 4 sub-issue creation, satisfying the
        'runs before any sub-issue creation attempt' requirement (R1, R2, R3)."""
        text = self._text()
        guard_pos = text.find("Step 0b")
        step4_pos = text.find("## Step 4")
        assert guard_pos != -1, "Step 0b not found in sizer.md"
        assert step4_pos != -1, "Step 4 not found in sizer.md"
        assert guard_pos < step4_pos

    def test_step_0_continues_to_0b_not_step_1(self):
        """Step 0 must direct the first-run path to Step 0b, not directly to Step 1,
        so the guard cannot be bypassed (R3: normal path still goes through 0b)."""
        text = self._text()
        step0_section = text[:text.find("## Step 0b")]
        assert "Step 0b" in step0_section
        assert "Continue to Step 1" not in step0_section

    def test_guard_proceeds_to_step_1_when_clean(self):
        """Step 0b itself must route on to Step 1 when no in-flight reason was
        recorded, not just note that Step 0 points at Step 0b (R3)."""
        section = self._guard_section(self._text())
        assert "Step 1" in section

    def test_guard_distinguishes_not_found_from_other_api_errors(self):
        """Each check must fail loud on a genuine API error rather than folding
        it into the same fallback as 'branch/PR not found' (RV-001, STD-ARCH-014)."""
        section = self._guard_section(self._text())
        assert "not found" in section.lower()
        assert "could not confirm" in section.lower()


# ---------------------------------------------------------------------------
# Conformance: sizer.md does not contain the removed Step 4c2 (issue #823)
# ---------------------------------------------------------------------------

class TestSizerNoBranchCreation:
    """Conformance tests verifying sizer.md no longer contains Step 4c2 --
    the integration branch creation that was moved to the orchestrator.

    Traced scenarios (docs/features/sizer.md issue #823):
      - Sizer does not attempt REST ref creation (R4)
      - Sizer does not end blocked when ref creation is refused (R4)
    """

    SIZER_MD = Path(__file__).parent.parent / ".claude" / "agents" / "00_ondemand" / "sizer.md"

    def _text(self) -> str:
        assert self.SIZER_MD.exists(), f"sizer agent not found: {self.SIZER_MD}"
        return self.SIZER_MD.read_text()

    def test_step_4c2_removed(self):
        """Step 4c2 (sizer-side REST branch creation) must be gone -- the
        orchestrator now owns this operation (issue #823, R4)."""
        assert "4c2" not in self._text()

    def test_no_git_refs_post_in_sizer(self):
        """Sizer must not POST to /git/refs -- that is what the restricted
        session proxy refuses with 403 (issue #823, R4)."""
        assert "git/refs" not in self._text()

    def test_decomposition_result_has_no_label_requests(self):
        """Step 4f result must not include label_requests for epic/blocked --
        the orchestrator applies them after creating the integration branch,
        so labels are only applied when branch creation succeeds (issue #823,
        R2: orchestrator halts without applying labels when branch fails)."""
        text = self._text()
        step4f_start = text.find("### 4f")
        assert step4f_start != -1, "Step 4f not found in sizer.md"
        step5_start = text.find("## Step 5", step4f_start)
        section = text[step4f_start:step5_start] if step5_start != -1 else text[step4f_start:]
        assert '"epic"' not in section
        assert "label_requests" not in section


# ---------------------------------------------------------------------------
# Unit: _post_sizer_epic_setup -- orchestrator creates branch + applies labels
# ---------------------------------------------------------------------------

class TestPostSizerEpicSetup:
    """Scenario: Orchestrator creates integration branch and applies epic labels
    after sizer decomposition (issue #823, R1 / R2 / R5).

    Covers:
      - Branch absent -> created, labels applied (R1)
      - Branch present -> creation skipped, labels still applied (R1)
      - Branch creation fails -> error returned, no labels applied (R2)
      - Labels already present -> no duplicates, no error (R5)
      - Non-decomposition output -> no-op (pass-through)
    """

    def _work_item(self, number: int = 42) -> WorkItem:
        return WorkItem(
            number=number, kind="issue", title="t",
            labels=set(), url=f"https://github.com/x/y/issues/{number}",
        )

    def _step_result(self, output: str) -> StepResult:
        return StepResult(outcome="review", summary="s", output=output)

    def _gh(self, existing_labels=None):
        gh = MagicMock()
        gh._get.return_value = {"default_branch": "main"}
        gh.get_issue_labels.return_value = set(existing_labels or [])
        return gh

    def test_branch_absent_created_and_labels_applied(self):
        """When integration branch does not exist, it is created and epic+blocked
        are applied (Scenario: Orchestrator creates integration branch)."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposed into 2 sub-issues\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ) as mock_create:
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        mock_create.assert_called_once_with("issue-99", "main")
        label_calls = {c.args[1] for c in gh.add_label.call_args_list}
        assert "epic" in label_calls
        assert "blocked" in label_calls

    def test_branch_already_exists_labels_still_applied(self):
        """When integration branch already exists, branch creation is skipped
        but epic+blocked are still applied (Scenario: Orchestrator skips branch
        creation when integration branch already exists)."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposed into 3 sub-issues\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ):
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        label_calls = {c.args[1] for c in gh.add_label.call_args_list}
        assert "epic" in label_calls
        assert "blocked" in label_calls

    def test_branch_creation_fails_returns_error_no_labels(self):
        """When integration branch cannot be created, an error comment body is
        returned and labels are not applied (Scenario: Orchestrator halts with
        recovery command when branch creation fails)."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposed into 2 sub-issues\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value="Could not create branch: permission denied. Run: git push ...",
        ):
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is not None
        assert "git push" in result
        assert "issue-99" in result or "99" in result
        gh.add_label.assert_not_called()

    def test_labels_already_present_no_duplicate(self):
        """When epic+blocked are already on the issue, add_label is not called
        for them (Scenario: Applying the epic labels is idempotent)."""
        gh = self._gh(existing_labels={"epic", "blocked"})
        wi = self._work_item(99)
        wi.labels = {"epic", "blocked"}
        sr = self._step_result("## Sizing: decomposed into 2 sub-issues\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ):
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        gh.add_label.assert_not_called()

    def test_pass_through_output_is_noop(self):
        """When sizer output signals a pass-through (not a decomposition),
        no branch or labels are touched."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: fits one development cycle\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
        ) as mock_create:
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        mock_create.assert_not_called()
        gh.add_label.assert_not_called()

    def test_confirmed_decomposition_triggers_setup(self):
        """Step 5 confirmation output ('decomposition confirmed') also triggers
        epic setup so a failed initial run is recovered on re-run."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposition confirmed\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ) as mock_create:
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        mock_create.assert_called_once_with("issue-99", "main")

    def test_label_application_failure_returns_error(self):
        """When add_label raises for 'epic' or 'blocked', an error string is
        returned so the caller can post a failure comment and block advancement
        (RV-001: label failures must not be silently swallowed)."""
        gh = self._gh()
        gh.add_label.side_effect = Exception("label not found in repo")
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposed into 2 sub-issues\n\n...")

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ):
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is not None
        assert "label" in result.lower() or "epic" in result or "blocked" in result

    def test_blocked_outcome_with_decomposition_output_runs_setup(self):
        """A blocked result that includes decomposition output (sizer created
        sub-issues before hitting a downstream error) still triggers epic setup
        so the integration branch and labels are created even when the sizer
        ended blocked (RV-002: behavior is specified and tested)."""
        gh = self._gh()
        wi = self._work_item(99)
        sr = self._step_result("## Sizing: decomposed into 2 sub-issues\n\n...")
        # Override the outcome field to simulate a blocked result.
        sr = StepResult(
            outcome="blocked", summary="s",
            output="## Sizing: decomposed into 2 sub-issues\n\n...",
        )

        with patch(
            "pipeline_orchestrator._create_epic_integration_branch",
            return_value=None,
        ) as mock_create:
            result = _post_sizer_epic_setup(gh, wi, sr, "org/repo")

        assert result is None
        mock_create.assert_called_once_with("issue-99", "main")
        label_calls = {c.args[1] for c in gh.add_label.call_args_list}
        assert "epic" in label_calls
        assert "blocked" in label_calls


class TestEpicSetupMessageWording:
    """The recovery instruction names the right next step for the sizer step
    that triggered it (issue #823, review finding)."""

    def _failing_setup(self, output):
        gh = MagicMock()
        gh._get.return_value = {"default_branch": "main"}
        gh.get_issue_labels.return_value = set()
        wi = WorkItem(number=7, kind="issue", title="t", labels=set(),
                      url="https://github.com/x/y/issues/7")
        sr = StepResult(outcome="complete", summary="s", output=output)
        with patch("pipeline_orchestrator._create_epic_integration_branch",
                   return_value="permission denied"):
            return _post_sizer_epic_setup(gh, wi, sr, "org/repo")

    def test_decomposition_step_says_to_create_it_before_approving(self):
        message = self._failing_setup("## Sizing: decomposed into 2 sub-issues")
        assert "before applying `sizer:approved`" in message
        assert "git push origin origin/main:refs/heads/issue-7" in message

    def test_confirmed_step_does_not_tell_them_to_approve_again(self):
        """Step 5 runs because sizer:approved was already applied."""
        message = self._failing_setup("## Sizing: decomposition confirmed")
        assert "before applying `sizer:approved`" not in message
        assert "re-run the sizer" in message
        assert "git push origin origin/main:refs/heads/issue-7" in message


class TestApplyEpicIntegration:
    """A failed epic setup makes the step :blocked BEFORE anything is committed
    (issue #823, R2), so there is no :complete label to remove and no stuck state.
    """

    def _gh(self):
        return MagicMock()

    def _wi(self):
        return WorkItem(number=7, kind="issue", title="t", labels=set(),
                        url="https://github.com/x/y/issues/7")

    def _sizer(self):
        agent = _agents_by_name()["00_ondemand/sizer"]
        assert agent.epic_integration_after
        return agent

    def _sr(self):
        return StepResult(outcome="complete", summary="s",
                          output="## Sizing: decomposed into 2 sub-issues")

    def test_failure_downgrades_complete_to_blocked_and_posts_the_cause(self):
        gh = self._gh()
        with patch("pipeline_orchestrator._post_sizer_epic_setup",
                   return_value="branch creation failed"):
            status = _apply_epic_integration(
                gh, self._sizer(), self._wi(), self._sr(), "org/repo", STATUS_COMPLETE)
        assert status == STATUS_BLOCKED
        gh.post_comment.assert_called_once_with(7, "branch creation failed")

    def test_failure_does_not_touch_labels_itself(self):
        """The old design removed :complete and added :blocked after the fact, and
        could leave the issue with neither. Nothing is removed or added here."""
        gh = self._gh()
        with patch("pipeline_orchestrator._post_sizer_epic_setup",
                   return_value="branch creation failed"):
            _apply_epic_integration(
                gh, self._sizer(), self._wi(), self._sr(), "org/repo", STATUS_COMPLETE)
        gh.remove_label.assert_not_called()
        gh.add_label.assert_not_called()

    def test_a_failure_comment_that_cannot_be_posted_still_blocks(self):
        gh = self._gh()
        gh.post_comment.side_effect = Exception("API down")
        with patch("pipeline_orchestrator._post_sizer_epic_setup",
                   return_value="branch creation failed"):
            status = _apply_epic_integration(
                gh, self._sizer(), self._wi(), self._sr(), "org/repo", STATUS_COMPLETE)
        assert status == STATUS_BLOCKED

    def test_failure_leaves_a_gated_review_status_alone(self):
        gh = self._gh()
        with patch("pipeline_orchestrator._post_sizer_epic_setup",
                   return_value="branch creation failed"):
            status = _apply_epic_integration(
                gh, self._sizer(), self._wi(), self._sr(), "org/repo", STATUS_REVIEW)
        assert status == STATUS_REVIEW
        gh.post_comment.assert_called_once()

    def test_success_keeps_the_status_and_posts_nothing(self):
        gh = self._gh()
        with patch("pipeline_orchestrator._post_sizer_epic_setup", return_value=None):
            status = _apply_epic_integration(
                gh, self._sizer(), self._wi(), self._sr(), "org/repo", STATUS_COMPLETE)
        assert status == STATUS_COMPLETE
        gh.post_comment.assert_not_called()

    def test_a_step_that_is_not_a_decomposition_step_is_untouched(self):
        gh = self._gh()
        other = _agents_by_name()["01_product_docs/prd-writer"]
        assert not other.epic_integration_after
        with patch("pipeline_orchestrator._post_sizer_epic_setup") as setup:
            status = _apply_epic_integration(
                gh, other, self._wi(), self._sr(), "org/repo", STATUS_COMPLETE)
        assert status == STATUS_COMPLETE
        setup.assert_not_called()

    def test_no_step_result_is_untouched(self):
        gh = self._gh()
        with patch("pipeline_orchestrator._post_sizer_epic_setup") as setup:
            status = _apply_epic_integration(
                gh, self._sizer(), self._wi(), None, "org/repo", STATUS_COMPLETE)
        assert status == STATUS_COMPLETE
        setup.assert_not_called()


def test_apply_result_decides_the_epic_status_before_committing_it():
    """The ordering is the fix: if the epic setup ran after :complete was applied
    and announced, a failure would need a remove-then-add downgrade that can leave
    the issue with no status label, and the history would show 'complete' first.
    """
    import inspect

    source = inspect.getsource(_apply_result)
    epic = source.index("_apply_epic_integration(")
    # Use rindex: early-return paths (e.g. supervision) may call _apply_terminal_status
    # before epic integration, but the main completion path must come after.
    assert epic < source.rindex("_apply_terminal_status("), (
        "the epic setup must run before the status label is applied")
    assert epic < source.index("_announce_and_prompt("), (
        "the epic setup must run before the closing announcement is posted")
    assert "downgraded" not in source, "the after-the-fact downgrade is gone"
