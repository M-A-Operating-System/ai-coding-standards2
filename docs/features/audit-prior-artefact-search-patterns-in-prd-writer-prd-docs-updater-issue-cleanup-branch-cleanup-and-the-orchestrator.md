# Feature: Audit Prior Artefact Search Patterns In Prd Writer Prd Docs Updater Issue Cleanup Branch Cleanup And The Orchestrator

## Scenario: Prior-artefact search pattern ignores comments that embed the artefact marker as a substring
**Given** an issue with a comment that contains the text `ai-agile/artefact/v1` embedded within a larger body but does not start with the HTML comment marker
**When** prd-writer, prd-docs-updater, issue-cleanup, branch-cleanup, or the orchestrator runs its prior-artefact search against that issue
**Then** no prior artefact is detected

## Scenario: Legitimate prior artefact comments are still detected after the pattern change
**Given** an issue with a comment whose body begins with the text `<!-- ai-agile/artefact/v1 by`
**When** prd-writer, prd-docs-updater, issue-cleanup, branch-cleanup, or the orchestrator runs its prior-artefact search against that issue
**Then** the prior artefact is detected
