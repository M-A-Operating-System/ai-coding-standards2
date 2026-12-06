# Feature: Lifecycle Count Metrics Backfill Validation and Reconciliation Test

## Scenario: Range backfill covers all buckets with count fields
**Given** aggregate-metrics.sh is available with the backfill implementation
**When** aggregate-metrics.sh is run with `--from 2026-05-05` for both week and day periods
**Then** every blended row in the output covers a bucket back to the earliest issue, and each row contains count fields

## Scenario: Open-bucket-end identity holds across consecutive backfilled buckets
**Given** a fixture with mocked GitHub responses for consecutive time buckets with no reopened issues
**When** the backfill logic processes those consecutive time buckets
**Then** for each consecutive bucket pair (t-1, t), open_end(t) equals open_end(t-1) plus created(t) minus complete(t) minus cancelled(t)

## Scenario: Live count_issues_open matches direct GitHub API query
**Given** aggregate-metrics.sh has been run against the live repository
**When** count_issues_open from the run is compared to a direct GitHub API query of open issues excluding pull requests
**Then** the two counts are equal

## Scenario: Report output gains only count sections after backfill
**Given** a baseline report generated before any backfilled count rows are present
**When** the same report is regenerated after the first backfilled rows land
**Then** the report content is identical to the baseline except for the addition of count sections with generic descriptions

## Scenario: Live check is skipped not failed when opt-in flag is absent
**Given** `AI_AGILE_LIVE_CHECK` is not set in the environment
**When** the test suite runs the live-check test
**Then** the test reports a skip result, not a failure

## Scenario: Dry-run output names rows that would be written
**Given** aggregate-metrics.sh is available with the backfill implementation
**When** aggregate-metrics.sh is run with `--period week --from 2026-05-05 --dry-run`
**Then** the output lists every row that would be written, identifying each bucket by its period and date range
