# Feature: Orchestrator Workflow Regression Tests and Mode Environment Parity

## Scenario: standard-delivery flow passes regression test in headless mode

**Given** a fixture repository is configured for the `standard-delivery` flow with known expected state
**When** the orchestrator runs the full `standard-delivery` flow in headless mode against the fixture
**Then** the regression test asserts the final labels, branch name, commits pushed, and closing announcement match the expected fixture state

## Scenario: standard-delivery flow passes regression test in interactive-result mode

**Given** a fixture repository is configured for the `standard-delivery` flow with known expected state
**When** the orchestrator runs the full `standard-delivery` flow in `--interactive-result` mode against the fixture
**Then** the regression test asserts the final labels, branch name, commits pushed, and closing announcement match the expected fixture state

## Scenario: epic-with-two-children flow passes regression test

**Given** a fixture repository is configured for an epic with two child issues with known expected state
**When** the orchestrator runs the epic flow in both headless and `--interactive-result` modes against the fixture
**Then** the regression test asserts the final labels, branches, commits pushed, and closing announcements for both children match the expected fixture state

## Scenario: regression test fails on unallowlisted WARNING

**Given** the orchestrator produces a WARNING during a fixture run that is not in the reviewed allowlist
**When** the regression test suite processes that run
**Then** the test suite fails and reports the unallowlisted WARNING

## Scenario: Scenario Outline enumerates all invocation modes and environments

**Given** the Scenario Outline test exists in the test suite with an Examples table
**When** the orchestrator source is scanned for conditionals on `interactive_result`, `performed_by`, and GraphQL fallbacks
**Then** every such conditional is covered by at least one row in the Examples table

## Scenario: coverage check fails on new unmapped condition

**Given** a new conditional on `interactive_result`, `performed_by`, or a GraphQL fallback is added to the orchestrator
**When** the companion coverage check runs
**Then** the check fails because the new condition is not named by any Scenario Outline Examples row

## Scenario: full test suite and linters pass with new tests in place

**Given** the regression tests and Scenario Outline are present in the test suite
**When** the full test suite, `pipeline/validate.py`, and ruff are run
**Then** all checks pass with no failures
