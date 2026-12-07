# Feature: Core Implementation Schema Disposition Grid And Reviewer Prompts

## Scenario: Valid finding passes schema validation

**Given** a finding object with `severity`, `effort`, and `type` fields populated with valid values
**When** the finding is validated against `pr-review.schema.json`
**Then** validation succeeds with no errors

## Scenario: Finding missing a required field fails schema validation

**Given** a finding object missing one of the required fields: `severity`, `effort`, or `type`
**When** the finding is validated against `pr-review.schema.json`
**Then** validation fails with an error indicating the missing required field

## Scenario: Finding with blocking field fails schema validation

**Given** a finding object that includes a `blocking` field
**When** the finding is validated against `pr-review.schema.json`
**Then** validation fails with an error indicating `blocking` is not a permitted field

## Scenario: Reviewer emits both severity and effort scores on every finding

**Given** the pr-reviewer or codebase-reviewer agent processes a pull request
**When** the agent produces a finding
**Then** the finding output contains both a `severity` score and an `effort` score

## Scenario: Finding without effort field defaults to FIX disposition

**Given** a finding with a `severity` value and no `effort` field
**When** `finding_blocks` evaluates the finding
**Then** the function returns true, treating the finding as requiring a fix

## Scenario: ADR exception overrides FIX disposition

**Given** a finding that the disposition grid would classify as FIX
**And** an approved ADR exception covers the finding
**When** `finding_blocks` evaluates the finding
**Then** the function returns false

## Scenario: Low or Informational finding with simple effort produces REQUEST CHANGES

**Given** a finding with `severity` of "Low" or "Informational" and `effort` of "Simple"
**When** `finding_blocks` evaluates the finding
**Then** the reviewer action is REQUEST CHANGES

## Scenario: Low or Informational finding with medium effort is flagged for human review

**Given** a finding with `severity` of "Low" or "Informational" and `effort` of "Medium"
**When** `finding_blocks` evaluates the finding
**Then** the finding is flagged for human review rather than immediately blocking or passing

## Scenario: Low or Informational finding with complex effort is routed to follow-up issue

**Given** a finding with `severity` of "Low" or "Informational" and `effort` of "Complex"
**When** `finding_blocks` evaluates the finding
**Then** the finding is routed to a follow-up issue rather than blocking the current PR
