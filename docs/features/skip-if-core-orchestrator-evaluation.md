# Feature: Skip If Core Orchestrator Evaluation

## Scenario: skip_if script exits 0 marks step skipped with recorded reason

**Given** the orchestrator is evaluating a step that declares `skip_if` in headless mode
**When** the skip_if script runs and exits with code 0, printing a reason on its last output line
**Then** the step status is set to `{step}:skipped`
**And** the reason from the script's last output line is recorded in an artefact comment
**And** the downstream step becomes eligible to run

## Scenario: skip_if script runs in isolated worktree with required environment

**Given** a step declares `skip_if` and the issue branch has a current head commit
**When** the orchestrator evaluates the skip_if condition
**Then** the script executes inside a read-only throwaway worktree checked out at the branch's current head
**And** the environment includes `AI_AGILE_ISSUE`, `AI_AGILE_PR`, `AI_AGILE_BRANCH_SHA`, and the step's declared parameters
**And** the worktree is removed once the script exits

## Scenario: skip_if script exits 1 runs the step normally

**Given** the orchestrator is evaluating a step that declares `skip_if` in headless mode
**When** the skip_if script exits with code 1
**Then** the step runs normally
**And** no skip-related label is applied to the work item

## Scenario: skip_if script exits with unexpected code blocks the step

**Given** the orchestrator is evaluating a step that declares `skip_if` in headless mode
**When** the skip_if script exits with a code other than 0 or 1
**Then** the step ends in `:blocked` status
**And** the blocked reason names the unexpected exit code

## Scenario: skip_if script timeout blocks the step

**Given** the orchestrator is evaluating a step that declares `skip_if` in headless mode
**When** the skip_if script exceeds its allowed execution time
**Then** the step ends in `:blocked` status
**And** the blocked reason names `timeout`

## Scenario: missing skip_if script blocks the step

**Given** the orchestrator is evaluating a step that declares `skip_if` naming a script
**When** the named script does not exist or cannot be found
**Then** the step ends in `:blocked` status
**And** the blocked reason names `missing`

## Scenario: skipped step with gate does not require gate label

**Given** a step declares both `skip_if` and `human_gate_after`
**When** the skip_if script exits with code 0 and the step is marked skipped
**Then** the pipeline advances to the next eligible step without waiting for the gate label
**And** the gate label is not applied or required for the skipped step
