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

## Scenario: Executor returns pass when oracle holds

**Given** an http executor is configured with an equals oracle and a non-empty expected value
**When** the executor observes a response whose body equals the expected value
**Then** the executor returns pass with both the observed value and expected value recorded

## Scenario: Executor returns fail when oracle does not hold

**Given** an http executor is configured with an equals oracle and an expected value
**When** the executor observes a response whose body differs from the expected value
**Then** the executor returns fail with both the observed value and expected value recorded

## Scenario: Unreadable state fails with a named reason distinct from assertion failure

**Given** an http executor targets a URL that returns an unreadable response
**When** the executor runs the observation
**Then** the executor returns fail with a named reason identifying the unreadable state, and the failure kind is not assertion failure

## Scenario: Empty observation produces a fail result

**Given** an http executor is configured with an equals oracle and a non-empty expected value
**When** the executor observes an empty response body
**Then** the executor returns fail with the empty observation and the expected value both recorded

## Scenario: Generator writes one step file per catalogue phrase

**Given** a step catalogue containing N distinct phrases
**When** `generate_steps.py --target python` runs
**Then** exactly N step definition files exist under `tests/product/python/steps/generated/`, one per phrase

## Scenario: Each generated step file carries the generated-file marker on its first line

**Given** a step catalogue with at least one phrase
**When** `generate_steps.py --target python` runs
**Then** the first line of every file under `tests/product/python/steps/generated/` is the generated-file marker

## Scenario: Generator produces identical output on successive runs

**Given** a step catalogue
**When** `generate_steps.py --target python` runs twice in succession without catalogue changes
**Then** the file contents under `tests/product/python/steps/generated/` are byte-for-byte identical between both runs

## Scenario: Generator removes step files for phrases no longer in the catalogue

**Given** a generated step file exists for a phrase that has been removed from the catalogue
**When** `generate_steps.py --target python` runs
**Then** no step file for the removed phrase exists under `tests/product/python/steps/generated/`

## Scenario: Generator does not touch code-backed steps

**Given** a code-backed step file exists under `tests/product/python/steps/code_backed/`
**When** `generate_steps.py --target python` runs
**Then** the content of the code-backed file is unchanged

## Scenario: Freshness check exits non-zero when a committed file differs from generator output

**Given** a committed step file under `tests/product/python/steps/generated/` differs from the generator output for the current catalogue
**When** `generate_steps.py --check` runs
**Then** the command exits with a non-zero status code

## Scenario: File executor passes when file content satisfies the oracle

**Given** a file executor is configured with an equals oracle and an expected string value
**When** the executor reads a file whose entire content equals the expected value
**Then** the executor returns pass with the observed content and expected value recorded

## Scenario: File executor fails when file content does not satisfy the oracle

**Given** a file executor is configured with an equals oracle and an expected string value
**When** the executor reads a file whose content differs from the expected value
**Then** the executor returns fail with the observed content and expected value recorded

## Scenario: File executor fails with a named reason when the file is unreadable

**Given** a file executor targets a path that does not exist or cannot be opened
**When** the executor runs the observation
**Then** the executor returns fail with a named reason identifying the unreadable file, and the failure kind is not assertion failure

## Scenario: Process executor passes when command output satisfies the oracle

**Given** a process executor is configured with an equals oracle and an expected output value
**When** the executor runs the command and its output equals the expected value
**Then** the executor returns pass with the observed output and expected value recorded

## Scenario: Process executor fails when command output does not satisfy the oracle

**Given** a process executor is configured with an equals oracle and an expected output value
**When** the executor runs the command and its output differs from the expected value
**Then** the executor returns fail with the observed output and expected value recorded

## Scenario Outline: Executor passes for each oracle when the expectation holds

**Given** an http executor is configured with the <oracle> oracle and a matching expected value
**When** the executor observes a response that satisfies the <oracle> condition
**Then** the executor returns pass with the observed value and expected value recorded

Examples:
| oracle   |
| equals   |
| contains |
| matches  |
| absent   |
| count    |
| exists   |

## Scenario Outline: Executor fails for each oracle when the expectation does not hold

**Given** an http executor is configured with the <oracle> oracle and a non-matching expected value
**When** the executor observes a response that does not satisfy the <oracle> condition
**Then** the executor returns fail with the observed value and expected value recorded

Examples:
| oracle   |
| equals   |
| contains |
| matches  |
| absent   |
| count    |
| exists   |

## Scenario: Process executor treats a parameter containing shell metacharacters as a literal argument

**Given** a process executor is configured with a parameter value containing shell metacharacters such as `; echo injected` or `$(echo injected)`
**When** the executor runs
**Then** the parameter value is passed as a literal argument, no shell interprets it, and the observed output does not contain the injected text

## Scenario: Setup failure is reported as a distinct failure kind with a named reason

**Given** an http executor targets a URL where the connection cannot be established before any observation
**When** the executor runs
**Then** the executor returns fail with the failure kind recorded as setup failure and a named reason, not as assertion failure, unreadable, or error

## Scenario: Execution error is reported as a distinct failure kind with a named reason

**Given** an executor encounters an unexpected runtime error during the observation, distinct from a setup failure and not an unreadable state
**When** the executor runs
**Then** the executor returns fail with the failure kind recorded as error and a named reason, not as assertion failure, unreadable, or setup failure

## Scenario: Assertion failure is reported as its own kind and not as any other failure kind

**Given** an http executor is configured with an oracle and the observed response is readable but does not satisfy the oracle condition
**When** the executor runs the observation
**Then** the executor returns fail with the failure kind recorded as assertion failure, not as unreadable, setup failure, or error

## Scenario: Freshness check exits zero when every committed file matches generator output

**Given** every committed step file under `tests/product/python/steps/generated/` matches the generator output for the current catalogue
**When** `generate_steps.py --check` runs
**Then** the command exits with status zero

## Scenario: CI workflow fails when the freshness check detects a stale generated file

**Given** a committed step file under `tests/product/python/steps/generated/` differs from the generator output for the current catalogue
**When** the CI workflow runs `generate_steps.py --target python --check`
**Then** the CI workflow step exits non-zero and the workflow fails

## Scenario: ADR does not authorise an exception to STD-TEST-016 for the generation clause after plan step 2.4 is delivered

**Given** `adrs/adrs.json` contains the interim testing ADR for the testing pipeline design
**When** its `authorises_exception_to` list is inspected after plan step 2.4 (the pytest-bdd generator) is delivered
**Then** the list does not include STD-TEST-016 as an authorised exception for the generation clause (the clause requiring step definitions to be produced by a deterministic script)

## Scenario: Test world provides all required behaviour-assertion kinds

**Given** a workflow test scenario that uses each of the eight behaviour kinds: records, exit, repository, content, labels, comments, agent, and workflow
**When** the test world executes the scenario
**Then** every behaviour assertion resolves without an unimplemented-kind error

## Scenario: Test world initialises a clean repository for each run

**Given** the test world has been used for a prior test run
**When** the test world is initialised for a new run
**Then** the working git repository contains no state from the prior run

## Scenario: Fake gh accepts a supported command

**Given** a workflow test running in the test world with the fake gh on the executable path
**When** the orchestrator invokes a gh subcommand and option set that appears in the supported-commands list
**Then** the fake gh exits with status 0 and returns the fixture response for that command

## Scenario: Fake gh rejects an unsupported command with a named reason

**Given** a workflow test running in the test world with the fake gh on the executable path
**When** the orchestrator invokes a gh subcommand not in the supported-commands list
**Then** the fake gh exits with a non-zero status and its output names the reason for the rejection

## Scenario: Fake gh rejects a GraphQL call with a named reason

**Given** a workflow test running in the test world with the fake gh on the executable path
**When** the orchestrator invokes gh api with a GraphQL query body
**Then** the fake gh exits with a non-zero status and its output names GraphQL as the reason for the rejection

## Scenario: Stub claude writes a schema-valid result file

**Given** a workflow test running in the test world with the stub claude on the executable path
**When** an agent step executes and the stub claude runs
**Then** the stub claude writes a result.json at the declared path that passes the orchestrator's result-schema validation

## Scenario Outline: Each behaviour-assertion kind evaluates the expectation correctly

**Given** a workflow test running in the test world with a step that checks the `<kind>` observable
**When** the step runs against an observation where the expectation `<holds>`
**Then** the executor reports `<outcome>`

Note: an assertion failure is reported as its own named kind and is distinguished from an unreadable state.

| row | kind | holds | outcome |
| --- | --- | --- | --- |
| records-match | records | matches the actual observation | pass |
| records-mismatch | records | does not match the actual observation | assertion failure |
| exit-match | exit | matches the actual observation | pass |
| exit-mismatch | exit | does not match the actual observation | assertion failure |
| repository-match | repository | matches the actual observation | pass |
| repository-mismatch | repository | does not match the actual observation | assertion failure |
| content-match | content | matches the actual observation | pass |
| content-mismatch | content | does not match the actual observation | assertion failure |
| labels-match | labels | matches the actual observation | pass |
| labels-mismatch | labels | does not match the actual observation | assertion failure |
| comments-match | comments | matches the actual observation | pass |
| comments-mismatch | comments | does not match the actual observation | assertion failure |
| agent-match | agent | matches the actual observation | pass |
| agent-mismatch | agent | does not match the actual observation | assertion failure |
| workflow-match | workflow | matches the actual observation | pass |
| workflow-mismatch | workflow | does not match the actual observation | assertion failure |

## Scenario Outline: Each behaviour-assertion kind reports a named reason when the observation is unreadable

**Given** a workflow test running in the test world with a step that checks the `<kind>` observable
**When** the observation cannot be read, for example a missing file, issue, step or world state
**Then** the executor reports a named failure reason and not a pass

An empty collection is a readable observation: a count of 0 or an absent check passes, and any other oracle fails as an assertion failure.

| row | kind |
| --- | --- |
| records | records |
| exit | exit |
| repository | repository |
| content | content |
| labels | labels |
| comments | comments |
| agent | agent |
| workflow | workflow |

## Scenario: Fake gh rejects an unsupported option on a supported command

**Given** a workflow test running in the test world with the fake gh on the executable path
**When** the orchestrator invokes a gh subcommand that is on the supported list with an option not listed for that subcommand
**Then** the fake gh exits with a non-zero status and its output names the unsupported option as the reason for the rejection

## Scenario: Supported-commands list is in the same directory as the fake gh

**Given** the fake gh is on the executable path in the test world
**When** its supported-commands list is read
**Then** the list is a file in the same directory as the fake gh, every command and option the fake accepts appears on the list, and no command or option the fake accepts is absent from it

## Scenario: Stub claude creates only the declared result file

**Given** a workflow test running in the test world with the stub claude on the executable path
**When** an agent step executes and the stub claude runs
**Then** the only file the stub claude created is the result.json at the declared path, no other file exists at the end of the run, and the result.json passes the orchestrator's result-schema validation

## Scenario: Drift detected when non-pending scenario has no passing result

**Given** a product test run where a scenario not marked `@pending` has no passing test result recorded
**When** `check_drift.py` is run against those results
**Then** `check_drift.py` exits non-zero and names the drifted scenario in its output

## Scenario: Failing test result for a non-pending scenario is reported as drift

**Given** a product test run where a non-pending scenario has a test result recorded as a failure
**When** `check_drift.py` is run against those results
**Then** `check_drift.py` exits non-zero and names the drifted scenario in its output

## Scenario: Orphan test detected when product test realizes no scenario

**Given** a product test run where at least one test has no corresponding known scenario
**When** `check_drift.py` is run against those results
**Then** `check_drift.py` exits non-zero and names the orphaned test in its output

## Scenario: Unit tests are excluded from drift and orphan checks

**Given** a test run that includes both unit tests and product tests, where a unit test has no scenario mapping
**When** `check_drift.py` is run against those results
**Then** `check_drift.py` does not report the unit test as an orphan and exits zero when no product-test drift exists

## Scenario: No drift when all non-pending scenarios have passing results and all tests map to scenarios

**Given** a product test run where every non-pending scenario has at least one passing result and every product test maps to a known scenario
**When** `check_drift.py` is run against those results
**Then** `check_drift.py` exits zero

## Scenario: CI job fails when check_drift.py exits non-zero

**Given** a CI workflow that includes `check_drift.py` as a required (failing) job
**When** `check_drift.py` exits non-zero
**Then** the CI job reports failure

## Scenario: STD-PROC-032 is removed from the interim ADR exception list

**Given** `adrs/adrs.json` contains an ADR with STD-PROC-032 listed in its authorises_exception_to field
**When** the implementation of this issue is merged to main
**Then** no ADR in `adrs/adrs.json` lists STD-PROC-032 in its authorises_exception_to field

## Scenario: adoption check skips the step in a repository with no test script

**Given** a repository with no `scripts/test.sh`
**When** `not-adopted.sh` runs
**Then** it exits with code 0

## Scenario: adoption check skips the step in a repository with no step catalogue

**Given** a repository with no `docs/features/_steps/` directory
**When** `not-adopted.sh` runs
**Then** it exits with code 0

## Scenario: adoption check signals the step to run in an adopted repository

**Given** a repository with both `scripts/test.sh` and `docs/features/_steps/`
**When** `not-adopted.sh` runs
**Then** it exits with code 1

## Scenario: feature-to-tests publishes the case inventory for valid approved feature files

**Given** an issue whose approved feature files contain valid Gherkin with valid case identities
**When** `feature-to-tests` runs
**Then** the step artefact contains the source file paths, case IDs, and approved revision

## Scenario: feature-to-tests blocks on invalid Gherkin

**Given** an issue whose approved feature files contain invalid Gherkin
**When** `feature-to-tests` runs
**Then** the step outcome is blocked with a named reason

## Scenario: feature-to-tests blocks on a case-identity error

**Given** an issue whose approved feature files contain a duplicate case ID
**When** `feature-to-tests` runs
**Then** the step outcome is blocked with a named reason

## Scenario: feature-to-tests completes with a note when the issue delivers no case

**Given** an issue whose change adds or changes no scenarios
**When** `feature-to-tests` runs
**Then** the step completes with a note and changes nothing

## Scenario: validate-test-design blocks when a delivered case is missing from the feature files

**Given** an issue whose build plan names a case that does not appear in the feature files
**When** `validate-test-design` runs
**Then** the step outcome is blocked with a named reason

## Scenario: validate-test-design blocks when a step resolves to no catalogue entry

**Given** a delivered case contains a step that matches no catalogue entry
**When** `validate-test-design` runs
**Then** the step outcome is blocked with a named reason

## Scenario: validate-test-design blocks when a step matches more than one catalogue entry

**Given** a delivered case contains a step that matches more than one catalogue entry
**When** `validate-test-design` runs
**Then** the step outcome is blocked with a named reason

## Scenario: validate-test-design runs pending cases on the baseline when selected by case ID

**Given** an issue whose delivered cases are tagged `@pending` in the feature files
**When** `validate-test-design` runs the cases by case ID on the baseline
**Then** each case executes despite its `@pending` tag

## Scenario: validate-test-design returns to test-writer on a baseline setup failure

**Given** a baseline run in which one of the delivered cases encounters a setup failure
**When** `validate-test-design` evaluates the baseline results
**Then** the step returns to `test-writer` with the reason

## Scenario: validate-test-design returns to test-writer when a new-behaviour case does not fail with an assertion failure

**Given** a baseline run in which a delivered new-behaviour case does not produce an assertion failure
**When** `validate-test-design` evaluates the baseline results
**Then** the step returns to `test-writer` with the reason

## Scenario: validate-test-design returns to test-writer on an unreadable response, fixture failure, or unavailable environment

**Given** a baseline run in which one of the delivered cases encounters an unreadable response, a fixture failure, or an unavailable environment
**When** `validate-test-design` evaluates the baseline results
**Then** the step returns to `test-writer` with the reason

## Scenario: validate-test-design records observed and expected values for failing assertions

**Given** a baseline run in which a delivered case fails with an assertion failure
**When** `validate-test-design` evaluates the baseline results
**Then** the step records the observed value and the expected value for each failing assertion

## Scenario: validate-test-design removes pending from exactly the delivered cases on success

**Given** all delivered cases have met their baseline expectation, with each new-behaviour case having failed on the baseline with an assertion failure
**When** `validate-test-design` succeeds
**Then** `@pending` is removed from exactly the cases the issue delivered

## Scenario: validate-test-design refuses to commit when its diff touches non-pending lines

**Given** `validate-test-design` has completed baseline validation
**And** its proposed diff to the feature files includes a change to a line other than a `@pending` tag
**When** `validate-test-design` attempts to commit the feature file changes
**Then** it refuses with a named reason and makes no commit

## Scenario: Report tested revision, case ID, runner, outcome, failure reason, case selection, case version, and both revisions

**Given** a PR branch exists with the testing step configured with `test_scope` and `test_level` in `parameters`
**When** the testing step executes
**Then** the result contains the tested revision, the case IDs, the runner, the outcome for each case, and the failure reason for each failing case, and records the case selection, the case or pack version, and the baseline and candidate implementation revisions

## Scenario: Pass configured parameters to scripts/test.sh

**Given** the testing step has `test_scope` "pipeline" and `test_level` "lite" in `parameters`
**When** the testing step executes
**Then** `scripts/test.sh` is invoked with `test_scope` "pipeline" and `test_level` "lite"

## Scenario: Return assertion failures to the coder

**Given** the testing step runs and `scripts/test.sh` reports assertion failures
**When** the testing step evaluates the exit
**Then** the testing step returns a "review" outcome directed to the coder, with the failing case IDs and failure reasons

## Scenario: Block on infrastructure errors

**Given** the testing step runs and `scripts/test.sh` exits due to an infrastructure error
**When** the testing step evaluates the exit
**Then** the testing step returns a "blocked" outcome naming the infrastructure error

## Scenario: Enhancement baseline all fail with assertion failure, candidate passes and regression stays green

**Given** the PR is classified as an enhancement and the testing step runs the new behaviour cases on the baseline
**When** the testing step evaluates the baseline and candidate results
**Then** every new behaviour case fails with an assertion failure on the baseline, every new behaviour case passes on the candidate, and existing regression coverage remains green

## Scenario: Enhancement case that passes on the baseline is sent back to the test-writer

**Given** the PR is classified as an enhancement and a new behaviour case passes on the baseline
**When** the testing step evaluates the baseline results
**Then** the testing step returns a "blocked" outcome whose message starts "test disputed:" and names the test-writer

## Scenario: Bug regression test fails on both baseline runs and passes on the candidate

**Given** the PR is classified as a bug and the testing step runs the revert-the-fix check
**When** the testing step evaluates the baseline and candidate results
**Then** the regression test fails with an assertion failure on both the first and second baseline runs and passes on the candidate

## Scenario: Bug test that does not reproduce on the second baseline run is sent back for review

**Given** the PR is classified as a bug and the regression test fails on the first baseline run but not the second
**When** the testing step evaluates the baseline results
**Then** the testing step returns a "blocked" outcome whose message starts "test disputed:" and names the test-writer

## Scenario: Security functional pack passes on both baseline and candidate

**Given** the PR is classified as a security flaw and the testing step runs the functional pack on both revisions
**When** the testing step evaluates the baseline and candidate results
**Then** the functional pack passes on both the baseline and the candidate

## Scenario: Baseline result records failure type

**Given** the testing step runs baseline cases
**When** a baseline case fails
**Then** the step records the failure type as one of: assertion failure, setup failure, unreadable response, or execution error

## Scenario: Non-assertion baseline failure blocks the step

**Given** the testing step runs baseline cases and a case fails with a failure type other than assertion failure
**When** the testing step evaluates the baseline result
**Then** the step returns a "blocked" outcome naming the failure type

## Scenario: Count scenarios in a native Gherkin fenced block

**Given** a PDD body contains a fenced block with info string "gherkin" holding three scenarios
**When** `calculate_pdd_measurements.py` processes the PDD
**Then** it reports a scenario count of 3

## Scenario: Fall back to the existing format when no fenced gherkin block is present

**Given** a PDD body has no fenced "gherkin" block but has acceptance criteria in the existing Scenario format
**When** `calculate_pdd_measurements.py` processes the PDD
**Then** it reports a scenario count derived from the existing format

## Scenario: Ignore a fenced block with a non-gherkin info string

**Given** a PDD body contains a fenced block with info string "yaml" and a fenced block with info string "gherkin" holding two scenarios
**When** `calculate_pdd_measurements.py` processes the PDD
**Then** it counts only the scenarios from the "gherkin" block and reports a scenario count of 2

## Scenario: A comment inside a gherkin fence does not end the section

**Given** a PDD body contains a fenced "gherkin" block with a `#` comment between the first and second scenario
**When** `calculate_pdd_measurements.py` processes the PDD
**Then** it counts all scenarios in the block including those after the comment

## Scenario: Count Given, When, Then, And, and But steps

**Given** a PDD body contains a fenced "gherkin" block holding one scenario with a Given, a When, a Then, an And, and a But step
**When** `calculate_pdd_measurements.py` processes the PDD
**Then** it reports a step count of 5

## Scenario: pipeline validator passes after testing steps are wired

**Given** `pipeline.json` has been updated to include `test-writer`, `test-reviewer`, and `validate-test-design` in `standard-delivery` with all required schema fields declared
**When** `pipeline/validate.py` is run
**Then** it exits with code 0 and reports no schema violations

## Scenario: test-writer is re-invoked by test-reviewer review loop

**Given** `test-reviewer` is configured in `standard-delivery` with a revision outcome
**When** a `test-reviewer` run concludes with that revision outcome
**Then** the pipeline routes it back to `test-writer` for re-invocation

## Scenario: test-writer is re-invoked by validate-test-design rejection

**Given** `validate-test-design` is configured in `standard-delivery` with a rejection outcome
**When** a `validate-test-design` run concludes with that rejection outcome
**Then** the pipeline routes it back to `test-writer` for re-invocation

## Scenario: no-test-case fast path skips test-reviewer

**Given** an issue carries a classification listed in `test-reviewer`'s `exclude_classifications`
**When** the pipeline processes that issue through `standard-delivery`
**Then** `test-reviewer` is skipped via its `skip_if` condition and the pipeline continues to the next step without a test review gate

## Scenario: hotfix route for test-writer is registered and documented

**Given** the pipeline has been updated with the testing steps
**When** the hotfix command list and `docs/product/orchestrator/PRODUCT.md` are inspected
**Then** `/maos-test-writer-i` is present as a hotfix route step and the PRODUCT.md hotfix section lists it

## Scenario: generated flow chart matches the design diagram after regeneration

**Given** `pipeline.json` has been updated with the new testing steps
**When** the generated documents and diagrams are regenerated
**Then** the generated flow chart matches the reference design diagram in `docs/product/_process/` and the generated-artifact checks pass

## Scenario: ADR no longer waives STD-TEST-017, STD-PROC-035, and STD-TEST-016

**Given** the testing steps have been fully wired into the pipeline
**When** the interim ADR from sub-issue 1 of #885 is inspected
**Then** it no longer lists STD-TEST-017, the remaining STD-PROC-035 clauses, or the remaining STD-TEST-016 clauses in its `authorises_exception_to` field
