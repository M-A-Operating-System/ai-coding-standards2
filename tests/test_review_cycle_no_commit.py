"""Issue #871: a review-cycle coder that commits nothing must not look routine.

On #801 the coder was re-invoked twice after REQUEST CHANGES, saw the same
prompt it had on its first build, took it for a re-run, verified the old
commit, and returned complete without reading the review. Nothing in the record
said so. Three things are pinned here:

  - the prompt's Runtime context states AI_AGILE_INVOCATION_MODE, so the mode is
    in front of the agent whether or not it inspects its environment;
  - the closing announcement carries the step's own summary from result.json;
  - a review-cycle re-invocation that pushed nothing says so in that summary.
"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))

import pipeline_orchestrator as po  # noqa: E402


def _agent(name="03_execute/coder", commit_after=True, review_loop=None):
    return po.AgentDef(
        agent=name, phase=name.split("/")[0], objects=["issue"],
        trigger={}, dependencies=[], human_gate_after=False,
        human_gate_label=None, description="t", commit_after=commit_after,
        flow="test-flow", flow_naming={"branch": "issue-{number}"},
        review_loop=review_loop,
    )


def _work_item():
    return po.WorkItem(
        number=801, kind="issue", title="T", labels=set(),
        url="https://github.com/test/repo/issues/801",
    )


def _pipeline_map():
    reviewer = _agent("03_execute/pr-reviewer", commit_after=False,
                      review_loop={"re_invoke": "03_execute/coder", "max_cycles": 3})
    coder = _agent()
    return {reviewer.agent: reviewer, coder.agent: coder}


class TestPromptStatesTheInvocationMode:
    def _prompt(self, mode):
        resolved = po._resolve_agent_invocation(
            _agent(), _work_item(), "test/repo", invocation_mode=mode,
        )
        assert resolved is not None
        return resolved.prompt

    def test_review_mode_is_in_runtime_context(self):
        runtime = self._prompt("review").split("## Runtime context")[1]
        assert "AI_AGILE_INVOCATION_MODE=review\n" in runtime.split("Before exiting")[0]

    def test_no_mode_adds_no_line(self):
        assert "AI_AGILE_INVOCATION_MODE=" not in self._prompt(None)

    def test_invoke_agent_passes_the_mode_the_orchestrator_computed(self, monkeypatch):
        seen = {}

        def _record(*a, **k):
            seen.update(k)
            return None

        monkeypatch.setattr(po, "_resolve_agent_invocation", _record)
        po.invoke_agent(
            _agent(), _work_item(), False, "test/repo",
            flow_env={"AI_AGILE_INVOCATION_MODE": "review"},
        )
        assert seen["invocation_mode"] == "review"


class TestNoCommitReviewNote:
    def _note(self, labels, pushed_sha=None, agent=None):
        return po._review_cycle_no_commit_note(
            agent or _agent(), _pipeline_map(), labels, pushed_sha,
        )

    def test_cycle_two_with_no_push_is_flagged(self):
        assert self._note({"review-cycle:2"}) == po.NO_COMMIT_REVIEW_NOTE

    def test_cycle_two_that_pushed_is_not(self):
        assert self._note({"review-cycle:2"}, pushed_sha="abc123") == ""

    def test_the_initial_build_with_no_push_is_not(self):
        assert self._note({"review-cycle:1"}) == ""
        assert self._note(set()) == ""

    def test_a_step_that_is_not_a_reinvoke_target_is_not(self):
        other = _agent("03_execute/other")
        assert self._note({"review-cycle:3"}, agent=other) == ""

    def test_a_step_that_does_not_commit_is_not(self):
        assert self._note({"review-cycle:3"}, agent=_agent(commit_after=False)) == ""


class TestClosingAnnouncementCarriesTheStepsOwnSummary:
    def _posted_summary(self, summary, sentinel_message=""):
        gh = MagicMock()
        po._announce_and_prompt(
            _agent(), _work_item(), "sess", po.STATUS_COMPLETE, sentinel_message, gh,
            pushed_sha="abc123", summary=summary,
        )
        body = gh.post_comment.call_args[0][1]
        return json.loads(body.split("```json\n")[1].split("\n```")[0])["summary"]

    def test_the_result_summary_is_recorded(self):
        assert self._posted_summary("Fixed RV-001.") == "Fixed RV-001."

    def test_the_sentinel_message_is_recorded_when_there_is_no_summary(self):
        assert self._posted_summary("", sentinel_message="needs a person") == "needs a person"

    def test_the_sentinel_message_wins_over_the_steps_own_summary(self):
        """The orchestrator's correction or the blocked reason must not be replaced
        by the model's own (possibly stale) account of the run."""
        assert self._posted_summary(
            "Reviewed the PR; no defects.",
            sentinel_message="outcome_policy override: code-computed verdict is 'review'",
        ) == "outcome_policy override: code-computed verdict is 'review'"


class TestApplyResultIsWiredToThem:
    """_apply_result is too heavy to run here; pin the wiring by its source, as
    test_promise_conformance does for other call-site guarantees."""

    def test_apply_result_passes_the_note_and_the_summary_to_the_announcement(self):
        import inspect
        src = inspect.getsource(po._apply_result)
        assert "_review_cycle_no_commit_note(" in src
        announce = src[src.index("_announce_and_prompt("):]
        assert "summary=" in announce.split(")\n", 1)[0] + announce[:400]
