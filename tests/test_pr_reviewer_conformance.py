"""Conformance tests for the focused single-pass pr-reviewer prompt."""
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
PROMPT = REPO_ROOT / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as po


def _text() -> str:
    return PROMPT.read_text()


def test_severity_escalation_and_no_escalation_do_not_both_appear():
    """Step 2 once said corroboration escalates severity by one level while
    Step 4 said corroboration does not automatically raise it -- a direct
    contradiction. Severity must be based on technical impact only, and
    corroboration may inform confidence instead."""
    text = _text()
    assert "escalate its severity" not in text
    assert "corroboration across lenses does not" in text or "corroboration does not" in text


def test_review_is_one_integrated_examination_without_personas():
    """The four lenses (Step 2) are coverage criteria applied within a
    single integrated examination -- not a full-diff sweep per lens, no
    separate context per lens, no persona flavor text -- not a return to
    the four-persona structure this PR removed."""
    text = _text()
    assert "one integrated examination" in text or "one integrated pass" in text
    assert "four lenses" in text
    assert "restart the review, refetch the same evidence" in text
    assert "sweep the diff once per lens" not in text
    assert "Defensive Programmer" not in text
    assert "Security Analyst" not in text
    assert "QA Engineer" not in text
    assert "Standards Compliance" not in text


def test_review_includes_a_verification_step():
    """Step 3: a targeted self-check against evidence already gathered --
    not an unrestricted second review of the entire PR -- that a draft
    finding must survive before Step 4 reports it. A genuinely new concrete
    defect surfaced while verifying is recorded, not suppressed."""
    text = _text()
    assert "Verify each draft finding" in text
    assert "drop the finding" in text
    assert "not an\nunrestricted second review of the entire PR" in text or \
        "not an unrestricted second review of the entire PR" in text
    assert "record and verify that defect too rather than suppressing it" in text


def test_prompt_keeps_required_review_inputs():
    text = _text()
    assert "approved PDD" in text
    assert "selected standards" in text
    assert "ADRs" in text
    assert "PR-head" in text


def test_prompt_removes_redundant_state_and_review_work():
    text = _text()
    assert "MERGEABLE=" not in text
    assert "HUMAN_BLOCK_REVIEWERS" not in text
    assert "PRIOR=" not in text
    assert "derive a verdict" in text
    assert "Do not load every standard" in text
    assert "Do not manually reproduce schema validation" in text


def test_prompt_leaves_human_review_state_to_orchestrator():
    text = _text()
    assert "checks current human-review state" in text
    assert "Write only `$AI_AGILE_SCRATCH/result.json`. Never modify source files or GitHub state." in text


def test_result_json_remains_required():
    text = _text()
    assert "$AI_AGILE_SCRATCH/result.json" in text
    assert '"review"' in text


def test_prompt_forbids_copying_blocking_from_a_prior_rendered_comment():
    """pr-review.schema.json's Finding definition has no `blocking` property
    (additionalProperties: false) -- that field is the orchestrator's own
    computed verdict, added only when it renders a review comment for
    coder's Mode B. Step 1 has the model read artefact comments for PDD
    context, which on a re-run includes its own prior rendered review
    showing that annotation; without an explicit warning, the model
    reproduces it in result.json and fails schema validation outright,
    aborting the review (seen in practice on issue #498's epic-completion
    PR once a prior review had already been rendered)."""
    text = " ".join(_text().split())
    assert "never carries `blocking`" in text or "never carries blocking" in text
    assert "fails schema validation" in text


def test_pr_reviewer_still_allows_github_reads():
    agents, _ = po.load_pipeline(PIPELINE)
    step = next(a for a in agents if a.agent == "03_execute/pr-reviewer")
    assert "Bash(gh api *)" in step.extra_allowedTools


def test_failed_evidence_ends_blocked_not_a_clean_review():
    """A failed evidence call must end as blocked, never as an empty (clean)
    review. The orchestrator skips the outcome policy for a blocked result, so
    no `review` is needed."""
    text = _text()
    assert '"outcome": "blocked"' in text
    assert "Never interpret failed retrieval as evidence of absence" in text
    # The general failure rule comes before the no-PR path in Step 0.
    assert text.index("## Failed evidence") < text.index("## Step 0")
