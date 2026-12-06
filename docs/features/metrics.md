# Feature: Metrics

## Scenario: Agent-type record carries the work item classification label
**Given** a work item labelled `classification: enhancement`
**When** the orchestrator records metrics for a completed agent step on that work item
**Then** the resulting `records.jsonl` entry has `classification` equal to `"enhancement"`

## Scenario: Scripted-type record carries the classification field for parity
**Given** a work item labelled `classification: bug`
**When** the orchestrator records metrics for a completed scripted step on that work item
**Then** the resulting `records.jsonl` entry has `classification` equal to `"bug"`

## Scenario: Classification field is null for an unclassified work item
**Given** a work item with no `classification:` label
**When** the orchestrator records metrics for any step on that work item
**Then** the resulting `records.jsonl` entry has `classification` equal to `null`

## Scenario: issue-classifier's own record reflects the classification it applied in the same step
**Given** a work item with no classification label
**When** issue-classifier runs and applies a `classification: enhancement` label, and metrics are recorded for that step
**Then** issue-classifier's own `records.jsonl` entry has `classification` equal to `"enhancement"`, not `null`

## Scenario: script does not set an Authorization Basic header when url.insteadOf is used
**Given** `GITHUB_TOKEN` is set to a non-empty token value
**When** `append-metrics-record.sh` is executed with the actual bash interpreter
**Then** none of the exported `GIT_CONFIG_VALUE_*` variables contains an `Authorization: Basic` value

## Scenario: script exports url.insteadOf git config from a real non-mocked invocation
**Given** `GITHUB_TOKEN` is set to a non-empty token value
**When** `append-metrics-record.sh` is executed with the actual bash interpreter (not a mocked subprocess call)
**Then** `GIT_CONFIG_KEY_0` is `url.https://x-access-token:<GITHUB_TOKEN>@github.com/.insteadOf` and `GIT_CONFIG_VALUE_0` is `https://github.com/`

## Scenario: scheduled flow records a claim on ai-agile/metrics after the fix is deployed
**Given** the url.insteadOf authentication fix is merged to the main branch
**When** a scheduled flow (such as weekly-release) runs in GitHub Actions
**Then** a schedule.claim record is written to the ai-agile/metrics branch

## Scenario: weekly-release publishes a GitHub Release after the fix merges
**Given** the url.insteadOf authentication fix is merged to the main branch
**When** the next weekly-release scheduled run executes
**Then** a GitHub Release is published, closing the gap that has existed since 2026-10-23

## Scenario: metrics-aggregation flow completes after a step record is appended in a private repository
**Given** a private repository with the orchestrator installed, `actions/checkout` has persisted a credential in `.git/config`, and the `ai-agile/metrics` branch exists
**When** a scheduled orchestrator run appends a step record via `append-metrics-record.sh` and then executes the `metrics-aggregation` flow
**Then** `metrics_aggregator.py` successfully fetches `ai-agile/metrics`, appends a `period=week` aggregate row, and the flow exits with `AI_AGILE_STATUS: complete`

## Scenario: append-metrics-record.sh preserves the git checkout credential when GITHUB_TOKEN is set
**Given** a repository where `actions/checkout` has written `http.https://github.com/.extraHeader` into `.git/config` and `GITHUB_TOKEN` is set in the environment
**When** `scripts/append-metrics-record.sh` runs
**Then** `http.https://github.com/.extraHeader` remains present in `.git/config`

## Scenario: Restatement runs steps in the specified order
**Given** a metrics ledger with step records and stale derived rows for a date range
**When** restate-metrics.sh is run with --from 2026-01-01 --to 2026-01-31
**Then** PDD measurements are restated first, then weekly aggregates, then daily aggregates for that date range

## Scenario: No arguments restates from the earliest step record to yesterday for all periods
**Given** a metrics ledger with step records from 2025-06-01 and stale derived rows
**When** restate-metrics.sh is run with no arguments
**Then** derived rows are restated from 2025-06-01 to yesterday (UTC) for both week and day periods, and PDD measurements are included

## Scenario: --skip-pdd omits the PDD measurement step
**Given** a metrics ledger with PDD data
**When** restate-metrics.sh is run with --skip-pdd
**Then** PDD measurements are not updated, and weekly and daily aggregates are restated

## Scenario: --dry-run writes nothing and reports which rows would change
**Given** a metrics ledger with stale derived rows
**When** restate-metrics.sh is run with --dry-run
**Then** no rows are written or committed, and the output names the rows that would change per step and bucket

## Scenario: --periods limits restatement to the specified subset
**Given** a metrics ledger with stale derived rows for both week and day periods
**When** restate-metrics.sh is run with --periods week
**Then** only weekly aggregate rows are restated; daily aggregate rows are unchanged

## Scenario: --from set after --to exits non-zero before touching the ledger or GitHub
**Given** a metrics ledger
**When** restate-metrics.sh is run with --from 2026-02-01 --to 2026-01-01
**Then** the script exits non-zero before the ledger or GitHub is touched

## Scenario: A range wider than one walk-limit window is split into consecutive windows
**Given** a metrics ledger with step records spanning more than 52 weeks
**When** restate-metrics.sh is run with --periods week over a range exceeding 52 weeks
**Then** the range is split into consecutive windows of at most 52 weeks each, run oldest first, each producing a commit

## Scenario: A window failure stops the run, names the window, and earlier commits persist
**Given** a metrics ledger where the second window's aggregate script will fail
**When** restate-metrics.sh is run covering multiple windows
**Then** the run stops at the failing window, names which window failed, exits non-zero, and the first window's commits remain intact

## Scenario: Step records and rows outside the date range are unchanged after a run
**Given** a fixture metrics ledger with step records and derived rows both inside and outside a target date range
**When** restate-metrics.sh is run for that date range
**Then** step records are identical to before the run, and derived rows outside the date range are identical to before the run

## Scenario: Sibling scripts are resolved relative to the script location in a client repo
**Given** a client repo where the framework is installed as a submodule and AI_AGILE_ROOT points to the client repo root
**When** restate-metrics.sh is run from the client repo
**Then** all sibling scripts and Python files are found and executed successfully

## Scenario: Missing REPO exits non-zero with a message naming the missing item
**Given** an environment where REPO is not set
**When** restate-metrics.sh is run
**Then** the script exits non-zero with a message identifying REPO as missing, before touching the ledger or GitHub

## Scenario: Missing metrics branch exits non-zero with a descriptive message
**Given** an environment where the metrics branch does not exist in the repository
**When** restate-metrics.sh is run
**Then** the script exits non-zero with a message stating the metrics branch does not exist, before touching anything

## Scenario: A fully successful run emits exactly one AI_AGILE_STATUS: complete line
**Given** a metrics ledger where all underlying steps succeed
**When** restate-metrics.sh completes a run for a valid date range
**Then** the output contains exactly one "AI_AGILE_STATUS: complete" line and the exit code is 0

## Scenario: A run with a failed step emits exactly one AI_AGILE_STATUS: blocked line
**Given** a metrics ledger where one of the underlying steps fails during the run
**When** restate-metrics.sh encounters the failure
**Then** the output contains exactly one "AI_AGILE_STATUS: blocked" line and the exit code is non-zero
