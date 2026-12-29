# Feature: Catalogue Entries for Product-Verification Feature Files

## Scenario: Step catalogue resolves every phrase in product-verification feature files
**Given** the step catalogue is loaded
**When** each step phrase from `test-design-before-build.feature`, `case-identity.feature`, and `step-catalogue.feature` is matched against the catalogue
**Then** every phrase resolves to a catalogue entry and no unmatched step error is raised

## Scenario: Product-verification feature files validate against the catalogue and stay pending
**Given** the three product-verification feature files and their new catalogue entries
**When** the catalogue validator runs on the three files
**Then** it exits 0 and every scenario that cannot yet run keeps its `@pending` tag

## Scenario: Pipeline validation and full test suite pass with new catalogue entries
**Given** the new step catalogue entries are present in the codebase
**When** `pipeline/validate.py`, the catalogue validator, and ruff are executed
**Then** all three checks report no errors and the full test suite passes

## Scenario: Catalogue entries are verified only through the design's own mechanisms
**Given** the new catalogue entries for the three product-verification feature files are in place
**When** the verification approach is inspected
**Then** the entries are exercised only by running those feature files through the step catalogue and the world support, and the change adds no hand-written mocked tests or separate workflow to prove them
