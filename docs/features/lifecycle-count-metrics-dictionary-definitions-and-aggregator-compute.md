# Feature: Lifecycle Count Metrics Dictionary Definitions And Aggregator Compute

## Scenario: Epic-labelled issue counted without type filter
**Given** the aggregator processes a week bucket containing issue #100 (labelled `epic`) and issue #101 (labelled `enhancement`), both created within that bucket
**When** the aggregator computes `count_issues_created` for that bucket
**Then** the count is 2

## Scenario: Pull requests excluded from all lifecycle counts
**Given** the GitHub API response for a week bucket contains two issues and one item with a `pull_request` key created within that bucket
**When** the aggregator computes `count_issues_created` for that bucket
**Then** the count is 2 and the item with the `pull_request` key is excluded from all lifecycle metric counts

## Scenario: GitHub queried exactly once per aggregation run
**Given** the aggregator is configured to process three week buckets in a single run
**When** the run completes
**Then** exactly one HTTP request was made to the GitHub issues API endpoint

## Scenario: count_issues_worked deduplicates repeated issue numbers in a bucket
**Given** a week bucket contains three step records with `github_issue_number` values 100, 100, and 200
**When** the aggregator computes `count_issues_worked` for that bucket
**Then** `count_issues_worked` is 2

## Scenario: Issue with records in two buckets contributes to each bucket separately
**Given** issue #100 has step records in both a June week bucket and a July week bucket
**When** the aggregator computes `count_issues_worked` for each bucket
**Then** June's `count_issues_worked` includes issue #100 and July's `count_issues_worked` includes issue #100

## Scenario: Aggregator rows and pdd_measurements excluded from count_issues_worked
**Given** a week bucket contains one step record with `agent_id` equal to `metrics-aggregator` and `github_issue_number` 50, and one record with `record_type` equal to `pdd_measurements` and `github_issue_number` 51
**When** the aggregator computes `count_issues_worked` for that bucket
**Then** `count_issues_worked` is 0, as neither the aggregator row nor the `pdd_measurements` record is counted

## Scenario: Step records without a github_issue_number are excluded from count_issues_worked
**Given** a week bucket contains two step records: one with `github_issue_number` 100 and one with no `github_issue_number` field
**When** the aggregator computes `count_issues_worked` for that bucket
**Then** `count_issues_worked` is 1

## Scenario: Epic parent and two sub-issues each count as one worked issue
**Given** a week bucket contains step records for issue #200 (epic parent), issue #201 (sub-issue), and issue #202 (sub-issue)
**When** the aggregator computes `count_issues_worked` for that bucket
**Then** `count_issues_worked` is 3

## Scenario: Bucket with GitHub activity but no step records gets a counts-only blended row
**Given** a week bucket has two GitHub issues created within it and no step records in the metrics log
**When** the aggregator writes blended rows for that bucket
**Then** a blended aggregate row exists for that bucket with `count_issues_created` equal to 2

## Scenario: GitHub failure leaves count_issues_worked unaffected and existing rows unchanged
**Given** the GitHub API is unavailable when the aggregator starts a run
**When** the aggregator processes new buckets
**Then** no GitHub-sourced count fields (`count_issues_created`, `count_issues_complete`, `count_issues_cancelled`, `count_issues_open`) are written to any new row, existing blended rows are unchanged, `count_issues_worked` is computed and written from the metrics log, and the aggregation step reports blocked

## Scenario: pdd_measurements records excluded from invocation count buckets
**Given** a week bucket contains two regular step records and one record with `record_type` equal to `pdd_measurements`, each with distinct `github_issue_number` values
**When** the aggregator computes invocation-based metrics for that bucket
**Then** the `pdd_measurements` record is not counted in `count_issues_worked` and the invocation count reflects only the two regular step records
