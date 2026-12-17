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

## Scenario: Reject duplicate phrase across capability and shared catalogue

**Given** a capability step YAML and the shared step YAML both define the same phrase
**When** the loader reads both sources
**Then** the loader exits with a non-zero status naming the duplicate phrase

## Scenario: Reject scenario step with no matching catalogue entry

**Given** a feature file contains a step whose text matches no phrase in the capability or shared catalogue
**When** the validator runs against the feature file
**Then** the validator exits with a non-zero status naming the file, line, and unmatched phrase

## Scenario: Reject scenario step matching more than one catalogue entry

**Given** a feature file contains a step whose text matches more than one catalogue phrase
**When** the validator runs against the feature file
**Then** the validator exits with a non-zero status naming the file, line, and all matching phrases

## Scenario: Reject scenario step whose kind has no registered executor

**Given** a feature file step matches a catalogue entry whose kind has no registered executor for the repository targets
**When** the validator runs against the feature file
**Then** the validator exits with a non-zero status naming the file, line, and the phrase

## Scenario: Select role from step keyword

**Given** a feature file contains a Given step that matches a catalogue entry with role precondition
**When** the validator processes the step
**Then** the step is accepted and no role error is reported

## Scenario: And and But inherit the previous step role

**Given** a feature file step uses keyword And immediately following a When step
**When** the validator processes the And step
**Then** the validator matches the step against catalogue entries with role action

## Scenario: Reject scenario outline row whose substituted value fails type validation

**Given** a scenario outline step has a typed parameter and an Examples row supplies a value that does not match that type
**When** the validator processes the outline
**Then** the validator exits with a non-zero status naming the file, the row, and the phrase

## Scenario: Reject Then step whose oracle has an empty expected value

**Given** a feature file Then step matches a catalogue observation entry and the oracle expected value is empty
**When** the validator processes the step
**Then** the validator exits with a non-zero status naming the file, line, and phrase

## Scenario: Reject code-backed catalogue entry without a stated reason

**Given** a catalogue YAML entry has the code_backed field set but no reason provided
**When** the validator loads the catalogue
**Then** the validator exits with a non-zero status identifying the entry and the missing reason

## Scenario: Reject scenario with no Then step

**Given** a feature file scenario contains steps but no Then step
**When** the validator processes the scenario
**Then** the validator exits with a non-zero status naming the file and scenario

## Scenario: Report single-use phrases without failing validation

**Given** a feature file uses a phrase that appears in only one scenario across all processed feature files
**When** the validator runs against the feature files
**Then** the validator reports the single-use phrase and exits with status zero if no other errors are present

## Scenario: Exit zero when every step matches exactly one catalogue entry

**Given** every step in every feature file processed matches exactly one catalogue entry with a valid oracle
**When** the validator runs against the feature files
**Then** the validator exits with status zero

## Scenario: Reject Then step whose oracle kind is not in the closed set

**Given** a catalogue entry declares an oracle kind that is not one of equals, contains, matches, absent, count, or exists
**When** the validator runs against a feature file whose Then step matches that entry
**Then** the validator exits with a non-zero status naming the file, line, phrase, and the disallowed oracle kind

## Scenario: Reject catalogue entry that fails schema validation

**Given** a catalogue YAML entry is missing a required field or has a role value that is not one of precondition, action, or observation
**When** the loader reads the catalogue
**Then** the loader exits with a non-zero status naming the file, the entry phrase, and the offending field
