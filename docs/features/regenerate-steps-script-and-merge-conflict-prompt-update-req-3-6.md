# Feature: Regenerate Steps Script and Merge Conflict Prompt Update Req 3 6

## Scenario: regenerate-steps rebuilds step definitions when branch conflicts with base in generated files
**Given** the working branch has merge conflicts with its base in generated step definition files
**When** the `regenerate-steps` pipeline step runs
**Then** the generated step definitions are rebuilt from the current catalogue state and only the generated-steps directory is committed

## Scenario: merge-conflict routes generated step definition conflicts to regenerate-steps
**Given** a merge conflict has occurred in a generated step definition file
**When** the `merge-conflict` agent processes the conflict
**Then** the conflict is sent to `regenerate-steps` and the generated file is not resolved by hand

## Scenario: regenerate-steps pipeline entry declares its trigger and upstream dependencies
**Given** `pipeline.json` defines all pipeline step configurations
**When** `regenerate-steps`'s entry is read from `pipeline.json`
**Then** the entry declares that it is triggered by generated step definition conflicts and lists its upstream pipeline dependencies

## Scenario: regenerate-steps completes with a note and commits nothing when no changes are needed
**Given** the working branch has no pending changes in generated step definition files
**When** the `regenerate-steps` pipeline step runs
**Then** the step completes with a note and commits nothing

## Scenario: merge-conflict agent has write access to product code and read access to test paths and feature files
**Given** the `merge-conflict` agent permissions are configured in `pipeline.json`
**When** the agent processes any merge conflict
**Then** it has write access to product code only, read access to product test paths and feature files, and no other permissions, as declared in `pipeline.json`

## Scenario: merge-conflict agent routes test file conflicts to test-writer
**Given** a merge conflict has occurred in a fixture, executor, or code-backed step file
**When** the `merge-conflict` agent processes the conflict
**Then** the conflict is routed to `test-writer`

## Scenario: merge-conflict agent routes feature file conflicts to design gate
**Given** a merge conflict has occurred in a feature file
**When** the `merge-conflict` agent processes the conflict
**Then** the conflict is routed to the design gate
