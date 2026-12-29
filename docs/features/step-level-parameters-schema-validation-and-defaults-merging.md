# Feature: Step-level parameters: schema, validation, and defaults merging

## Scenario: Valid step parameters are accepted by the validator
**Given** a pipeline file where a step declares a `parameters` field with keys matching `^[a-z][a-z0-9_]*$` and scalar string values
**When** `pipeline/validate.py` processes the file
**Then** validation reports no errors

## Scenario: Valid defaults parameters are accepted by the validator
**Given** a pipeline file where `defaults` declares a `parameters` field with keys matching `^[a-z][a-z0-9_]*$` and scalar string values
**When** `pipeline/validate.py` processes the file
**Then** validation reports no errors

## Scenario: Nested dict value in parameters is rejected
**Given** a pipeline file where a step's `parameters` field contains a value that is a dict
**When** `pipeline/validate.py` processes the file
**Then** validation reports an error identifying the invalid value

## Scenario: Array value in parameters is rejected
**Given** a pipeline file where a step's `parameters` field contains a value that is an array
**When** `pipeline/validate.py` processes the file
**Then** validation reports an error identifying the invalid value

## Scenario: Key not matching naming pattern is rejected
**Given** a pipeline file where a step's `parameters` field contains a key that does not match `^[a-z][a-z0-9_]*$`
**When** `pipeline/validate.py` processes the file
**Then** validation reports an error identifying the invalid key

## Scenario: Credential-like key is rejected
**Given** a pipeline file where a step's `parameters` field contains a key with a whole-word segment of `token`, `secret`, `password`, or `key`
**When** `pipeline/validate.py` processes the file
**Then** validation reports an error identifying the credential-like key

## Scenario: Step-level parameters override defaults for the same key
**Given** a pipeline file where `defaults.parameters` contains key `env_name` with value `staging` and a step also defines `parameters.env_name` with value `production`
**When** the merged parameters for that step are computed
**Then** `env_name` resolves to `production`

## Scenario: Existing pipeline files without parameters validate without error
**Given** a pipeline file that contains no `parameters` field on any step or in `defaults`
**When** `pipeline/validate.py` processes the file
**Then** validation reports no errors

## Scenario: Real pipeline.json passes validation after key migration
**Given** the repository's `pipeline/pipeline.json`
**When** `pipeline/validate.py` runs
**Then** it reports no errors and every declared parameter key matches `^[a-z][a-z0-9_]*$`

## Scenario: No uppercase parameter keys remain in existing pipeline steps
**Given** the existing steps in `pipeline/pipeline.json` that declare `parameters`
**When** the keys are read
**Then** none is uppercase
