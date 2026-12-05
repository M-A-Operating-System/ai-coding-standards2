# Feature: Lifecycle Count Metrics Replace Path With Date Range Parameters

## Scenario: range run replaces overlapping bucket rows with a single blended row per bucket-start
**Given** the ledger contains multiple aggregate rows for a period+bucket-start that falls within the requested date range
**When** the operator runs `aggregate-metrics.sh --from <start-date> --to <end-date>` covering that bucket
**Then** exactly one blended aggregate row exists per period+bucket-start for every bucket that overlaps the range

## Scenario: range run removes rows for a bucket that now yields no source data
**Given** the ledger contains aggregate rows for a bucket that falls within the requested date range but that bucket now yields no source records
**When** the operator runs `aggregate-metrics.sh --from <start-date> --to <end-date>` covering that bucket
**Then** all old aggregate rows for that bucket are removed and no new rows are written for it

## Scenario: range run leaves records outside the requested date range unchanged
**Given** the ledger contains step records and aggregate rows both inside and outside the requested date range
**When** the operator runs `aggregate-metrics.sh --from <start-date> --to <end-date>`
**Then** every step record and every aggregate row outside the range's buckets is identical to its state before the run

## Scenario: range run produces a single commit covering all replaced buckets
**Given** the aggregate-metrics.sh script is invoked with --from and --to spanning multiple buckets that need replacement
**When** the run completes successfully
**Then** exactly one new commit is written to the ledger covering all replaced buckets, not one commit per bucket

## Scenario: step record appended mid-run by a concurrent writer is preserved after push rejection
**Given** a range run is in progress and another writer appends a step record to the ledger
**When** the range run encounters a push rejection due to that concurrent write
**Then** the step record appended by the concurrent writer is present in the ledger after the range run completes

## Scenario: rerunning with unchanged source data produces no new commit
**Given** a range run has already completed for a date range whose source data has not changed since
**When** the operator reruns `aggregate-metrics.sh --from <start-date> --to <end-date>` with the same range
**Then** no new commit is written to the ledger

## Scenario: dry run reports planned per-bucket changes without writing to the ledger
**Given** the ledger contains aggregate rows for buckets overlapping the requested date range
**When** the operator runs `aggregate-metrics.sh --from <start-date> --to <end-date> --dry-run`
**Then** the script reports per-bucket which rows would be replaced and added, and no writes are made to the ledger

## Scenario: invalid date range argument causes non-zero exit before the ledger is touched
**Given** the operator provides an invalid date range (--from after --to, a future date, or an unparseable date value)
**When** the operator runs `aggregate-metrics.sh` with that invalid date range
**Then** the script exits non-zero and neither reads nor writes the ledger

## Scenario: existing PDD measurement replacement behaviour is unchanged after generalisation
**Given** the replace-metrics-record.sh script has been generalised to serve both PDD measurement rows and aggregate rows
**When** an operator replaces a PDD measurement row in the ledger using the same interface defined in #785
**Then** the replacement succeeds and the ledger row is updated identically to the pre-generalisation behaviour

## Scenario: scheduled run replaces aggregate rows for the latest complete bucket
**Given** the latest complete bucket for the run's period has aggregate rows in the ledger
**When** aggregate-metrics.sh is run with no parameters
**Then** the aggregate rows for that latest complete bucket are replaced with freshly recomputed rows

## Scenario: scheduled run commits nothing when recomputed rows are identical to stored rows
**Given** aggregate-metrics.sh is run with no parameters and the recomputed rows for the latest complete bucket are identical to the stored rows, ignoring each row's generated id and write time
**When** the run completes
**Then** no new commit is written to the ledger
