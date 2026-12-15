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
