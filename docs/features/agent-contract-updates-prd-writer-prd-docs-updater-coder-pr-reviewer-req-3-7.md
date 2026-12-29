# Feature: Agent Contract Updates Prd Writer Prd Docs Updater Coder Pr Reviewer Req 3 7

## Scenario: prd-writer outputs Gherkin with catalogue metadata on a testable issue

**Given** an issue classified with a testable design and at least one falsifiable acceptance condition
**When** the prd-writer agent runs on the issue
**Then** the issue body contains a fenced code block of native Gherkin scenarios each carrying an `@id:` tag and `row` columns
**And** the body contains a `yaml` catalogue block referencing those scenarios
**And** the validator reports no errors

## Scenario: prd-writer blocks when the issue design is untestable

**Given** an issue classified with a design that cannot produce a falsifiable acceptance condition
**When** the prd-writer agent runs on the issue
**Then** the agent returns `outcome: "blocked"`
**And** the result includes a human-readable reason stating why the design is untestable

## Scenario: prd-docs-updater extracts feature file, merges catalogue, tags scenarios pending, and re-validates

**Given** a prd-writer-approved issue body containing a Gherkin fenced block and a yaml catalogue block
**When** the prd-docs-updater agent runs
**Then** a `.feature` file exists at the expected path containing the Gherkin scenarios from the issue body
**And** each added or changed scenario is tagged `@pending` in the feature file
**And** the catalogue entries from the block are merged into the capability or shared catalogue
**And** the validator reports no errors after the merge

## Scenario: coder does not modify a protected path

**Given** a coder invocation whose task would require writing to a protected path
**When** the coder agent processes the task
**Then** the coder does not write to the protected path
**And** the contents of the protected path are identical to their state before the run

## Scenario: coder returns test-disputed outcome when a scenario cannot be implemented as written

**Given** a coder invocation where an accepted Gherkin scenario cannot be implemented without altering its observable contract
**When** the coder agent processes the task
**Then** the coder returns `outcome: "blocked"` with a message starting `test disputed:`
**And** the result includes a reason identifying the specific scenario and the conflict

## Scenario: coder produces unit tests and no other test type

**Given** a coder invocation for a feature requiring automated test coverage
**When** the coder agent produces test files
**Then** every produced test file contains only unit tests
**And** no integration or acceptance test files are created by the coder in that run

## Scenario: pr-reviewer blocks a PR that violates a tests finding class from 06 s5.4

**Given** a pull request that lacks test coverage as required by a blocking `tests` finding class defined in standard 06 s5.4
**When** the pr-reviewer agent reviews the PR
**Then** the pr-reviewer returns a blocking finding citing the specific `tests` finding class from 06 s5.4

## Scenario: existing-flow outputs are unchanged by the contract updates

**Given** a pipeline flow that does not involve test scenarios
**When** any of the four updated agents runs on that flow
**Then** the agent produces the same outputs as before the contract updates were applied
