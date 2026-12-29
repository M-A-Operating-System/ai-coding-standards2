# Feature: Skip If Interactive Path Status Vocabulary And Documentation

## Scenario: Interactive path skips a step when skip_if exits 0
**Given** the orchestrator is running in interactive mode and a pipeline step declares a `skip_if` script
**When** the `skip_if` script is evaluated and exits 0
**Then** the step is not executed and the operator is not prompted for that step

## Scenario: Interactive path displays skip reason when a step is skipped
**Given** the orchestrator is running in interactive mode and a pipeline step declares a `skip_if` script
**When** the `skip_if` script exits 0 and the step is skipped
**Then** the skip reason is printed to the operator before the orchestrator moves to the next step

## Scenario: Interactive path runs a step normally when skip_if exits 1
**Given** the orchestrator is running in interactive mode and a pipeline step declares a `skip_if` script
**When** the `skip_if` script exits 1
**Then** the step prompt appears and the step executes normally

## Scenario: Interactive path blocks a step when skip_if exits with an unexpected code
**Given** the orchestrator is running in interactive mode and a pipeline step declares a `skip_if` script
**When** the `skip_if` script exits with a code other than 0 or 1
**Then** the step enters blocked status rather than running or being silently skipped

## Scenario: statuses.json records skip_if as a valid setter of the skipped status
**Given** `pipeline/statuses.json` has been updated as part of this change
**When** the `:skipped` status entry is read
**Then** the entry records that it may be set by the orchestrator via a step's `skip_if` evaluation, in addition to by a human

## Scenario: PRODUCT.md documents the skip_if exit-status contract and its distinction from exclude_labels
**Given** `PRODUCT.md` has been updated as part of this change
**When** the `skip_if` documentation section is read
**Then** the section states the exit-status contract (0 = skip, 1 = run, other/timeout/missing = blocked) and explains how `skip_if` differs from `exclude_labels`
