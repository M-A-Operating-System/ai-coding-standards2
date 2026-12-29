# Feature: Orchestrator Schema And Validation For Outcome Routing

## Scenario: pipeline schema accepts key, route, and route_budget fields

**Given** a pipeline.json with an outcomes entry containing key and route fields, and a flow declaration with route_budget set to a value between 1 and 30
**When** validate.py is run against the configuration
**Then** validation passes with no errors

## Scenario: validate.py rejects a route with an invalid re_invoke target

**Given** a pipeline.json route whose re_invoke names a step that is not an earlier step in the same flow
**When** validate.py is run against the configuration
**Then** validation fails with an error identifying the invalid re_invoke target

## Scenario: validate.py rejects also_clear naming a step not in the flow

**Given** a pipeline.json route whose also_clear entry names a step not present in the flow
**When** validate.py is run against the configuration
**Then** validation fails with an error identifying the unknown also_clear step

## Scenario: validate.py rejects duplicate outcome keys within a step

**Given** a pipeline.json step outcomes block containing two entries with the same key value
**When** validate.py is run against the configuration
**Then** validation fails with an error identifying the duplicate key

## Scenario: validate.py rejects max_cycles outside the allowed range

**Given** a pipeline.json with a max_cycles value outside the range 1 to 10
**When** validate.py is run against the configuration
**Then** validation fails with an error identifying the out-of-range max_cycles

## Scenario: existing pipelines without routing configuration pass validation unchanged

**Given** a pipeline.json without any key, route, or route_budget fields
**When** validate.py is run against the configuration
**Then** validation passes with no errors

## Scenario: validate.py rejects route_budget outside the allowed range

**Given** a pipeline.json flow declaration with a route_budget value of 0 or 31
**When** validate.py is run against the configuration
**Then** validation fails with an error naming the flow and the out-of-range route_budget value

## Scenario: validate.py rejects a route declared without a key

**Given** a pipeline.json outcomes entry that declares a route field but no key field
**When** validate.py is run against the configuration
**Then** validation fails with an error naming the step and stating that route requires a key
