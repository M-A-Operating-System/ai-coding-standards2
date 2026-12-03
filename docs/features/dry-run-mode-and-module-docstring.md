# Feature: Dry Run Mode And Module Docstring

## Scenario: dry-run on issue-overwrite mode reports replacements without committing
**Given** the ledger contains pdd_measurements rows for issue N
**When** `calculate_pdd_measurements.py` is called with `--issue N --overwrite --dry-run`
**Then** stdout lists which rows would be replaced and the ledger remains unchanged

## Scenario: dry-run on backfill mode reports writes without committing
**Given** the ledger contains pdd_measurements rows for a date range
**When** `calculate_pdd_measurements.py` is called with `--backfill --from <start> --to <end> --dry-run`
**Then** stdout lists which rows would be written and the ledger remains unchanged

## Scenario: module docstring describes idempotency semantics for both record types
**Given** `pipeline/calculate_pdd_measurements.py` exists
**When** the module docstring is read
**Then** the docstring states that pdd_measurements records are replaceable derived data and step records are append-only observed events
