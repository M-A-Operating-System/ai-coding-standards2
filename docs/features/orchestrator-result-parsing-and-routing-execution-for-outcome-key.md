# Feature: Orchestrator Result Parsing And Routing Execution For Outcome Key

## Scenario: Unknown outcome_key is rejected as malformed with the key named in the error

**Given** a step result file with `outcome: "review"` and an `outcome_key` value that does not match any declared route for that step
**When** the orchestrator parses the result
**Then** the result is rejected as malformed and the error message names the unrecognised key

## Scenario: Blocked result with outcome_key is rejected as malformed

**Given** a step result file with `outcome: "blocked"` and an `outcome_key` field present
**When** the orchestrator parses the result
**Then** the result is rejected as malformed

## Scenario: Matching outcome_key triggers full routing label sequence and artefact comment

**Given** a step result file with `outcome: "review"` and a valid `outcome_key` matching a declared route
**When** the orchestrator processes the result
**Then** the routing step's `:review` label is cleared, every `also_clear` step's `:complete` and gate label is cleared, `{target}:requested` is applied, and an artefact comment is posted whose heading combines the key and routing step name and whose body is the routing step's summary

## Scenario: Routed target runs in review mode with routing reason in its prompt

**Given** a step result file with `outcome: "review"` and a valid `outcome_key` matching a declared route to an earlier step
**When** the orchestrator invokes the routed target
**Then** the target runs with `AI_AGILE_INVOCATION_MODE=review` set and the routing reason is present in the prompt supplied to that target

## Scenario: Result with no outcome_key follows existing review_loop path unchanged

**Given** a step result file with `outcome: "review"` and no `outcome_key` field
**When** the orchestrator processes the result
**Then** the step is handled by the existing review_loop path and no routing label changes are applied

## Scenario: Headless and interactive-result paths produce the same outcome for a routed result

**Given** a step result file with `outcome: "review"` and a valid `outcome_key` matching a declared route
**When** the orchestrator processes the result via the headless execution path
**And** the orchestrator processes the same result via the `--interactive-result` path
**Then** both paths apply the same label changes and post the same artefact comment
