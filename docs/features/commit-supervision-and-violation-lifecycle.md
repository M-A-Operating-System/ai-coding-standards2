# Feature: Commit Supervision And Violation Lifecycle

## Scenario: Detect net non-zero change on a read path
**Given** a step has a `read` path rule covering `standards/foo.json`
**When** the step returns with commits that produce a net non-zero change to `standards/foo.json`
**Then** the orchestrator detects a path rule violation before pushing any commits

## Scenario: Net-zero change passes supervision
**Given** a step has a `read` path rule covering `standards/foo.json`
**When** the step returns with commits that change and then fully revert `standards/foo.json` such that the net diff is zero
**Then** the orchestrator does not detect a violation and proceeds to push

## Scenario: Block push and re-invoke via review_loop on violation
**Given** a step with a `review_loop` configured has a `read` path rule covering `standards/foo.json`
**When** the step returns with commits that produce a net non-zero change to `standards/foo.json`
**Then** the commits are not pushed and the step is re-invoked via its `review_loop` with a finding that names `standards/foo.json` as the violating path

## Scenario: Finding names every violating path
**Given** a step with a `review_loop` has `read` path rules covering `standards/foo.json` and `standards/bar.json`
**When** the step returns with commits that produce net non-zero changes to both paths
**Then** the re-invocation finding names both `standards/foo.json` and `standards/bar.json`

## Scenario: Detect uncommitted worktree changes on a protected path
**Given** a step has a `none` path rule covering `.claude/agents/`
**When** the step returns with uncommitted changes present in `.claude/agents/` in the worktree
**Then** the orchestrator detects the worktree violation before pushing any commits

## Scenario: Salvage commit on a protected path blocks the push
**Given** a step has a `read` path rule covering `standards/`
**And** the step exhausts its budget and `scripts/salvage-exhausted-worktree.sh` creates a commit that changes a file under `standards/`
**When** the orchestrator applies supervision to the salvage commit
**Then** the push is blocked and the step outcome is recorded as blocked

## Scenario: Steps with no path_rules are not supervised and push normally
**Given** a step has no `path_rules` configured
**When** the step returns with commits
**Then** the orchestrator skips supervision and pushes the commits without violation checking

## Scenario: No review_loop present ends the step blocked without pushing
**Given** a step with no `review_loop` has a `read` path rule covering `standards/foo.json`
**When** the step returns with commits that produce a net non-zero change to `standards/foo.json`
**Then** the commits are not pushed and the step outcome is set to blocked

## Scenario: Cycle cap reached ends the step blocked without pushing
**Given** a step with a `review_loop` has reached its configured cycle cap
**And** the step returns with commits that produce a net non-zero change on a protected path
**When** the orchestrator applies supervision
**Then** the commits are not pushed and the step outcome is set to blocked
