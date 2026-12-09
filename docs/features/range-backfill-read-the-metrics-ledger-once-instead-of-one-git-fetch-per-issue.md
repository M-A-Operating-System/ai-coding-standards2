# Feature: Range Backfill Read The Metrics Ledger Once Instead Of One Git Fetch Per Issue

## Scenario: Range backfill fetches the ledger exactly once
**Given** the metrics branch contains pdd_measurements records for multiple issues in a date range
**When** a range backfill runs covering N of those issues
**Then** the git fetch of `origin ai-agile/metrics` is performed exactly once, not N times

## Scenario: Range backfill preserves per-issue replace/skip/write decisions
**Given** the metrics branch contains existing pdd_measurements records for some issues in a date range and no records for others
**When** a range backfill runs covering both issue types
**Then** each issue's replace, skip, or write decision matches the decision the original code would have made, and every ledger row written is identical to what the original code would have produced
