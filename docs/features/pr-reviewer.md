# Feature: PR reviewer

The PR reviewer supplies evidence-backed structured findings. Each finding
has a `severity`, an `effort`, and a `type`; whether it blocks APPROVE is
determined by the severity-by-effort grid in `pipeline/review_outcome.py`.
The orchestrator also owns current human-review state, comment rendering,
and PR state changes.

## Scenario: A blocking defect starts a fix cycle

**Given** a high-confidence defect finding not covered by a verified ADR
exception, with severity Critical or High, or severity Medium with `effort`
simple or medium
**When** the reviewer writes it to `result.review.findings`
**Then** the orchestrator marks it `blocking: true` and requests changes

## Scenario: A medium or complex-effort Low or Informational finding does not block

**Given** a Low or Informational finding with `effort: "medium"` or `effort: "complex"`
**When** the orchestrator computes the review outcome
**Then** the finding is in an ACCEPT cell of the grid and is marked `blocking: false`

## Scenario: A simple-effort Low or Informational finding requests changes

**Given** a Low or Informational finding with `effort: "simple"`
**When** the orchestrator computes the review outcome
**Then** the finding is in a FIX cell of the grid and is marked `blocking: true`

## Scenario: A medium-effort Low or Informational finding is flagged for a human decision

**Given** a Low or Informational finding with `effort: "medium"`
**When** the orchestrator computes the review outcome
**Then** the finding's disposition is `ask-human` and it is flagged
prominently in the rendered review -- a human who agrees it matters leaves a
real REQUEST_CHANGES review, which independently hard-blocks

## Scenario: A complex-effort Low or Informational finding is deferred

**Given** a Low or Informational finding with `effort: "complex"`
**When** the orchestrator computes the review outcome
**Then** the finding's disposition is `defer` and it is bundled into a
follow-up GitHub issue the orchestrator raises on the reviewer's behalf

## Scenario: A Medium finding with complex effort is deferred

**Given** a Medium finding with `effort: "complex"`
**When** the orchestrator computes the review outcome
**Then** the finding's disposition is `defer` and it is bundled into a
follow-up GitHub issue the orchestrator raises on the reviewer's behalf

## Scenario: The coder obeys the computed blocking status

**Given** structured review feedback reaches the coder through the review loop
**When** the coder categorizes feedback
**Then** every finding marked `blocking: true` is Required work, and every
other finding is not required -- the coder never recomputes severity, confidence,
ADR validity, or effort to reclassify a finding

## Scenario: Review state is deterministic

**Given** structured findings, current human blockers, standards, and ADRs
**When** the review step completes
**Then** the orchestrator computes APPROVE or REQUEST CHANGES without relying
on an advisory model verdict

## Scenario: The reviewer produces one finding per distinct issue and verifies its evidence

**Given** the same defect independently observed through two or more review
lenses
**When** the reviewer produces structured findings
**Then** it appears once, with severity based on technical impact alone, and
its evidence has been re-checked against the diff or PR-head content before
being reported
