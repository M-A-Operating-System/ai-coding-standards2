# Feature: Step-level parameters: agent prompt injection, --print-prompt, and docs

## Scenario: Agent step prompt includes parameters in Runtime context
**Given** a step of type `agent` in `pipeline.json` declares a `parameters` field with one or more name-value entries
**When** the orchestrator renders the prompt for that step
**Then** the Runtime context block of the prompt contains each declared parameter as a line of the form `AI_AGILE_PARAM_KEY=value`

## Scenario: --print-prompt output includes step parameters
**Given** a step of type `agent` in `pipeline.json` declares a `parameters` field
**When** the orchestrator is invoked with `--print-prompt` for that step
**Then** the printed prompt's Runtime context block includes each declared parameter as a line of the form `AI_AGILE_PARAM_KEY=value`

## Scenario: Headless and --interactive-result resolve identical parameters
**Given** a step of type `agent` in `pipeline.json` declares a `parameters` field
**When** the step prompt is resolved in headless mode
**And** the same step prompt is resolved via `--interactive-result`
**Then** the Runtime context block in both outputs lists identical parameter names and values

## Scenario: Generated schema reference lists step parameters
**Given** a step in `pipeline.json` declares a `parameters` field
**When** the schema reference is generated
**Then** the generated reference and the per-step table for that step include each declared parameter

## Scenario: PRODUCT.md documents the parameters field, naming convention, and reserved prefix
**Given** `PRODUCT.md` is the authoritative documentation for the pipeline
**When** an operator reads the section describing step-level parameters
**Then** `PRODUCT.md` describes the `parameters` field, the `AI_AGILE_PARAM_` environment variable naming convention, and the reserved prefix

## Scenario: Agent steps without parameters are unaffected
**Given** an existing agent step in `pipeline.json` does not declare a `parameters` field
**When** the orchestrator builds the prompt for that step
**Then** the Runtime context block contains no `AI_AGILE_PARAM_` parameter entries
