# Feature: Replace Mechanism And Issue N Overwrite

## Scenario: Overwrite on unmeasured issue writes one row
**Given** the ledger contains no pdd_measurements row for issue N
**When** the script is run with --issue N --overwrite
**Then** exactly one pdd_measurements row for issue N exists in the ledger with the computed values

## Scenario: Overwrite on measured issue produces one row with recomputed values
**Given** the ledger contains one pdd_measurements row for issue N with a known cycle_id and timestamps
**When** the script is run with --issue N --overwrite
**Then** the ledger contains exactly one pdd_measurements row for issue N with the recomputed values and the original cycle_id and timestamps

## Scenario: Overwrite leaves all other ledger rows unchanged
**Given** the ledger contains a pdd_measurements row for issue N and rows for other issues
**When** the script is run with --issue N --overwrite
**Then** every row in the ledger for issues other than N is byte-identical to its pre-run state

## Scenario: Concurrent write during replace is preserved
**Given** the ledger contains a pdd_measurements row for issue N
**When** the script is run with --issue N --overwrite and a concurrent writer appends a new row during the replace
**Then** the concurrent row is present in the ledger alongside the replaced row for issue N

## Scenario: Run without overwrite skips already-measured issue
**Given** the ledger contains a pdd_measurements row for issue N
**When** the script is run with --issue N (without --overwrite)
**Then** no changes are made to the ledger for issue N

## Scenario: Backfill mode without date range is unaffected by this change
**Given** the ledger is in a known state and the script is at the new version
**When** the script is run with --backfill (without a date range or --overwrite)
**Then** the ledger output is byte-for-byte identical to what the pre-change script would have produced for the same input
