# Feature: Add outcomes field to pipeline json schema and validate py

## Scenario: pipeline schema accepts a step with a valid outcomes list

**Given** a `pipeline/schemas/pipeline.schema.json` schema that defines an `outcomes` field on step definitions with entries containing a `status` or `verdict` field and optional `label_text`, `to`, and `human_action` fields
**When** a pipeline definition containing a step with a conforming outcomes list is validated against the schema
**Then** schema validation passes without errors

## Scenario: validate.py rejects an outcomes entry pointing to a nonexistent step

**Given** a pipeline definition containing a step whose outcomes list includes an entry with a `to` field naming a step absent from the same flow
**When** `pipeline/validate.py` processes the file
**Then** validation exits with a non-zero status and the error message names the bad destination step
