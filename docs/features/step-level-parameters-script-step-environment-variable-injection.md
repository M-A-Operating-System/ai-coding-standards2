# Feature: Step-level parameters: script step environment variable injection

## Scenario: Script step receives declared parameters as environment variables
**Given** a script step in `pipeline.json` declares a parameter `timeout` with value `30` after defaults merging
**When** the orchestrator launches the script step
**Then** the script step's environment contains `AI_AGILE_PARAM_TIMEOUT` set to the string `30`

## Scenario: No undeclared AI_AGILE_PARAM_ variables are present for a script step
**Given** a script step in `pipeline.json` declares only the parameter `timeout`
**When** the orchestrator launches the script step
**Then** no environment variable beginning with `AI_AGILE_PARAM_` other than `AI_AGILE_PARAM_TIMEOUT` is present in the script step's environment

## Scenario: Declared parameter value replaces an inherited AI_AGILE_PARAM_ variable
**Given** the orchestrator's own environment contains `AI_AGILE_PARAM_TIMEOUT=99` and a script step declares the parameter `timeout` with value `30`
**When** the orchestrator launches the script step
**Then** the script step's environment contains `AI_AGILE_PARAM_TIMEOUT` set to `30`

## Scenario: Undeclared inherited AI_AGILE_PARAM_ variable is not present in the script step environment
**Given** the orchestrator's own environment contains `AI_AGILE_PARAM_EXTRA=1` and the step declares no parameter named `extra`
**When** the orchestrator launches the script step
**Then** the script step's environment contains no `AI_AGILE_PARAM_EXTRA`
