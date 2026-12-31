# Feature: Code-backed functions and scenario execution for product-verification

## Scenario: Code-backed function unit test fails against a baseline stub
**Given** a code-backed function is implemented as a stub returning the baseline (pre-implementation) behaviour
**When** its unit test runs
**Then** the test fails with an assertion error, not a setup or configuration error

## Scenario: Code-backed function unit test passes against the real implementation
**Given** a code-backed function is fully implemented
**When** its unit test runs
**Then** the test passes

## Scenario: A product-verification scenario fails when its implementing code is reverted
**Given** a product-verification scenario exists and the code-backed functions it depends on are reverted to stubs
**When** the scenario runs
**Then** the scenario fails

## Scenario: A product-verification scenario passes when its implementing code is restored
**Given** the code-backed functions a product-verification scenario depends on are fully implemented
**When** the scenario runs
**Then** the scenario passes and the validate-test-design step removes its pending tag

## Scenario: A product-verification scenario lacking a confirmed prior-fail result retains its pending tag
**Given** a product-verification scenario has not been confirmed to fail when its implementing code is absent
**When** the validate-test-design step runs
**Then** the scenario retains its pending tag and is listed in the PR without being weakened

## Scenario: CI drift check and full suite pass with no drift
**Given** the eight code-backed functions and updated step definitions are present in the codebase
**When** CI runs the drift check, pipeline/validate.py, ruff, and the full test suite
**Then** no drift is reported and all checks pass
