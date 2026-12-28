# Feature: Path Rules Schema And Validation

## Scenario: Valid path_rules declaration is accepted
**Given** a pipeline.json step configuration with path_rules entries declaring "write", "read", and "none" access levels for distinct glob patterns
**When** pipeline/validate.py processes the configuration
**Then** validation passes without error

## Scenario: Unknown access level is rejected
**Given** a pipeline.json step with a path_rules entry declaring an access level not in the set "write", "read", "none"
**When** pipeline/validate.py processes the configuration
**Then** validation fails with an error naming the unrecognised access level

## Scenario: Invalid glob pattern is rejected
**Given** a pipeline.json step with a path_rules entry containing a syntactically invalid glob pattern
**When** pipeline/validate.py processes the configuration
**Then** validation fails with an error identifying the invalid glob

## Scenario: Step without path_rules is unrestricted
**Given** a pipeline.json step with no path_rules field
**When** pipeline/validate.py processes the configuration
**Then** validation passes and no path restriction is applied to the step

## Scenario: Defaults path_rules apply to a step with no step-level rules
**Given** a pipeline.json defaults block with a path_rules entry and a step that declares no path_rules of its own
**When** pipeline/validate.py processes the configuration
**Then** validation passes without error

## Scenario: Step-level write rule overrides defaults read rule for the same glob
**Given** a pipeline.json defaults block containing a "read" rule for a glob and a step containing a "write" rule for the same glob
**When** pipeline/validate.py processes the configuration
**Then** validation passes and the step's effective access for that glob is "write"

## Scenario: Most specific glob wins within one rule level
**Given** a pipeline.json step with path_rules containing a broad glob with "read" access and a narrower glob with "write" access covering the same path
**When** pipeline/validate.py processes the configuration
**Then** validation passes and the path matched by the narrower glob is governed by the "write" rule

## Scenario: Tie between equally specific globs resolves to more restrictive access
**Given** a pipeline.json step with path_rules containing two equally specific globs covering the same path, one with "write" access and one with "read" access
**When** pipeline/validate.py processes the configuration
**Then** validation passes and the effective access for the disputed path is "read"
