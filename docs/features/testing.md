# Feature: Testing

## Scenario: the ADR entry covers all required standard exceptions

**Given** `adrs/adrs.json` is readable
**When** the ADR entry for the interim testing exceptions is inspected
**Then** `authorises_exception_to` includes STD-PROC-034, STD-PROC-035, STD-TEST-016, STD-TEST-017, STD-TEST-018, STD-TEST-019, STD-PROC-008, STD-PROC-032, STD-DOC-004, and STD-TEST-010

## Scenario: validate_standards.py passes with the interim ADR in place

**Given** `adrs/adrs.json` contains the interim ADR entry with all required exception authorisations
**When** `pipeline/validate_standards.py` is run against the repository
**Then** the script exits with status code 0

## Scenario: a PR adding a Markdown feature file is not blocked by pr-reviewer

**Given** the interim ADR is present in `adrs/adrs.json`
**When** a PR is opened that adds a Markdown-format Gherkin feature file
**Then** `pr-reviewer` does not raise a blocking standards violation for the new file

## Scenario: the full test suite and linter pass with the ADR in place

**Given** the interim ADR is present in `adrs/adrs.json`
**When** `pipeline/validate.py` and `ruff` are run against the repository
**Then** both complete with exit code 0

## Scenario: plugin registers markers for strict-markers compatibility

**Given** a feature file contains scenarios tagged with custom markers
**When** pytest is run with `--strict-markers`
**Then** the test collection succeeds without an unknown-marker error

## Scenario: plugin records case ID as JUnit property for a plain scenario

**Given** a product test is linked to a scenario tagged `@id:valid-credentials` in `docs/features/auth/login.feature`
**When** the test runs and produces a JUnit XML report
**Then** the JUnit XML for that test contains a property with the case ID `auth/login/valid-credentials`

## Scenario: plugin records case ID with row suffix for a scenario outline

**Given** a scenario outline tagged `@id:read-by-visibility` in `docs/features/auth/login.feature` has an Examples table with a `row` column value `opt-in`
**When** the test runs and produces a JUnit XML report
**Then** the JUnit XML for that test contains a property with the case ID `auth/login/read-by-visibility/opt-in`

## Scenario: --case-id option runs only specified cases

**Given** a test suite contains multiple product tests with distinct `@id:` tags, including `@id:valid-credentials` in `docs/features/auth/login.feature`
**When** pytest is run with `--case-id auth/login/valid-credentials`
**Then** only the test with case ID `auth/login/valid-credentials` is collected and executed

## Scenario: --case-id option bypasses pending exclusion

**Given** a scenario in `docs/features/auth/login.feature` has tags `@id:mfa` and `@pending`
**When** pytest is run with `--case-id auth/login/mfa`
**Then** the test with case ID `auth/login/mfa` is executed regardless of the pending marker

## Scenario: plugin fails run when product test has no case ID tag

**Given** a product test is linked to a scenario with no `@id:` tag
**When** pytest runs the full test suite
**Then** the run exits with a non-zero status code and reports the missing case ID

## Scenario: test.sh with no arguments runs all tests at full level

**Given** `scripts/test.sh` exists and `tests/scopes.yaml` is populated
**When** `scripts/test.sh` is invoked with no arguments
**Then** pytest runs with scope `all` and level `full` and the script exits non-zero if any test fails

## Scenario: test.sh rejects an invalid test level

**Given** `scripts/test.sh` exists
**When** `scripts/test.sh` is invoked with `--test-level invalid`
**Then** the script exits non-zero with an error message indicating the invalid level

## Scenario: test.sh runs all tests and warns when given an unknown scope

**Given** `tests/scopes.yaml` does not contain an entry for `unknown-component`
**When** `scripts/test.sh` is invoked with `--test-scope unknown-component`
**Then** the script runs all tests with scope `all` and prints a warning that the scope is unknown

## Scenario: test.sh always excludes pending cases

**Given** `scripts/test.sh` is invoked with any valid arguments
**When** the command invokes pytest
**Then** pytest is called with `-m "not pending"` to exclude pending-tagged cases

## Scenario: test.sh passes case IDs to the pytest plugin

**Given** `scripts/test.sh` is invoked with a case ID argument `auth/login/valid-credentials`
**When** the command invokes pytest
**Then** pytest is called with `--case-id auth/login/valid-credentials`

## Scenario: test.sh selects tests by level marker

**Given** `scripts/test.sh` is invoked with `--test-level lite`
**When** the command invokes pytest
**Then** pytest selects only tests carrying the `lite` marker

## Scenario: test.sh excludes unmarked tests from non-all scope runs

**Given** a test carries no component marker
**When** `scripts/test.sh` is invoked with `--test-scope testing`
**Then** the unmarked test is not included in the test run

## Scenario: interim ADR no longer lists STD-TEST-018 after delivery

**Given** `adrs/adrs.json` contains the interim testing ADR
**When** its `authorises_exception_to` list is inspected
**Then** it does not include STD-TEST-018 and still includes the other standards the interim ADR covers that are not yet delivered

## Scenario: CI workflow invokes tests only through scripts/test.sh

**Given** the CI workflow that runs the tests
**When** its test step is inspected
**Then** it runs the tests only through `scripts/test.sh` and does not call pytest directly
