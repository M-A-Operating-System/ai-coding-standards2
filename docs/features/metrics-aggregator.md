# Feature: Metrics Aggregator

## Scenario: Multiple missing weekly buckets are appended oldest first with correct timestamps
**Given** a `records.jsonl` containing records with 3 consecutive missing weekly buckets
**When** `metrics_aggregator.py --period week` is invoked without additional flags
**Then** 3 aggregate row sets are appended in oldest-to-newest order, each with the correct `timestamp_start` and `timestamp_end` for its respective week

## Scenario: Walk halts at the first already-aggregated weekly bucket
**Given** a `records.jsonl` where 2 consecutive weekly buckets are missing and the next older bucket is already aggregated
**When** `metrics_aggregator.py --period week` is invoked
**Then** exactly 2 aggregate row sets are appended and the already-aggregated bucket is not duplicated

## Scenario: Empty records weekly walk terminates within the bounded constant
**Given** `records.jsonl` is empty
**When** `metrics_aggregator.py --period week` is invoked
**Then** the aggregator appends at most 52 aggregate row sets and exits successfully

## Scenario: Empty records daily walk terminates within the bounded constant
**Given** `records.jsonl` is empty
**When** `metrics_aggregator.py --period day` is invoked
**Then** the aggregator appends at most 366 aggregate row sets and exits successfully

## Scenario: Single missing weekly bucket produces one row set
**Given** a `records.jsonl` with exactly one missing weekly bucket
**When** `metrics_aggregator.py --period week` is invoked
**Then** exactly one aggregate row set is appended

## Scenario: --now override controls the walk start point
**Given** a `records.jsonl` with missing weekly buckets and a known most-recent complete bucket before 2024-01-14
**When** `metrics_aggregator.py --period week --now 2024-01-14` is invoked
**Then** the backward walk starts from the most recent complete weekly bucket before 2024-01-14

## Scenario: Weekly aggregator commits one bucket per catch-up period
**Given** records.jsonl is missing two or more consecutive weekly bucket periods
**When** aggregate-metrics.sh is invoked once with default arguments
**Then** a separate git commit is created for each missing weekly bucket, in chronological order

## Scenario: Daily aggregator commits one bucket per catch-up period
**Given** records.jsonl is missing two or more consecutive daily bucket periods
**When** aggregate-metrics-daily.sh is invoked once with default arguments
**Then** a separate git commit is created for each missing daily bucket, in chronological order

## Scenario: Crash recovery leaves committed buckets intact on re-run
**Given** aggregate-metrics.sh has committed the first of two missing weekly buckets and then exited non-zero
**When** aggregate-metrics.sh is re-invoked with default arguments
**Then** only the second missing weekly bucket is appended and committed, and the first bucket's commit remains unchanged

## Scenario: Exactly one AI_AGILE_STATUS line emitted per run
**Given** three missing weekly bucket periods exist in records.jsonl
**When** aggregate-metrics.sh is invoked with default arguments
**Then** exactly one AI_AGILE_STATUS line is printed to standard output for that invocation

## Scenario: Oct 5-Nov 1 gap backfilled by one ordinary invocation
**Given** ai-agile/metrics:records.jsonl contains no entries between Oct 5 2026 and Nov 1 2026
**When** each aggregation script is invoked once with its default arguments
**Then** four weekly aggregate rows and the corresponding daily rows for that period are present in records.jsonl, each bucket in its own git commit

## Scenario: Single-bucket case produces exactly one commit
**Given** exactly one new weekly bucket period is due and no prior buckets are missing
**When** aggregate-metrics.sh is invoked with default arguments
**Then** exactly one git commit is created

## Scenario: Agent with value_add NEVER is excluded from value_add_cost
**Given** a pipeline.json where `01_product_docs/issue-classifier` has `value_add` = `NEVER`
**And** an issue with a ledger record for `01_product_docs/issue-classifier` with nonzero `total_cost_usd`
**When** compute_value_add_ratio() calculates value_add_cost for that issue
**Then** `01_product_docs/issue-classifier` contributes 0 to value_add_cost

## Scenario: Agent with value_add FIRST is counted once across multiple runs
**Given** a pipeline.json where `03_execute/coder` has `value_add` = `FIRST`
**And** an issue with two ledger records for `03_execute/coder` with distinct `timestamp_start` values
**When** compute_value_add_ratio() calculates value_add_cost for that issue
**Then** value_add_cost includes the `total_cost_usd` of the earlier-timestamped record only

## Scenario: Agent with value_add ALL is counted on every run
**Given** a pipeline.json where `01_product_docs/prd-writer` has `value_add` = `ALL`
**And** an issue with two ledger records for `01_product_docs/prd-writer`
**When** compute_value_add_ratio() calculates value_add_cost for that issue
**Then** value_add_cost includes the `total_cost_usd` from both records

## Scenario: Agent ID absent from pipeline.json contributes 0 to value_add_cost
**Given** a ledger record whose `agent_id` is not present in pipeline.json
**When** compute_value_add_ratio() calculates value_add_cost for the issue containing that record
**Then** that record contributes 0 to value_add_cost

## Scenario: Spike and non-spike issues with identical records produce identical value_add_cost
**Given** a spike-classified issue and a non-spike-classified issue each with identical agent records and the same pipeline.json
**When** compute_value_add_ratio() calculates value_add_cost for each
**Then** both issues produce the same value_add_cost

## Scenario: Pipeline JSON agent step without value_add field fails validation
**Given** a pipeline.json where one agent step has no `value_add` field
**When** pipeline/validate.py runs against that pipeline.json
**Then** validate.py exits with a non-zero status code

## Scenario: Pipeline JSON agent step with invalid value_add value fails validation
**Given** a pipeline.json where one agent step has `value_add` set to an integer (e.g. 1) or a lowercase string (e.g. `first`)
**When** pipeline/validate.py runs against that pipeline.json
**Then** validate.py exits with a non-zero status code

## Scenario: pr-reviewer with three runs counts only the earliest
**Given** a pipeline.json where `03_execute/pr-reviewer` has `value_add` = `FIRST`
**And** an issue with three ledger records for `03_execute/pr-reviewer` with distinct `timestamp_start` values
**When** compute_value_add_ratio() calculates value_add_cost for that issue
**Then** value_add_cost includes the `total_cost_usd` of the earliest-timestamped record only
