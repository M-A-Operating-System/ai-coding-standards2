# Feature: Skip If Schema And Validation

## Scenario: Schema accepts a valid skip_if script declaration on a step

**Given** a `pipeline.json` file contains a step with `skip_if: {"script": "scripts/check.sh"}` where `scripts/check.sh` exists and is a script file
**When** `pipeline/validate.py` is run against the pipeline
**Then** validation passes with no errors

## Scenario: Validation rejects a skip_if script path that does not exist

**Given** a `pipeline.json` file contains a step with `skip_if: {"script": "missing.sh"}` where `missing.sh` does not exist
**When** `pipeline/validate.py` is run against the pipeline
**Then** validation fails with a named error identifying the missing script path

## Scenario: Validation rejects a skip_if script that is not a valid script file

**Given** a `pipeline.json` file contains a step with `skip_if: {"script": "README.md"}` where `README.md` exists but is not a script file
**When** `pipeline/validate.py` is run against the pipeline
**Then** validation fails with a named error identifying the invalid script file type

## Scenario: Validation rejects a skip_if value that is a bare string

**Given** a `pipeline.json` file contains a step with `skip_if` set to the string `"check.sh"` rather than an object
**When** `pipeline/validate.py` is run against the pipeline
**Then** validation fails with a named error identifying the malformed skip_if declaration
