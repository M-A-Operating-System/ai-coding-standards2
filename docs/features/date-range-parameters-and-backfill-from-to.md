# Feature: Date Range Parameters And Backfill From To

## Scenario: backfill without date range leaves existing measurement rows unchanged
**Given** an approved issue has an existing row in the pdd_measurements ledger
**When** the user runs calculate_pdd_measurements.py with --backfill and no --from or --to arguments
**Then** the existing pdd_measurements row for that issue is not modified

## Scenario: backfill without date range writes rows for unmeasured approved issues
**Given** an approved issue has no row in the pdd_measurements ledger
**When** the user runs calculate_pdd_measurements.py with --backfill and no --from or --to arguments
**Then** a new pdd_measurements row is written for that issue

## Scenario: backfill with date range replaces existing rows for in-range issues
**Given** an approved issue whose PDD artefact comment was created within the specified date range
**And** that issue already has a row in the pdd_measurements ledger
**When** the user runs calculate_pdd_measurements.py with --backfill --from <start> --to <end>
**Then** the existing pdd_measurements row for that issue is replaced with a recomputed row

## Scenario: backfill with date range writes new rows for unmeasured in-range issues
**Given** an approved issue whose PDD artefact comment was created within the specified date range
**And** that issue has no row in the pdd_measurements ledger
**When** the user runs calculate_pdd_measurements.py with --backfill --from <start> --to <end>
**Then** a new pdd_measurements row is written for that issue

## Scenario: backfill with date range leaves out-of-range rows unchanged
**Given** an approved issue whose PDD artefact comment was created outside the specified date range
**And** that issue has an existing row in the pdd_measurements ledger
**When** the user runs calculate_pdd_measurements.py with --backfill --from <start> --to <end>
**Then** the pdd_measurements row for that issue is byte-identical to its pre-run state

## Scenario: malformed in-range issue is logged and skipped without aborting the run
**Given** the date range includes both a valid approved issue and an issue with malformed data
**When** the user runs calculate_pdd_measurements.py with --backfill --from <start> --to <end>
**Then** an error message for the malformed issue is written to stderr
**And** processing completes for the remaining valid issues in the range

## Scenario: inverted date range exits non-zero without touching the ledger
**Given** the pdd_measurements ledger file is accessible
**When** the user runs calculate_pdd_measurements.py with --from set to a date after --to
**Then** the script exits with a non-zero status code without reading or writing the ledger

## Scenario: future date exits non-zero without touching the ledger
**Given** the pdd_measurements ledger file is accessible
**When** the user runs calculate_pdd_measurements.py with a --from or --to date that is in the future
**Then** the script exits with a non-zero status code without reading or writing the ledger

## Scenario: unparseable date exits non-zero without touching the ledger
**Given** the pdd_measurements ledger file is accessible
**When** the user runs calculate_pdd_measurements.py with a --from or --to value that is not a valid YYYY-MM-DD date
**Then** the script exits with a non-zero status code without reading or writing the ledger
