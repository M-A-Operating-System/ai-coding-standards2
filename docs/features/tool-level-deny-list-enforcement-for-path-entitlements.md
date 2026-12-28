# Feature: Tool Level Deny List Enforcement For Path Entitlements

## Scenario: read path rule injects editing and writing deny patterns at step execution time
**Given** a step in `pipeline.json` declares a `read` path rule for a specific path
**When** the orchestrator spawns that step
**Then** the step's effective deny list includes editing and writing tool deny patterns for that path

## Scenario: none path rule injects reading and searching deny patterns in addition to editing and writing
**Given** a step in `pipeline.json` declares a `none` path rule for a specific path
**When** the orchestrator spawns that step
**Then** the step's effective deny list includes reading, searching, editing, and writing tool deny patterns for that path

## Scenario: interpreter-wrapped shell command bypass limitation is documented as a known constraint in PRODUCT.md
**Given** tool-level deny list enforcement is in place
**When** PRODUCT.md is inspected
**Then** PRODUCT.md documents the limitation that Bash commands reaching a path through an interpreter wrapper bypass the tool deny patterns as a known constraint

## Scenario: steps without path_rules have an unaffected effective deny list
**Given** a step in `pipeline.json` declares no `path_rules`
**When** the orchestrator spawns that step
**Then** the step's effective deny list is built exactly as it was before this change with no additional deny patterns injected
