# Feature: Mode Parity Violation Lifecycle Completion Reporting And Documentation

## Scenario: Headless mode blocks a step whose commits violate path rules
**Given** a step is configured with `path_rules`
**When** the orchestrator runs the step in headless mode and the step commits files outside its permitted paths
**Then** the step outcome is blocked with the violating paths listed in the reason

## Scenario: Interactive-result mode blocks on the same path violation as headless
**Given** a step is configured with `path_rules`
**When** the orchestrator runs the step with `--interactive-result` and the step commits files outside its permitted paths
**Then** the step outcome is blocked with the same violating paths as it would produce in headless mode

## Scenario: Salvage code path blocks on the same path violation as headless
**Given** a step is configured with `path_rules`
**When** the orchestrator processes the step through the salvage code path and the step commits files outside its permitted paths
**Then** the step outcome is blocked with the same violating paths as it would produce in headless mode

## Scenario: Persistent violation past the cycle cap ends the step blocked
**Given** a step is configured with `path_rules` and a cycle cap
**When** every re-invocation of the step commits files that violate the path rules and the step reaches the cycle cap
**Then** the step ends blocked with a reason that lists each violating path

## Scenario: Artefact comment and step record carry supervision results
**Given** a step is configured with `path_rules`
**When** the orchestrator completes commit supervision for the step
**Then** the step artefact comment lists the paths checked and any violating paths
**And** the step record carries a violation count

## Scenario: PRODUCT.md describes the full commit supervision capability
**Given** `docs/product/orchestrator/PRODUCT.md` exists in the repository
**When** the document content is reviewed
**Then** it contains descriptions of path entitlements, the best-effort tool layer, the supervision guarantee, the violation outcome, and mode parity
