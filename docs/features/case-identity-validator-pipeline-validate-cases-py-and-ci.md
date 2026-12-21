# Feature: Case-identity validator (pipeline/validate_cases.py and CI)

## Scenario: Validator rejects a scenario with no @id: tag

**Given** a feature file contains a scenario that has no `@id:` tag
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the missing ID

## Scenario: Validator rejects a scenario with more than one @id: tag

**Given** a feature file contains a scenario that has more than one `@id:` tag
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the duplicate tag

## Scenario: Validator rejects a non-kebab-case scenario ID

**Given** a feature file contains an `@id:` tag whose value contains uppercase letters, underscores, spaces, or consecutive hyphens
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the kebab-case violation

## Scenario: Validator rejects duplicate scenario IDs within a file

**Given** a feature file contains two or more scenarios that share the same `@id:` tag value
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the duplicate ID

## Scenario: Validator rejects a scenario outline whose examples table has no row column

**Given** a feature file contains a scenario outline whose examples table has no column named `row`
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the missing row column

## Scenario: Validator rejects an outline row with an empty row key

**Given** a feature file contains a scenario outline whose examples table has a `row` column but one or more rows have an empty value in that column
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the missing row key

## Scenario: Validator rejects duplicate row keys within a scenario outline

**Given** a feature file contains a scenario outline where two or more examples rows share the same `row` key value
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the duplicate row key

## Scenario: Validator rejects a feature file in a folder with an invalid capability ID

**Given** a feature file is located in a folder whose name is not a valid kebab-case capability ID
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the invalid folder name

## Scenario: Validator rejects a feature file whose file name is not kebab-case

**Given** a feature file whose file name, without the extension, is not a valid kebab-case feature ID
**When** validate_cases.py runs on that file
**Then** the validator exits with a non-zero status and reports the invalid file name

## Scenario: Validator rejects modification of a base-branch scenario ID

**Given** a scenario exists on the base branch with a specific `@id:` tag value
**And** the working branch modifies that scenario's `@id:` tag to a different value
**When** validate_cases.py compares the working branch against the base branch using git
**Then** the validator exits with a non-zero status and reports the changed base-branch ID

## Scenario: Validator permits removal of a base-branch scenario ID listed in retired-ids.yaml

**Given** a scenario ID that exists on the base branch is listed in `docs/features/_retired-ids.yaml`
**And** the working branch removes the scenario carrying that ID
**When** validate_cases.py runs
**Then** the validator exits with a zero status and reports no violation for the removed ID

## Scenario: Validator rejects removal of a base-branch scenario ID not listed in retired-ids.yaml

**Given** a scenario ID exists on the base branch and is not listed in `docs/features/_retired-ids.yaml`
**And** the working branch removes the scenario carrying that ID
**When** validate_cases.py compares the working branch against the base branch using git
**Then** the validator exits with a non-zero status and reports the removed base-branch ID

## Scenario: Validator rejects deletion of a base-branch feature file whose IDs are not retired

**Given** a feature file exists on the base branch and carries scenario IDs that are not listed in `docs/features/_retired-ids.yaml`
**And** the working branch deletes that feature file
**When** validate_cases.py compares the working branch against the base branch using git
**Then** the validator exits with a non-zero status and reports the removed base-branch IDs as a file deletion

## Scenario: Validator rejects reuse of a retired scenario ID

**Given** `docs/features/_retired-ids.yaml` lists a specific scenario ID
**And** a feature file on the working branch contains a scenario tagged with that same ID
**When** validate_cases.py runs
**Then** the validator exits with a non-zero status and reports the retired ID reuse

## Scenario: CI pipeline fails when validate_cases.py reports a violation

**Given** the repository contains a feature file that violates an STD-PROC-034 case-identity rule
**When** the CI pipeline runs the case-identity validation job
**Then** the job exits with a non-zero status and the pipeline is marked as failed

## Scenario: All compliant feature files pass validation with no violations reported

**Given** all feature files in the repository comply with all STD-PROC-034 case-identity rules
**When** validate_cases.py runs on all feature files
**Then** the validator exits with a zero status and reports no violations

## Scenario: Interim ADR does not list STD-PROC-034 in its exceptions

**Given** `adrs/adrs.json` contains the interim testing ADR
**When** its `authorises_exception_to` list is inspected
**Then** it does not include STD-PROC-034 and still includes STD-PROC-035, STD-TEST-016, STD-TEST-017, STD-TEST-018, STD-TEST-019, STD-PROC-008, STD-PROC-032, STD-DOC-004, and STD-TEST-010
