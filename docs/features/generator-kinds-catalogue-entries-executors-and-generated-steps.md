# Feature: Generator Kinds Catalogue Entries Executors And Generated Steps

## Scenario: Generator accepts all product-verification kinds
**Given** `scripts/generate_steps.py` has been extended to include the eight product-verification kinds
**When** the generator is invoked with `--check` against a step definition file that uses one or more of `records`, `exit`, `repository`, `content`, `labels`, `comments`, `agent`, or `workflow`
**Then** the generator exits with no errors and all specified kinds are recognised

## Scenario: Catalogue entries for repository and workflow kinds pass validation
**Given** `docs/features/product-verification/_steps/repository.yaml` and `docs/features/product-verification/_steps/workflow.yaml` are present in the repository
**When** the catalogue validator is run against both files
**Then** both files pass validation with no errors

## Scenario: Executors for repository and workflow kinds have passing tests
**Given** executor modules for the `repository` and `workflow` observable kinds exist under `tests/support/executors/`
**When** the executor test suite is run
**Then** all tests for the `repository` and `workflow` executors pass

## Scenario: Generated step definitions leave product-verification scenarios pending
**Given** the generated step definition files for the three product-verification feature files are committed to the repository
**When** the test runner executes the product-verification scenarios
**Then** all 43 scenarios are reported as pending and no scenarios fail due to missing implementations

## Scenario: New executors are verified through the design's own mechanisms
**Given** the new executors for the `repository` and `workflow` kinds exist
**When** their behaviour is verified
**Then** they are exercised through the world support and the step catalogue, and no mock stands in for an executor to make a test pass
