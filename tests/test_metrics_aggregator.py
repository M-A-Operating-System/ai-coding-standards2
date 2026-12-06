"""Tests for the weekly metrics aggregator (issue #533; value_add field issue #762).

Covers the acceptance criteria from the issue:
- Weekly aggregate records appended with correct agent_id, period, and
  timestamp_start/timestamp_end bucket boundaries.
- Value-add ratio computed from per-agent value_add declared in pipeline.json
  (issue #762): NEVER contributes 0, FIRST counts only the earliest run per
  agent per issue, ALL counts every run.  Full phase-prefixed agent_id strings
  are used throughout; spike and non-spike issues use the same computation.
- Classification-mix ratio computed across issue classifications.
- Per-agent breakdown rows present alongside blended weekly total.
- Cost and token fields use unambiguous field names.
- Missing or null field values do not abort aggregation.
- Idempotency: second run returns [] when bucket already aggregated.
- pipeline/validate.py rejects a step with absent or invalid value_add.

Traceability to feature scenarios (docs/features/weekly-aggregation-...md):
  Scenario 1 (weekly aggregate appended)   -> TestWeeklyAggregation
  Scenario 2 (value-add ratio, regular)    -> TestValueAddRatio.test_regular_issue
  Scenario 3 (spike identical to regular)  -> TestValueAddRatio.test_spike_same_as_regular
  Scenario 4 (classification mix)          -> TestClassificationMix
  Scenario 5 (per-agent breakdown)         -> TestPerAgentBreakdown
  Scenario 6 (unambiguous field names)     -> TestFieldNames
  Scenario 7 (missing/null fields)         -> TestMissingNullFields
"""

import json
import subprocess
import sys
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

from metrics_aggregator import (
    METRICS_AGGREGATOR_ID,
    _BUCKET_FUNCS,
    _WALK_LIMITS,
    _buckets_in_range,
    _gh_env,
    _load_value_add_map,
    _parse_ts,
    already_aggregated,
    compute_blended_record,
    compute_classification_mix,
    compute_coder_reinvocation_ratio,
    compute_issues_worked,
    compute_latest_bucket_records,
    compute_lifecycle_counts,
    compute_per_agent_records,
    compute_period_aggregates,
    compute_range_aggregates,
    compute_value_add_ratio,
    compute_weekly_aggregates,
    day_bucket,
    fetch_github_issues,
    read_records,
    week_bucket,
)
import validate as pipeline_validate


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.rstrip("Z") + "+00:00")


def _raw_record(
    agent_id: str,
    ts: str,
    github_issue_number=1,
    total_cost_usd: float = 1.0,
    classification: str = "enhancement",
    **kwargs,
) -> dict:
    """Minimal raw (non-aggregate) record."""
    return {
        "timestamp_start": ts,
        "timestamp_end": ts,
        "github_issue_number": github_issue_number,
        "agent_id": agent_id,
        "cycle_id": "c",
        "duration_ms": 100,
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_input_tokens": 2,
        "cache_read_input_tokens": 3,
        "retry_count": 0,
        "retry_errors": [],
        "classification": classification,
        "total_cost_usd": total_cost_usd,
        "num_turns": 1,
        "is_error": False,
        **kwargs,
    }


# Monday 2026-09-28 = start of the bucket when aggregator runs on 2026-10-05
_NOW = _utc("2026-10-05T00:00:00Z")
_BUCKET_START = "2026-09-28T00:00:00Z"
_BUCKET_END   = "2026-10-04T23:59:59Z"
# A timestamp inside the bucket
_IN_BUCKET_TS = "2026-10-01T12:00:00Z"
# A timestamp outside the bucket (current week)
_OUT_TS = "2026-10-05T08:00:00Z"


class TestWeekBucket:
    def test_previous_monday_to_sunday(self):
        start, end = week_bucket(_NOW)
        assert start == _utc("2026-09-28T00:00:00Z")
        # Microsecond-precise upper bound (issue #533 PR review, RV-002):
        # one microsecond before next Monday, not one second.
        assert end == _utc("2026-09-28T00:00:00Z") + timedelta(weeks=1, microseconds=-1)

    def test_mid_week_run_same_result(self):
        # Running on Wednesday still targets the previous full week.
        start, end = week_bucket(_utc("2026-10-07T14:30:00Z"))
        assert start == _utc("2026-09-28T00:00:00Z")
        assert end == _utc("2026-09-28T00:00:00Z") + timedelta(weeks=1, microseconds=-1)

    def test_sunday_end_is_microsecond_precise_not_second_precise(self):
        # A record timestamped in the last second of Sunday must still fall
        # inside the bucket (the exact defect RV-002 fixed).
        start, end = week_bucket(_NOW)
        ts = _utc(_BUCKET_END) + timedelta(microseconds=500000)
        assert start <= ts <= end

    def test_first_record_of_week_included(self):
        start, end = week_bucket(_NOW)
        ts = _utc(_BUCKET_START)
        assert start <= ts <= end

    def test_last_record_of_week_included(self):
        start, end = week_bucket(_NOW)
        ts = _utc(_BUCKET_END)
        assert start <= ts <= end

    def test_record_at_new_week_start_excluded(self):
        start, end = week_bucket(_NOW)
        ts = _utc("2026-10-05T00:00:00Z")
        assert not (start <= ts <= end)


class TestAlreadyAggregated:
    def test_empty_records(self):
        assert already_aggregated([], _utc(_BUCKET_START), "week") is False

    def test_detects_existing_blended_record(self):
        existing = {
            "agent_id": METRICS_AGGREGATOR_ID,
            "period": "week",
            "timestamp_start": _BUCKET_START,
            "timestamp_end": _BUCKET_END,
        }
        assert already_aggregated([existing], _utc(_BUCKET_START), "week") is True

    def test_ignores_raw_records(self):
        raw = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        assert already_aggregated([raw], _utc(_BUCKET_START), "week") is False

    def test_different_period_not_matched(self):
        existing = {
            "agent_id": METRICS_AGGREGATOR_ID,
            "period": "month",
            "timestamp_start": _BUCKET_START,
        }
        assert already_aggregated([existing], _utc(_BUCKET_START), "week") is False


class TestWeeklyAggregation:
    """Scenario 1: weekly aggregate records appended with correct shape."""

    def test_returns_empty_when_no_bucket_records(self):
        records = [_raw_record("01_product_docs/issue-classifier", _OUT_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        assert result == []

    def test_returns_empty_when_already_aggregated(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        # First run
        result1 = compute_weekly_aggregates(records, _NOW)
        assert result1
        # Second run sees the blended record from result1
        all_records = records + result1
        result2 = compute_weekly_aggregates(all_records, _NOW)
        assert result2 == []

    def test_blended_row_fields(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["period"] == "week"
        assert blended["timestamp_start"] == _BUCKET_START
        assert blended["timestamp_end"] == _BUCKET_END

    def test_per_agent_row_fields(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        agent_rows = [r for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID]
        assert len(agent_rows) == 1
        row = agent_rows[0]
        assert row["agent_id"] == "01_product_docs/issue-classifier"
        assert row["period"] == "week"
        assert row["timestamp_start"] == _BUCKET_START
        assert row["timestamp_end"] == _BUCKET_END

    def test_excludes_records_outside_bucket(self):
        in_rec  = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        out_rec = _raw_record("01_product_docs/prd-writer", _OUT_TS)
        result = compute_weekly_aggregates([in_rec, out_rec], _NOW)
        agent_ids = {r["agent_id"] for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID}
        assert "01_product_docs/prd-writer" not in agent_ids

    def test_excludes_schedule_bookkeeping_records(self):
        claim = {
            "timestamp_start": _IN_BUCKET_TS,
            "timestamp_end": _IN_BUCKET_TS,
            "agent_id": "schedule/metrics-aggregation",
            "event": "schedule.claim",
            "flow": "metrics-aggregation",
            "github_issue_number": None,
            "cycle_id": "c",
            "duration_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "retry_count": 0,
            "retry_errors": [],
            "classification": None,
        }
        result = compute_weekly_aggregates([claim], _NOW)
        assert result == []


# Minimal value_add_map used by TestValueAddRatio tests (full phase-prefixed IDs,
# matching the pipeline.json declarations from issue #762).
_TEST_VALUE_ADD_MAP = {
    "01_product_docs/issue-classifier": "FIRST",
    "00_ondemand/sizer": "ALL",
    "01_product_docs/prd-writer": "ALL",
    "01_product_docs/prd-docs-updater": "FIRST",
    "03_execute/coder": "FIRST",
    "03_execute/pr-reviewer": "FIRST",
    "04_evaluate/coder": "NEVER",
}


class TestValueAddRatio:
    """Scenarios 2 and 3: value-add ratio using per-agent value_add from pipeline.json
    (issue #762).  All fixtures use full phase-prefixed agent_id strings (R11)."""

    def test_regular_issue(self):
        # 01_product_docs/issue-classifier=1 (FIRST), 01_product_docs/prd-writer=1
        # (ALL), 01_product_docs/prd-docs-updater=1 (FIRST), 03_execute/coder first
        # run=2 (FIRST -- only earliest counts), second coder run=3 (not counted),
        # 03_execute/pr-reviewer=1 (FIRST -- counted once)
        # value_add = 1+1+1+2+1 = 6; total = 1+1+1+2+3+1 = 9
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=1.0),
            _raw_record("01_product_docs/prd-docs-updater", _IN_BUCKET_TS,
                        total_cost_usd=1.0),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, total_cost_usd=2.0,
                        timestamp_start="2026-10-01T10:00:00Z",
                        timestamp_end="2026-10-01T10:00:00Z"),
            _raw_record("03_execute/coder", "2026-10-01T11:00:00Z",
                        total_cost_usd=3.0,
                        timestamp_start="2026-10-01T11:00:00Z",
                        timestamp_end="2026-10-01T11:00:00Z"),
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, total_cost_usd=1.0),
        ]
        ratio = compute_value_add_ratio(records, _TEST_VALUE_ADD_MAP)
        # value_add = 1+1+1+2+1 = 6; total = 9
        assert ratio is not None
        assert abs(ratio - 6.0 / 9.0) < 1e-9

    def test_spike_same_as_regular(self):
        # Spike and non-spike use the same computation (R12e): no classification branch.
        records_non_spike = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="bug"),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="bug"),
        ]
        records_spike = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="spike"),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="spike"),
        ]
        ratio_non_spike = compute_value_add_ratio(records_non_spike, _TEST_VALUE_ADD_MAP)
        ratio_spike = compute_value_add_ratio(records_spike, _TEST_VALUE_ADD_MAP)
        assert ratio_non_spike is not None
        assert ratio_spike is not None
        assert abs(ratio_non_spike - ratio_spike) < 1e-9

    def test_only_first_coder_counted(self):
        ts1 = "2026-10-01T08:00:00Z"
        ts2 = "2026-10-01T12:00:00Z"
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0),
            _raw_record("03_execute/coder", ts1, total_cost_usd=2.0,
                        timestamp_start=ts1, timestamp_end=ts1),
            _raw_record("03_execute/coder", ts2, total_cost_usd=5.0,
                        timestamp_start=ts2, timestamp_end=ts2),
        ]
        ratio = compute_value_add_ratio(records, _TEST_VALUE_ADD_MAP)
        # value_add = 1 (FIRST) + 2 (FIRST, earliest coder) = 3; total = 8
        assert ratio is not None
        assert abs(ratio - 3.0 / 8.0) < 1e-9

    def test_returns_none_when_no_issues(self):
        records = [
            {
                "timestamp_start": _IN_BUCKET_TS,
                "timestamp_end": _IN_BUCKET_TS,
                "agent_id": "01_product_docs/issue-classifier",
                "github_issue_number": None,
                "total_cost_usd": 1.0,
                "cycle_id": "c",
                "duration_ms": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "retry_count": 0,
                "retry_errors": [],
                "classification": None,
            }
        ]
        assert compute_value_add_ratio(records, _TEST_VALUE_ADD_MAP) is None

    def test_zero_cost_issue_skipped(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                               total_cost_usd=0.0)]
        assert compute_value_add_ratio(records, _TEST_VALUE_ADD_MAP) is None

    def test_multiple_issues_averaged(self):
        # Custom map: issue-classifier=FIRST, pr-reviewer=NEVER.
        # Issue 1: issue-classifier(FIRST)=2 -> value_add=2; pr-reviewer(NEVER)=2
        # contributes 0; total=4 -> ratio=0.5
        # Issue 2: issue-classifier(FIRST)=3 -> value_add=3; total=3 -> ratio=1.0
        # Average = 0.75
        value_add_map = {
            "01_product_docs/issue-classifier": "FIRST",
            "03_execute/pr-reviewer": "NEVER",
        }
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=1, total_cost_usd=2.0),
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS,
                        github_issue_number=1, total_cost_usd=2.0),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=2, total_cost_usd=3.0),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        assert ratio is not None
        assert abs(ratio - 0.75) < 1e-9


class TestValueAddRatioR12:
    """Acceptance-criteria tests R12a-R12h from issue #762."""

    def test_r12a_never_agent_contributes_zero(self):
        """R12a: NEVER agent contributes 0 to value_add_cost."""
        value_add_map = {"01_product_docs/issue-classifier": "NEVER"}
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=5.0),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # value_add_cost = 0, total = 5 -> ratio = 0.0
        assert ratio is not None
        assert abs(ratio - 0.0) < 1e-9

    def test_r12b_first_agent_counted_once_across_multiple_runs(self):
        """R12b: FIRST agent counts only the earliest-timestamped record per issue."""
        ts_early = "2026-10-01T08:00:00Z"
        ts_late = "2026-10-01T16:00:00Z"
        value_add_map = {"03_execute/coder": "FIRST"}
        records = [
            _raw_record("03_execute/coder", ts_early, total_cost_usd=2.0,
                        timestamp_start=ts_early, timestamp_end=ts_early),
            _raw_record("03_execute/coder", ts_late, total_cost_usd=10.0,
                        timestamp_start=ts_late, timestamp_end=ts_late),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # value_add_cost = 2.0 (earliest only); total = 12.0
        assert ratio is not None
        assert abs(ratio - 2.0 / 12.0) < 1e-9

    def test_r12c_all_agent_counted_on_every_run(self):
        """R12c: ALL agent counts total_cost_usd from every invocation."""
        value_add_map = {"01_product_docs/prd-writer": "ALL"}
        records = [
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=3.0),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=4.0),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # value_add_cost = 3+4 = 7; total = 7 -> ratio = 1.0
        assert ratio is not None
        assert abs(ratio - 1.0) < 1e-9

    def test_r12d_absent_agent_id_contributes_zero(self):
        """R12d: agent_id not in pipeline.json contributes 0 to value_add_cost."""
        value_add_map = {}  # no agents declared
        records = [
            _raw_record("some/unknown-agent", _IN_BUCKET_TS, total_cost_usd=5.0),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # value_add_cost = 0; total = 5 -> ratio = 0.0
        assert ratio is not None
        assert abs(ratio - 0.0) < 1e-9

    def test_r12e_spike_and_non_spike_identical_records_produce_identical_cost(self):
        """R12e: spike and non-spike issues with identical records produce identical
        value_add_cost (no classification-dependent branches)."""
        value_add_map = {
            "01_product_docs/issue-classifier": "FIRST",
            "01_product_docs/prd-writer": "ALL",
        }
        spike_records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="spike"),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=2.0, classification="spike"),
        ]
        non_spike_records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        total_cost_usd=1.0, classification="bug"),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        total_cost_usd=2.0, classification="bug"),
        ]
        ratio_spike = compute_value_add_ratio(spike_records, value_add_map)
        ratio_non_spike = compute_value_add_ratio(non_spike_records, value_add_map)
        assert ratio_spike is not None
        assert ratio_non_spike is not None
        assert abs(ratio_spike - ratio_non_spike) < 1e-9

    def test_r12h_pr_reviewer_three_runs_counts_only_earliest(self):
        """R12h: 03_execute/pr-reviewer (FIRST) with three records counts only the
        earliest-timestamped record."""
        ts1 = "2026-10-01T08:00:00Z"
        ts2 = "2026-10-01T12:00:00Z"
        ts3 = "2026-10-01T18:00:00Z"
        value_add_map = {"03_execute/pr-reviewer": "FIRST"}
        records = [
            _raw_record("03_execute/pr-reviewer", ts1, total_cost_usd=1.0,
                        timestamp_start=ts1, timestamp_end=ts1),
            _raw_record("03_execute/pr-reviewer", ts2, total_cost_usd=2.0,
                        timestamp_start=ts2, timestamp_end=ts2),
            _raw_record("03_execute/pr-reviewer", ts3, total_cost_usd=3.0,
                        timestamp_start=ts3, timestamp_end=ts3),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # value_add_cost = 1.0 (earliest); total = 6.0
        assert ratio is not None
        assert abs(ratio - 1.0 / 6.0) < 1e-9


class TestValidatePipeline:
    """R12f and R12g: pipeline/validate.py rejects steps with absent or invalid
    value_add fields (issue #762)."""

    def _make_pipeline_with_step(self, step_extra: dict) -> dict:
        """Minimal pipeline.json dict with one agent step carrying step_extra fields."""
        step = {
            "agent": "03_execute/coder",
            "phase": "03_execute",
            "trigger": {"label": "create-pr:complete"},
            "human_gate_after": False,
            "dependencies": [],
            "expected_effect": {"commits": True},
            "description": "test step",
        }
        step.update(step_extra)
        return {
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue"},
                    "steps": [step],
                }
            },
            "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        }

    def test_r12f_absent_value_add_fails_validation(self):
        """R12f: a step without value_add fails validate_value_add_field."""
        pipeline = self._make_pipeline_with_step({})
        errors = pipeline_validate.validate_value_add_field(pipeline)
        assert any("value_add" in e for e in errors)

    def test_r12g_integer_value_add_fails_validation(self):
        """R12g: value_add set to an integer fails validate_value_add_field."""
        pipeline = self._make_pipeline_with_step({"value_add": 1})
        errors = pipeline_validate.validate_value_add_field(pipeline)
        assert any("value_add" in e for e in errors)

    def test_r12g_lowercase_value_add_fails_validation(self):
        """R12g: value_add set to a lowercase string fails validate_value_add_field."""
        pipeline = self._make_pipeline_with_step({"value_add": "first"})
        errors = pipeline_validate.validate_value_add_field(pipeline)
        assert any("value_add" in e for e in errors)

    def test_valid_value_add_passes_validation(self):
        """A step with a valid value_add passes validate_value_add_field."""
        for value in ("NEVER", "FIRST", "ALL"):
            pipeline = self._make_pipeline_with_step({"value_add": value})
            errors = pipeline_validate.validate_value_add_field(pipeline)
            assert errors == [], f"expected no errors for value_add={value!r}, got: {errors}"


class TestClassificationMix:
    """Scenario 4: classification-mix ratio."""

    def test_all_feature_research(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=1, classification="enhancement"),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=2, classification="spike"),
        ]
        ratio = compute_classification_mix(records)
        assert ratio == 1.0

    def test_mixed_portfolio(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=1, classification="enhancement"),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=2, classification="spike"),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=3, classification="bug"),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=4, classification="tech-debt"),
        ]
        # feature_research=2, corrective=2, total=4 -> 0.5
        ratio = compute_classification_mix(records)
        assert ratio is not None
        assert abs(ratio - 0.5) < 1e-9

    def test_null_classification_excluded(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=1, classification="enhancement"),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=2, classification=None),  # excluded
        ]
        ratio = compute_classification_mix(records)
        # Only issue 1 counts: feature_research=1, corrective=0, total=1 -> 1.0
        assert ratio == 1.0

    def test_returns_none_when_no_classified_issues(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, classification=None)
        ]
        assert compute_classification_mix(records) is None

    def test_each_issue_counted_once(self):
        # Same issue seen from two records -- should count once.
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS,
                        github_issue_number=1, classification="bug"),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS,
                        github_issue_number=1, classification="bug"),
        ]
        ratio = compute_classification_mix(records)
        # 0 feature_research, 1 corrective -> 0.0
        assert ratio is not None
        assert ratio == 0.0


class TestCoderReinvocationRatio:
    """ratio_coder_invocations-issue: how many times coder runs per issue it
    touches -- reconstructs pr-reviewer's/epic-pr-reviewer's review_loop
    re-invocation count from raw invocation records, since review-cycle:N
    lives only as a GitHub label, never in a metrics record."""

    def test_single_pass_acceptance_gives_ratio_one(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=2),
        ]
        ratio = compute_coder_reinvocation_ratio(records)
        assert ratio == 1.0

    def test_one_issue_needed_three_coder_passes(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=2),
        ]
        # issue 1: 3 invocations, issue 2: 1 invocation -> 4 invocations / 2 issues = 2.0
        ratio = compute_coder_reinvocation_ratio(records)
        assert ratio == 2.0

    def test_epic_completion_coder_counts_too(self):
        """04_evaluate/coder (epic-completion's own review_loop target) must
        count alongside 03_execute/coder -- both are re-invoked by their
        respective reviewer's REQUEST_CHANGES outcome."""
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("04_evaluate/coder", _IN_BUCKET_TS, github_issue_number=2),
            _raw_record("04_evaluate/coder", _IN_BUCKET_TS, github_issue_number=2),
        ]
        ratio = compute_coder_reinvocation_ratio(records)
        assert ratio == 1.5

    def test_non_coder_agents_are_ignored(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS, github_issue_number=1),
        ]
        ratio = compute_coder_reinvocation_ratio(records)
        assert ratio == 1.0

    def test_records_without_an_issue_number_are_excluded(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=None),
        ]
        ratio = compute_coder_reinvocation_ratio(records)
        assert ratio == 1.0

    def test_returns_none_when_no_coder_invocations(self):
        records = [
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, github_issue_number=1),
        ]
        assert compute_coder_reinvocation_ratio(records) is None

    def test_blended_record_carries_the_ratio_field(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
        ]
        rec = compute_blended_record(
            records, _utc(_BUCKET_START), _utc(_BUCKET_END), "week",
        )
        assert rec["ratio_coder_invocations-issue"] == 2.0

    def test_blended_record_omits_the_field_when_not_computable(self):
        records = [
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, github_issue_number=1),
        ]
        rec = compute_blended_record(
            records, _utc(_BUCKET_START), _utc(_BUCKET_END), "week",
        )
        assert "ratio_coder_invocations-issue" not in rec


class TestPerAgentBreakdown:
    """Scenario 5: per-agent rows alongside blended total."""

    def test_one_row_per_agent(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=1.0),
            _raw_record("01_product_docs/prd-writer",        _IN_BUCKET_TS, total_cost_usd=2.0),
        ]
        result = compute_weekly_aggregates(records, _NOW)
        agent_rows = [r for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID]
        agent_ids = {r["agent_id"] for r in agent_rows}
        assert agent_ids == {"01_product_docs/issue-classifier", "01_product_docs/prd-writer"}

    def test_blended_row_present(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        blended_rows = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended_rows) == 1

    def test_per_agent_cost_sum(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=1.5),
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=0.5),
        ]
        start, end = week_bucket(_NOW)
        rows = compute_per_agent_records(records, start, end, "week")
        assert len(rows) == 1
        assert abs(rows[0]["sum_cost_usd"] - 2.0) < 1e-9
        assert rows[0]["count_invocations"] == 2

    def test_per_agent_token_sums(self):
        r = _raw_record(
            "01_product_docs/prd-writer", _IN_BUCKET_TS,
            input_tokens=100, output_tokens=50,
            cache_creation_input_tokens=10, cache_read_input_tokens=20,
        )
        start, end = week_bucket(_NOW)
        rows = compute_per_agent_records([r], start, end, "week")
        assert rows[0]["sum_input_tokens"]  == 100
        assert rows[0]["sum_output_tokens"] == 50
        assert rows[0]["sum_cache_creation_input_tokens"] == 10
        assert rows[0]["sum_cache_read_input_tokens"]     == 20

    def test_blended_cost_sum_across_agents(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=1.0),
            _raw_record("01_product_docs/prd-writer",        _IN_BUCKET_TS, total_cost_usd=2.0),
        ]
        start, end = week_bucket(_NOW)
        blended = compute_blended_record(records, start, end, "week")
        assert abs(blended["sum_cost_usd"] - 3.0) < 1e-9


class TestFieldNames:
    """Scenario 6: unambiguous field names for cost vs token metrics."""

    def test_cost_fields_contain_cost_usd(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=1.0)]
        result = compute_weekly_aggregates(records, _NOW)
        for row in result:
            for key in row:
                if "cost" in key.lower():
                    assert "cost_usd" in key or key == "model_mix_cost_usd", (
                        f"Cost field {key!r} does not contain 'cost_usd'"
                    )

    def test_token_fields_end_with_tokens(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        for row in result:
            for key in row:
                if "token" in key.lower():
                    assert key.endswith("_tokens"), (
                        f"Token field {key!r} does not end with '_tokens'"
                    )

    def test_no_field_implies_tokens_are_cost(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        for row in result:
            for key in row:
                # A field with both "token" and "cost" would imply they are the same unit.
                if "token" in key.lower() and "cost" in key.lower():
                    pytest.fail(
                        f"Field {key!r} conflates token count with cost unit"
                    )


class TestMissingNullFields:
    """Scenario 7: missing or null fields do not abort aggregation."""

    def test_null_classification_no_error(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, classification=None)]
        result = compute_weekly_aggregates(records, _NOW)
        assert result  # did not raise

    def test_missing_total_cost_usd(self):
        rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        del rec["total_cost_usd"]
        result = compute_weekly_aggregates([rec], _NOW)
        assert result
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["sum_cost_usd"] == 0.0

    def test_missing_duration_ms(self):
        rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        del rec["duration_ms"]
        result = compute_weekly_aggregates([rec], _NOW)
        assert result

    def test_null_retry_count(self):
        rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        rec["retry_count"] = None
        result = compute_weekly_aggregates([rec], _NOW)
        assert result

    def test_null_num_turns(self):
        rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        rec["num_turns"] = None
        result = compute_weekly_aggregates([rec], _NOW)
        assert result

    def test_multiple_records_some_missing_fields(self):
        r1 = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS, total_cost_usd=1.0)
        r2 = _raw_record("01_product_docs/prd-writer", _IN_BUCKET_TS)
        del r2["total_cost_usd"]  # missing
        result = compute_weekly_aggregates([r1, r2], _NOW)
        assert result
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        # r1 contributes 1.0; r2 contributes 0.0 (missing handled as 0)
        assert abs(blended["sum_cost_usd"] - 1.0) < 1e-9


class TestIdempotency:
    """P-11 idempotency: a re-run does not double-apply the aggregation."""

    def test_second_run_returns_empty(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        first_pass = compute_weekly_aggregates(records, _NOW)
        assert first_pass
        second_pass = compute_weekly_aggregates(records + first_pass, _NOW)
        assert second_pass == []

    def test_required_schema_fields_present_in_blended(self):
        """Blended row satisfies METRICS_SCHEMA required fields."""
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        required = [
            "timestamp_start", "timestamp_end", "github_issue_number",
            "agent_id", "cycle_id", "duration_ms",
            "input_tokens", "output_tokens", "retry_count", "retry_errors",
            "classification",
        ]
        for field in required:
            assert field in blended, f"Required field {field!r} missing from blended row"

    def test_required_schema_fields_present_in_per_agent(self):
        """Per-agent rows satisfy METRICS_SCHEMA required fields."""
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_weekly_aggregates(records, _NOW)
        per_agent = next(r for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID)
        required = [
            "timestamp_start", "timestamp_end", "github_issue_number",
            "agent_id", "cycle_id", "duration_ms",
            "input_tokens", "output_tokens", "retry_count", "retry_errors",
            "classification",
        ]
        for field in required:
            assert field in per_agent, f"Required field {field!r} missing from per-agent row"


class TestCacheEfficiency:
    def test_ratio_computed_when_cache_present(self):
        rec = _raw_record(
            "01_product_docs/issue-classifier", _IN_BUCKET_TS,
            cache_creation_input_tokens=100, cache_read_input_tokens=300,
        )
        start, end = week_bucket(_NOW)
        blended = compute_blended_record([rec], start, end, "week")
        # ratio = 300 / (100 + 300) = 0.75
        assert "ratio_cache_efficiency" in blended
        assert abs(blended["ratio_cache_efficiency"] - 0.75) < 1e-6

    def test_ratio_absent_when_no_cache(self):
        rec = _raw_record(
            "01_product_docs/issue-classifier", _IN_BUCKET_TS,
            cache_creation_input_tokens=0, cache_read_input_tokens=0,
        )
        start, end = week_bucket(_NOW)
        blended = compute_blended_record([rec], start, end, "week")
        assert "ratio_cache_efficiency" not in blended


class TestBucketGenericPeriod:
    """The period field is a passthrough -- month aggregates would use the same functions."""

    def test_period_field_stored_in_per_agent_row(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        start, end = week_bucket(_NOW)
        rows = compute_per_agent_records(records, start, end, "week")
        assert rows[0]["period"] == "week"

    def test_period_field_stored_in_blended_row(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        start, end = week_bucket(_NOW)
        blended = compute_blended_record(records, start, end, "week")
        assert blended["period"] == "week"


class TestComputePeriodAggregates:
    """compute_period_aggregates dispatches the bucket function by period
    (issue #533 PR review, RV-003) -- adding a later "month" period is adding
    a bucket function and one _BUCKET_FUNCS entry, not restructuring this."""

    def test_week_and_day_are_registered_periods(self):
        assert "week" in _BUCKET_FUNCS
        assert "day" in _BUCKET_FUNCS

    def test_week_bucket_is_the_registered_function(self):
        assert _BUCKET_FUNCS["week"] is week_bucket

    def test_day_bucket_is_the_registered_function(self):
        assert _BUCKET_FUNCS["day"] is day_bucket

    def test_unknown_period_raises_rather_than_silently_resolving(self):
        with pytest.raises(KeyError):
            compute_period_aggregates([], _NOW, period="month")

    @staticmethod
    def _without_cycle_id(rows):
        # cycle_id is a fresh uuid4 per call (see _base_record) -- excluded
        # so two independent computations can be compared structurally.
        return [{k: v for k, v in row.items() if k != "cycle_id"} for row in rows]

    def test_default_period_matches_compute_weekly_aggregates(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        assert self._without_cycle_id(
            compute_period_aggregates(records, _NOW)
        ) == self._without_cycle_id(compute_weekly_aggregates(records, _NOW))

    def test_explicit_week_period_matches_compute_weekly_aggregates(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        assert self._without_cycle_id(
            compute_period_aggregates(records, _NOW, period="week")
        ) == self._without_cycle_id(compute_weekly_aggregates(records, _NOW))


class TestReadRecordsFailsClosed:
    """A git fetch failure must propagate, not be read as "no records"
    (issue #533 PR review, RV-001; STD-ARCH-014 fail closed). Swallowing it
    made aggregate-metrics.sh report `complete` on a network/auth failure --
    indistinguishable from a legitimately quiet week."""

    def test_fetch_failure_raises_rather_than_returning_empty(self):
        fetch_result = subprocess.CompletedProcess(
            args=["git", "fetch"], returncode=128, stdout=b"",
            stderr=b"fatal: could not read Username for 'https://github.com'",
        )
        with patch("metrics_aggregator.subprocess.run", return_value=fetch_result):
            with pytest.raises(RuntimeError):
                read_records()

    def test_missing_file_on_an_existing_branch_returns_empty(self):
        # git fetch succeeds; git show fails only because records.jsonl does
        # not exist yet on the branch -- a legitimately empty ledger, not a
        # failure.
        fetch_result = subprocess.CompletedProcess(args=["git", "fetch"], returncode=0)
        show_result = subprocess.CompletedProcess(
            args=["git", "show"], returncode=128, stdout="", stderr="fatal: path not in tree"
        )
        with patch("metrics_aggregator.subprocess.run", side_effect=[fetch_result, show_result]):
            assert read_records() == []


class TestParseTs:
    """issue #533 PR review, RV-002: a timestamp already carrying an
    explicit offset must not have another one appended."""

    def test_z_suffix(self):
        assert _parse_ts("2026-10-01T10:00:00Z") == _utc("2026-10-01T10:00:00Z")

    def test_explicit_utc_offset(self):
        assert _parse_ts("2026-10-01T10:00:00+00:00") == _utc("2026-10-01T10:00:00Z")

    def test_non_utc_offset(self):
        parsed = _parse_ts("2026-10-01T10:00:00+05:00")
        assert parsed is not None
        assert parsed.utcoffset().total_seconds() == 5 * 3600

    def test_invalid_string_returns_none(self):
        assert _parse_ts("not-a-timestamp") is None

    def test_non_string_returns_none(self):
        assert _parse_ts(None) is None
        assert _parse_ts(12345) is None


# Scenario 1 (feature docs: daily aggregation covers previous complete calendar day)
class TestDayBucket:
    """day_bucket() returns the previous complete calendar day (UTC) with
    microsecond-precision upper bound, matching the same care as week_bucket()
    (issue #547)."""

    # Aggregator runs 2026-10-07 01:00 UTC; previous day was 2026-10-06.
    _NOW_DAY = _utc("2026-10-07T01:00:00Z")
    _DAY_START = "2026-10-06T00:00:00Z"
    _DAY_END_S  = "2026-10-06T23:59:59Z"

    def test_previous_calendar_day_start_and_end(self):
        start, end = day_bucket(self._NOW_DAY)
        assert start == _utc(self._DAY_START)
        # Microsecond-precise upper bound: one microsecond before today midnight.
        assert end == _utc("2026-10-07T00:00:00Z") - timedelta(microseconds=1)

    def test_microsecond_upper_bound_not_second(self):
        # A record timestamped in the last second of yesterday must fall inside the bucket.
        start, end = day_bucket(self._NOW_DAY)
        ts_last_second = _utc("2026-10-06T23:59:59Z") + timedelta(microseconds=500000)
        assert start <= ts_last_second <= end

    def test_first_record_of_day_included(self):
        start, end = day_bucket(self._NOW_DAY)
        assert start <= _utc(self._DAY_START) <= end

    def test_last_record_of_day_included_at_second_boundary(self):
        start, end = day_bucket(self._NOW_DAY)
        assert start <= _utc(self._DAY_END_S) <= end

    def test_record_at_today_midnight_excluded(self):
        start, end = day_bucket(self._NOW_DAY)
        today_midnight = _utc("2026-10-07T00:00:00Z")
        assert not (start <= today_midnight <= end)

    def test_record_two_days_ago_excluded(self):
        start, end = day_bucket(self._NOW_DAY)
        two_days_ago = _utc("2026-10-05T12:00:00Z")
        assert not (start <= two_days_ago <= end)

    def test_day_period_aggregates_with_day_bucket(self):
        # Records timestamped during yesterday are bucketed as period=day.
        yesterday_ts = "2026-10-06T15:00:00Z"
        records = [_raw_record("01_product_docs/issue-classifier", yesterday_ts)]
        result = compute_period_aggregates(records, self._NOW_DAY, period="day")
        assert result
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["period"] == "day"
        assert blended["timestamp_start"] == self._DAY_START

    def test_idempotency_for_day_period(self):
        yesterday_ts = "2026-10-06T15:00:00Z"
        records = [_raw_record("01_product_docs/issue-classifier", yesterday_ts)]
        first = compute_period_aggregates(records, self._NOW_DAY, period="day")
        assert first
        second = compute_period_aggregates(records + first, self._NOW_DAY, period="day")
        assert second == []

    def test_day_bucket_run_at_midnight_targets_the_previous_day(self):
        # Running exactly at midnight should still target yesterday, not today.
        at_midnight = _utc("2026-10-07T00:00:00Z")
        start, end = day_bucket(at_midnight)
        assert start == _utc("2026-10-06T00:00:00Z")


class TestBoundedBackwardWalk:
    """Bounded backward walk for multi-bucket gap recovery (issue #669).

    Traceability to Gherkin scenarios in issue #669:
      Multiple missing weekly buckets oldest first  -> test_three_missing_weekly_buckets_oldest_first
      Walk halts at first already-aggregated bucket -> test_walk_halts_at_already_aggregated_bucket
      Empty records weekly walk bounded             -> test_empty_records_walk_bounded_weekly
      Empty records daily walk bounded              -> test_empty_records_walk_bounded_daily
      Single missing bucket unchanged               -> test_single_missing_bucket_unchanged
      --now controls walk start                     -> test_now_override_controls_walk_start
    """

    # _NOW = 2026-10-05 (Monday).
    # Buckets, newest first:
    #   i=0: 2026-09-28 .. 2026-10-04
    #   i=1: 2026-09-21 .. 2026-09-27
    #   i=2: 2026-09-14 .. 2026-09-20
    #   i=3: 2026-09-07 .. 2026-09-13

    _WEEK0_TS = "2026-10-01T12:00:00Z"  # inside bucket i=0
    _WEEK1_TS = "2026-09-24T12:00:00Z"  # inside bucket i=1
    _WEEK2_TS = "2026-09-17T12:00:00Z"  # inside bucket i=2

    def test_three_missing_weekly_buckets_oldest_first(self):
        records = [
            _raw_record("01_product_docs/issue-classifier", self._WEEK0_TS),
            _raw_record("01_product_docs/issue-classifier", self._WEEK1_TS),
            _raw_record("01_product_docs/issue-classifier", self._WEEK2_TS),
        ]
        result = compute_period_aggregates(records, _NOW, period="week")
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 3
        # Oldest bucket first
        assert blended[0]["timestamp_start"] == "2026-09-14T00:00:00Z"
        assert blended[0]["timestamp_end"]   == "2026-09-20T23:59:59Z"
        assert blended[1]["timestamp_start"] == "2026-09-21T00:00:00Z"
        assert blended[1]["timestamp_end"]   == "2026-09-27T23:59:59Z"
        assert blended[2]["timestamp_start"] == "2026-09-28T00:00:00Z"
        assert blended[2]["timestamp_end"]   == "2026-10-04T23:59:59Z"

    def test_walk_halts_at_already_aggregated_bucket(self):
        # Buckets i=0 and i=1 are missing; bucket i=2 is already aggregated.
        # Exactly 2 aggregate row sets should be appended; the already-aggregated
        # bucket must not be duplicated.
        existing_agg = {
            "agent_id": METRICS_AGGREGATOR_ID,
            "period": "week",
            "timestamp_start": "2026-09-14T00:00:00Z",
            "timestamp_end":   "2026-09-20T23:59:59Z",
        }
        records = [
            _raw_record("01_product_docs/issue-classifier", self._WEEK0_TS),
            _raw_record("01_product_docs/issue-classifier", self._WEEK1_TS),
            existing_agg,
        ]
        result = compute_period_aggregates(records, _NOW, period="week")
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 2
        starts = {r["timestamp_start"] for r in blended}
        assert "2026-09-14T00:00:00Z" not in starts  # already-aggregated bucket not duplicated
        assert "2026-09-21T00:00:00Z" in starts
        assert "2026-09-28T00:00:00Z" in starts

    def test_empty_records_walk_bounded_weekly(self):
        result = compute_period_aggregates([], _NOW, period="week")
        assert result == []

    def test_empty_records_walk_bounded_daily(self):
        result = compute_period_aggregates([], _NOW, period="day")
        assert result == []

    def test_walk_limit_constants_match_spec(self):
        assert _WALK_LIMITS["week"] == 52
        assert _WALK_LIMITS["day"] == 366

    def test_single_missing_bucket_unchanged(self):
        records = [_raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)]
        result = compute_period_aggregates(records, _NOW, period="week")
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 1
        assert blended[0]["timestamp_start"] == _BUCKET_START
        assert blended[0]["timestamp_end"]   == _BUCKET_END

    def test_now_override_controls_walk_start(self):
        # 2024-01-14 is a Sunday (weekday=6); the most recent complete week is
        # Mon 2024-01-01 .. Sun 2024-01-07.
        custom_now = _utc("2024-01-14T12:00:00Z")
        week_ts = "2024-01-03T12:00:00Z"  # inside 2024-01-01 .. 2024-01-07
        records = [_raw_record("01_product_docs/issue-classifier", week_ts)]
        result = compute_period_aggregates(records, custom_now, period="week")
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 1
        assert blended[0]["timestamp_start"] == "2024-01-01T00:00:00Z"


class TestLoadValueAddMap:
    """Review findings on #762: exercise the real loader, its failure path, and
    the FIRST null-timestamp guard."""

    def test_loads_map_from_a_pipeline_json_file(self, tmp_path):
        import json as _json
        path = tmp_path / "pipeline.json"
        path.write_text(_json.dumps({"flows": {"f": {"steps": [
            {"agent": "01_product_docs/prd-writer", "value_add": "ALL"},
            {"agent": "03_execute/coder", "value_add": "FIRST"},
            {"agent": "03_execute/ci-gate", "value_add": "NEVER"},
        ]}}}))
        result = _load_value_add_map(str(path))
        assert result["01_product_docs/prd-writer"] == "ALL"
        assert result["03_execute/coder"] == "FIRST"
        assert result["03_execute/ci-gate"] == "NEVER"

    def test_real_pipeline_json_has_phase_prefixed_ids(self):
        result = _load_value_add_map()
        assert result.get("01_product_docs/prd-writer") == "ALL"
        assert result.get("00_ondemand/sizer") == "ALL"
        assert result.get("03_execute/coder") == "FIRST"
        assert result.get("03_execute/pr-reviewer") == "FIRST"
        assert set(result.values()) <= {"NEVER", "FIRST", "ALL"}

    def test_unreadable_file_warns_and_returns_empty(self, tmp_path, capsys):
        result = _load_value_add_map(str(tmp_path / "missing.json"))
        assert result == {}
        assert "could not load value_add map" in capsys.readouterr().err

    def test_malformed_file_warns_and_returns_empty(self, tmp_path, capsys):
        path = tmp_path / "pipeline.json"
        path.write_text("{not json")
        assert _load_value_add_map(str(path)) == {}
        assert "could not load value_add map" in capsys.readouterr().err

    def test_first_ignores_a_record_without_a_timestamp(self):
        ts = "2026-10-01T08:00:00Z"
        value_add_map = {"03_execute/coder": "FIRST"}
        records = [
            _raw_record("03_execute/coder", ts, total_cost_usd=7.0,
                        timestamp_start=None, timestamp_end=None),
            _raw_record("03_execute/coder", ts, total_cost_usd=2.0,
                        timestamp_start=ts, timestamp_end=ts),
        ]
        ratio = compute_value_add_ratio(records, value_add_map)
        # Earliest timestamped record (2.0) counts, not the null one (7.0).
        assert ratio is not None
        assert abs(ratio - 2.0 / 9.0) < 1e-9


# ---------------------------------------------------------------------------
# Lifecycle count metrics tests (issue #816)
# ---------------------------------------------------------------------------

def _gh_issue(number, created_at, closed_at=None, state_reason=None):
    """Minimal GitHub issue dict (no pull_request key)."""
    return {
        "number": number,
        "created_at": created_at,
        "closed_at": closed_at,
        "state_reason": state_reason,
    }


def _gh_pr(number, created_at, closed_at=None, state_reason=None):
    """Minimal GitHub pull-request item (has pull_request key)."""
    return {
        "number": number,
        "created_at": created_at,
        "closed_at": closed_at,
        "state_reason": state_reason,
        "pull_request": {"url": "https://github.com/example/repo/pulls/1"},
    }


class TestComputeLifecycleCounts:
    """Tests for compute_lifecycle_counts (issue #816).

    Traceability to feature scenarios:
      Epic-labelled issue counted without type filter  -> test_no_type_filter_applied
      Pull requests excluded from all lifecycle counts -> (pull_request exclusion
                                                          handled by fetch_github_issues;
                                                          lifecycle_counts operates on
                                                          pre-filtered list)
      count_issues_worked deduplicates                 -> TestComputeIssuesWorked
      Bucket with GitHub activity but no step records  -> TestGitHubOnlyBuckets
      GitHub failure leaves count_issues_worked unaffected -> TestGitHubFailureFallback
      pdd_measurements excluded from invocation buckets -> TestPddMeasurementsExclusion
    """

    def test_created_in_bucket(self):
        issues = [_gh_issue(1, _BUCKET_START)]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_created"] == 1
        assert counts["count_issues_complete"] == 0
        assert counts["count_issues_cancelled"] == 0

    def test_created_before_bucket_not_counted_as_created(self):
        # Created before bucket start: not in count_issues_created
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_created"] == 0

    def test_completed_in_bucket(self):
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z",
                            closed_at=_BUCKET_START, state_reason="completed")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_complete"] == 1
        assert counts["count_issues_cancelled"] == 0

    def test_cancelled_not_planned(self):
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z",
                            closed_at=_BUCKET_START, state_reason="not_planned")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_cancelled"] == 1
        assert counts["count_issues_complete"] == 0

    def test_cancelled_duplicate(self):
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z",
                            closed_at=_BUCKET_START, state_reason="duplicate")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_cancelled"] == 1

    def test_open_at_bucket_end_created_before_and_never_closed(self):
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_open"] == 1

    def test_open_at_bucket_end_closed_after_bucket(self):
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z",
                            closed_at="2026-10-10T00:00:00Z", state_reason="completed")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_open"] == 1

    def test_not_open_if_created_after_bucket_end(self):
        # Created after bucket end: not open at bucket end
        issues = [_gh_issue(1, "2026-10-10T00:00:00Z")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_open"] == 0

    def test_not_open_if_closed_within_bucket(self):
        # Closed within the bucket: not open at bucket end
        issues = [_gh_issue(1, "2026-09-01T00:00:00Z",
                            closed_at=_BUCKET_START, state_reason="completed")]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_open"] == 0

    def test_no_type_filter_applied(self):
        # Feature scenario: epic-labelled issue counted the same as enhancement.
        # GitHub issues API returns issues without filtering by label; lifecycle
        # counts operate on the pre-filtered list -- any issue in the list counts.
        epic_issue = _gh_issue(100, _IN_BUCKET_TS)
        enhancement_issue = _gh_issue(101, _IN_BUCKET_TS)
        counts = compute_lifecycle_counts(
            [epic_issue, enhancement_issue], _utc(_BUCKET_START), _utc(_BUCKET_END)
        )
        assert counts["count_issues_created"] == 2

    def test_empty_issues_all_zero(self):
        counts = compute_lifecycle_counts([], _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts == {
            "count_issues_created": 0,
            "count_issues_complete": 0,
            "count_issues_cancelled": 0,
            "count_issues_open": 0,
        }

    def test_missing_created_at_issue_ignored(self):
        # An issue without created_at is skipped entirely
        issues = [{"number": 1, "closed_at": None, "state_reason": None}]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_created"] == 0
        assert counts["count_issues_open"] == 0

    def test_multiple_issues_across_created_complete_cancelled(self):
        issues = [
            _gh_issue(1, _IN_BUCKET_TS),
            _gh_issue(2, "2026-09-01T00:00:00Z",
                      closed_at=_IN_BUCKET_TS, state_reason="completed"),
            _gh_issue(3, "2026-09-01T00:00:00Z",
                      closed_at=_IN_BUCKET_TS, state_reason="not_planned"),
        ]
        counts = compute_lifecycle_counts(issues, _utc(_BUCKET_START), _utc(_BUCKET_END))
        assert counts["count_issues_created"] == 1
        assert counts["count_issues_complete"] == 1
        assert counts["count_issues_cancelled"] == 1


class TestComputeIssuesWorked:
    """Tests for compute_issues_worked (issue #816).

    Traceability to feature scenarios:
      count_issues_worked deduplicates repeated issue numbers in a bucket
        -> test_deduplicates_repeated_issue_numbers
      Issue with records in two buckets contributes to each bucket separately
        -> (computed per-bucket in compute_period_aggregates; each call to
            compute_issues_worked gets only that bucket's records)
      Aggregator rows and pdd_measurements excluded
        -> test_aggregator_rows_excluded, test_pdd_measurements_excluded_via_bucket_filter
      Step records without a github_issue_number excluded
        -> test_records_without_issue_number_excluded
      Epic parent and two sub-issues each count as one worked issue
        -> test_epic_parent_and_sub_issues_each_count_once
    """

    def test_deduplicates_repeated_issue_numbers(self):
        # Feature scenario: three records with issue numbers 100, 100, 200 -> 2
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=100),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=100),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=200),
        ]
        assert compute_issues_worked(records) == 2

    def test_records_without_issue_number_excluded(self):
        # Feature scenario: one record with issue 100, one with no issue number -> 1
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=100),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=None),
        ]
        assert compute_issues_worked(records) == 1

    def test_epic_parent_and_sub_issues_each_count_once(self):
        # Feature scenario: epic parent (#200) and two sub-issues (#201, #202) -> 3
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=200),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=201),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=202),
        ]
        assert compute_issues_worked(records) == 3

    def test_empty_records_returns_zero(self):
        assert compute_issues_worked([]) == 0

    def test_aggregator_rows_excluded_via_pipeline(self):
        # Aggregator rows are excluded from bucket_records before compute_issues_worked
        # is called (compute_period_aggregates filters _is_aggregate). Verify via
        # compute_period_aggregates: an aggregator row from a previous bucket in the
        # records list does not inflate count_issues_worked for the current bucket.
        prev_bucket_start = "2026-09-21T00:00:00Z"
        prev_agg_row = {
            "agent_id": METRICS_AGGREGATOR_ID,
            "period": "week",
            "timestamp_start": prev_bucket_start,
            "timestamp_end": "2026-09-27T23:59:59Z",
            "github_issue_number": None,
            "cycle_id": "agg",
        }
        regular = _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=99)
        result = compute_period_aggregates([prev_agg_row, regular], _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["count_issues_worked"] == 1

    def test_issue_in_two_buckets_counted_once_per_bucket(self):
        # Feature scenario: issue #100 has step records in both a June week bucket
        # and a July week bucket; count_issues_worked is 1 in each bucket separately.
        # Uses _NOW (2026-10-05 Monday), so:
        #   bucket i=0: 2026-09-28 .. 2026-10-04 (_IN_BUCKET_TS falls here)
        #   bucket i=1: 2026-09-21 .. 2026-09-27 (earlier_ts falls here)
        earlier_ts = "2026-09-24T12:00:00Z"
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=100),
            _raw_record("03_execute/coder", earlier_ts, github_issue_number=100),
        ]
        result = compute_period_aggregates(records, _NOW)
        blended_rows = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended_rows) == 2, "expected one blended row per bucket"
        for row in blended_rows:
            assert row["count_issues_worked"] == 1, (
                f"bucket {row['timestamp_start']}: expected count_issues_worked=1, "
                f"got {row['count_issues_worked']}"
            )


class TestPddMeasurementsExclusion:
    """pdd_measurements records are excluded from invocation buckets (issue #816).

    Traceability to feature scenario:
      Aggregator rows and pdd_measurements excluded from count_issues_worked
        -> test_pdd_measurements_not_in_count_issues_worked
      pdd_measurements records excluded from invocation count buckets
        -> test_pdd_measurements_not_in_count_invocations
    """

    def _pdd_record(self, ts, github_issue_number=51):
        rec = _raw_record("01_product_docs/pdd-measurements", ts,
                          github_issue_number=github_issue_number)
        rec["record_type"] = "pdd_measurements"
        return rec

    def test_pdd_measurements_not_in_count_issues_worked(self):
        # Feature scenario: pdd_measurements record not counted in count_issues_worked
        pdd = self._pdd_record(_IN_BUCKET_TS, github_issue_number=51)
        regular = _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=52)
        result = compute_period_aggregates([pdd, regular], _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        # Only the regular record's issue number counts
        assert blended["count_issues_worked"] == 1

    def test_pdd_measurements_not_in_count_invocations(self):
        # Feature scenario: invocation count reflects only regular step records
        pdd = self._pdd_record(_IN_BUCKET_TS)
        r1 = _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1)
        r2 = _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, github_issue_number=2)
        result = compute_period_aggregates([pdd, r1, r2], _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["count_invocations"] == 2

    def test_pdd_measurements_per_agent_row_absent(self):
        # pdd-measurements agent should not appear as a per-agent row
        pdd = self._pdd_record(_IN_BUCKET_TS)
        regular = _raw_record("03_execute/coder", _IN_BUCKET_TS)
        result = compute_period_aggregates([pdd, regular], _NOW)
        per_agent_ids = {r["agent_id"] for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID}
        assert "01_product_docs/pdd-measurements" not in per_agent_ids

    def test_pdd_measurements_excluded_alongside_aggregator_rows(self):
        # Feature scenario: aggregator row (issue 50) and pdd_measurements (issue 51)
        # -> count_issues_worked is 0
        agg_row_in_records = {
            "timestamp_start": _IN_BUCKET_TS,
            "timestamp_end": _IN_BUCKET_TS,
            "agent_id": METRICS_AGGREGATOR_ID,
            "period": "week",
            "github_issue_number": 50,
            "cycle_id": "agg",
        }
        pdd = self._pdd_record(_IN_BUCKET_TS, github_issue_number=51)
        # The aggregate row is filtered by _is_aggregate; pdd by record_type check.
        # Neither should appear in bucket_records.
        result = compute_period_aggregates([agg_row_in_records, pdd], _NOW)
        # No step records -> no bucket (GitHub issues not provided)
        assert result == []


class TestBlendedRecordLifecycleFields:
    """Lifecycle fields on the blended record (issue #816)."""

    def test_count_issues_worked_present(self):
        records = [_raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1)]
        start, end = week_bucket(_NOW)
        blended = compute_blended_record(records, start, end, "week")
        assert "count_issues_worked" in blended
        assert blended["count_issues_worked"] == 1

    def test_count_issues_worked_deduplicates(self):
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/pr-reviewer", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=2),
        ]
        start, end = week_bucket(_NOW)
        blended = compute_blended_record(records, start, end, "week")
        assert blended["count_issues_worked"] == 2

    def test_lifecycle_counts_absent_without_github_issues(self):
        records = [_raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1)]
        start, end = week_bucket(_NOW)
        blended = compute_blended_record(records, start, end, "week")
        assert "count_issues_created" not in blended
        assert "count_issues_complete" not in blended
        assert "count_issues_cancelled" not in blended
        assert "count_issues_open" not in blended

    def test_lifecycle_counts_present_with_github_issues(self):
        records = [_raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1)]
        start, end = week_bucket(_NOW)
        lc = {
            "count_issues_created": 3,
            "count_issues_complete": 1,
            "count_issues_cancelled": 0,
            "count_issues_open": 10,
        }
        blended = compute_blended_record(records, start, end, "week", lifecycle_counts=lc)
        assert blended["count_issues_created"] == 3
        assert blended["count_issues_complete"] == 1
        assert blended["count_issues_cancelled"] == 0
        assert blended["count_issues_open"] == 10

    def test_count_issues_worked_zero_on_empty_bucket(self):
        start, end = week_bucket(_NOW)
        blended = compute_blended_record([], start, end, "week")
        assert blended["count_issues_worked"] == 0


class TestGitHubOnlyBuckets:
    """Bucket with GitHub activity but no step records gets a counts-only blended row
    (issue #816).

    Traceability to feature scenario:
      Bucket with GitHub activity but no step records gets a counts-only blended row
    """

    def test_github_activity_no_step_records_produces_blended_row(self):
        # Two GitHub issues created in the bucket; no step records.
        issues = [
            _gh_issue(1, _IN_BUCKET_TS),
            _gh_issue(2, _IN_BUCKET_TS),
        ]
        result = compute_period_aggregates([], _NOW, github_issues=issues)
        assert result, "expected a blended row for the GitHub-active bucket"
        blended = next((r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID), None)
        assert blended is not None
        assert blended["count_issues_created"] == 2
        assert blended["count_issues_worked"] == 0
        assert blended["count_invocations"] == 0

    def test_github_only_bucket_no_per_agent_rows(self):
        issues = [_gh_issue(1, _IN_BUCKET_TS)]
        result = compute_period_aggregates([], _NOW, github_issues=issues)
        per_agent = [r for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID]
        assert per_agent == []

    def test_github_only_bucket_count_issues_worked_zero(self):
        issues = [_gh_issue(1, _IN_BUCKET_TS)]
        result = compute_period_aggregates([], _NOW, github_issues=issues)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["count_issues_worked"] == 0

    def test_no_github_activity_no_step_records_no_row(self):
        # Issues all outside the bucket: no GitHub activity, no step records -> no row
        issues = [_gh_issue(1, "2024-01-01T00:00:00Z",
                            closed_at="2024-01-02T00:00:00Z", state_reason="completed")]
        result = compute_period_aggregates([], _NOW, github_issues=issues)
        # count_issues_open would be 0 (closed before bucket), all counts 0 -> no activity
        assert result == []

    def test_empty_github_issues_no_row_when_no_step_records(self):
        result = compute_period_aggregates([], _NOW, github_issues=[])
        assert result == []


class TestGitHubFailureFallback:
    """When GitHub query fails, count_issues_worked is still written and
    GitHub-sourced counts are absent (issue #816).

    Traceability to feature scenario:
      GitHub failure leaves count_issues_worked unaffected and existing rows unchanged
    """

    def test_count_issues_worked_present_without_lifecycle_counts(self):
        # Simulate GitHub failure: compute_period_aggregates called with github_issues=None
        records = [
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=1),
            _raw_record("03_execute/coder", _IN_BUCKET_TS, github_issue_number=2),
        ]
        result = compute_period_aggregates(records, _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["count_issues_worked"] == 2
        assert "count_issues_created" not in blended
        assert "count_issues_complete" not in blended
        assert "count_issues_cancelled" not in blended
        assert "count_issues_open" not in blended

    def test_invocation_metrics_present_without_lifecycle_counts(self):
        records = [_raw_record("03_execute/coder", _IN_BUCKET_TS)]
        result = compute_period_aggregates(records, _NOW)
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["count_invocations"] == 1
        assert blended["sum_cost_usd"] == 1.0


class TestFetchGitHubIssuesPullRequestExclusion:
    """fetch_github_issues excludes pull requests (issue #816).

    Traceability to feature scenario:
      Pull requests excluded from all lifecycle counts
    """

    def test_pull_requests_excluded(self):
        import json as _json

        fake_output = "\n".join([
            _json.dumps(_gh_issue(1, _IN_BUCKET_TS)),
            _json.dumps(_gh_issue(2, _IN_BUCKET_TS)),
            _json.dumps(_gh_pr(10, _IN_BUCKET_TS)),
        ])
        completed = subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout=fake_output, stderr="",
        )
        with patch("metrics_aggregator.subprocess.run", return_value=completed):
            issues = fetch_github_issues("owner/repo")
        assert len(issues) == 2
        assert all("pull_request" not in i for i in issues)

    def test_github_query_failure_raises(self):
        completed = subprocess.CompletedProcess(
            args=["gh"], returncode=1, stdout="", stderr="auth failure",
        )
        with patch("metrics_aggregator.subprocess.run", return_value=completed):
            with pytest.raises(RuntimeError, match="GitHub issues query failed"):
                fetch_github_issues("owner/repo")

    def test_github_queried_once_per_run(self):
        # Feature scenario: GitHub queried exactly once per aggregation run --
        # the caller fetches once and passes the list to compute_period_aggregates.
        # Verify fetch_github_issues makes exactly one subprocess call.
        import json as _json

        fake_output = _json.dumps(_gh_issue(1, _IN_BUCKET_TS))
        completed = subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout=fake_output, stderr="",
        )
        with patch("metrics_aggregator.subprocess.run", return_value=completed) as mock_run:
            fetch_github_issues("owner/repo")
        assert mock_run.call_count == 1


class TestLifecycleMetricsDictionarySchema:
    """Every lifecycle_metrics entry has unit='issues' and descriptions containing
    'issues' (issue #816 acceptance criterion).
    """

    @pytest.fixture
    def schema(self):
        import json as _json
        schema_path = os.path.join(
            os.path.dirname(__file__), "..", "pipeline", "schemas", "metrics.schema.json"
        )
        with open(schema_path) as fh:
            return _json.load(fh)

    def test_lifecycle_metrics_section_exists(self, schema):
        assert "lifecycle_metrics" in schema

    def test_all_five_metrics_present(self, schema):
        section = schema["lifecycle_metrics"]
        for name in (
            "count_issues_created",
            "count_issues_complete",
            "count_issues_cancelled",
            "count_issues_open",
            "count_issues_worked",
        ):
            assert name in section, f"lifecycle_metrics missing {name!r}"

    def test_all_entries_have_unit_issues(self, schema):
        section = schema["lifecycle_metrics"]
        for name, entry in section.items():
            if name.startswith("$"):
                continue
            assert entry.get("unit") == "issues", (
                f"lifecycle_metrics.{name} has unit={entry.get('unit')!r}, expected 'issues'"
            )

    def test_all_entries_have_description_containing_issues(self, schema):
        section = schema["lifecycle_metrics"]
        for name, entry in section.items():
            if name.startswith("$"):
                continue
            assert "issues" in entry.get("description", "").lower(), (
                f"lifecycle_metrics.{name} description does not contain 'issues'"
            )
            assert "issues" in entry.get("business_description", "").lower(), (
                f"lifecycle_metrics.{name} business_description does not contain 'issues'"
            )

    def test_lifecycle_metrics_not_in_derived_metrics(self, schema):
        derived = schema.get("derived_metrics", {})
        for name in (
            "count_issues_created",
            "count_issues_complete",
            "count_issues_cancelled",
            "count_issues_open",
            "count_issues_worked",
        ):
            assert name not in derived, (
                f"{name!r} must not appear in derived_metrics (report loads that section)"
            )


# ---------------------------------------------------------------------------
# Tests for compute_latest_bucket_records (issue #817)
# ---------------------------------------------------------------------------

class TestComputeLatestBucketRecords:
    """compute_latest_bucket_records always returns the latest complete bucket,
    even when already_aggregated() would return True (for idempotent replace)."""

    def test_returns_rows_even_when_already_aggregated(self):
        """When the latest bucket already has aggregate rows, still returns new rows."""
        in_rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        existing_agg = {
            "agent_id": METRICS_AGGREGATOR_ID, "period": "week",
            "timestamp_start": _BUCKET_START, "timestamp_end": _BUCKET_END,
        }
        all_records = [in_rec, existing_agg]
        result = compute_latest_bucket_records(all_records, _NOW)
        # Must still return rows (not empty) because it ignores already_aggregated.
        assert result, "expected rows from compute_latest_bucket_records even when already aggregated"
        blended = next(r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID)
        assert blended["timestamp_start"] == _BUCKET_START

    def test_returns_empty_when_no_data(self):
        """No step records and no github_issues -> empty result."""
        result = compute_latest_bucket_records([], _NOW)
        assert result == []

    def test_returns_single_latest_bucket(self):
        """Returns rows for the latest complete bucket only (not a backward walk)."""
        # Two distinct buckets: latest (week of Sep 28) and earlier (week of Sep 21).
        in_rec_latest = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        in_rec_older = _raw_record(
            "01_product_docs/prd-writer",
            "2026-09-22T12:00:00Z",
            github_issue_number=2,
        )
        result = compute_latest_bucket_records([in_rec_latest, in_rec_older], _NOW)
        # Only the latest bucket (Sep 28) should appear.
        agent_ids = {r["agent_id"] for r in result if r["agent_id"] != METRICS_AGGREGATOR_ID}
        assert "01_product_docs/issue-classifier" in agent_ids
        # The older bucket agent should NOT appear (different bucket).
        assert "01_product_docs/prd-writer" not in agent_ids


# ---------------------------------------------------------------------------
# Tests for _buckets_in_range and compute_range_aggregates (issue #817)
# ---------------------------------------------------------------------------

_RANGE_NOW = _utc("2026-10-10T00:00:00Z")


class TestBucketsInRangeWalkLimit:
    """Review finding on #817: a range wider than the walk limit must fail loudly
    instead of silently returning only the first `limit` buckets."""

    _FAR_NOW = _utc("2030-01-01T00:00:00Z")

    def test_range_wider_than_the_week_limit_raises(self):
        from_date = _utc("2024-01-01T00:00:00Z")     # a Monday
        to_date = _utc("2026-01-04T23:59:59Z")        # about 105 weeks later
        with pytest.raises(ValueError, match="more than 52 week buckets"):
            _buckets_in_range(from_date, to_date, "week", now=self._FAR_NOW)

    def test_range_of_exactly_the_week_limit_is_allowed(self):
        from_date = _utc("2024-01-01T00:00:00Z")     # a Monday
        to_date = _utc("2024-12-29T23:59:59Z")        # Sunday ending week 52
        buckets = _buckets_in_range(from_date, to_date, "week", now=self._FAR_NOW)
        assert len(buckets) == _WALK_LIMITS["week"]

    def test_range_wider_than_the_day_limit_raises(self):
        from_date = _utc("2024-01-01T00:00:00Z")
        to_date = _utc("2025-06-30T23:59:59Z")        # about 546 days
        with pytest.raises(ValueError, match="more than 366 day buckets"):
            _buckets_in_range(from_date, to_date, "day", now=self._FAR_NOW)

    def test_cli_exits_nonzero_with_a_clear_message(self):
        import subprocess, sys as _sys
        script = os.path.join(os.path.dirname(__file__), "..", "pipeline", "metrics_aggregator.py")
        res = subprocess.run(
            [_sys.executable, "-I", script, "--period", "week",
             "--from", "2024-01-01", "--to", "2026-01-04",
             "--now", "2030-01-01T00:00:00Z", "--list-buckets"],
            capture_output=True, text=True,
        )
        assert res.returncode != 0
        assert "more than 52 week buckets" in res.stderr


class TestBucketsInRange:
    def test_single_week_in_range(self):
        """Range covering one full week returns exactly one bucket."""
        from_date = _utc("2026-09-28T00:00:00Z")
        to_date = _utc("2026-10-04T23:59:59Z")
        buckets = _buckets_in_range(from_date, to_date, "week", now=_RANGE_NOW)
        assert len(buckets) == 1
        start, end = buckets[0]
        assert start == _utc("2026-09-28T00:00:00Z")

    def test_two_weeks_in_range(self):
        """Range spanning two weeks returns two buckets, oldest first."""
        from_date = _utc("2026-09-14T00:00:00Z")
        to_date = _utc("2026-09-27T23:59:59Z")
        buckets = _buckets_in_range(from_date, to_date, "week", now=_RANGE_NOW)
        assert len(buckets) == 2
        assert buckets[0][0] == _utc("2026-09-14T00:00:00Z")
        assert buckets[1][0] == _utc("2026-09-21T00:00:00Z")

    def test_range_mid_week_boundaries(self):
        """from/to don't have to align with week boundaries; partial overlaps included."""
        from_date = _utc("2026-09-15T00:00:00Z")
        to_date = _utc("2026-09-22T00:00:00Z")
        buckets = _buckets_in_range(from_date, to_date, "week", now=_RANGE_NOW)
        starts = [b[0] for b in buckets]
        # Sep 14-20 overlaps from Sep 15.
        assert _utc("2026-09-14T00:00:00Z") in starts
        # Sep 21-27 overlaps to Sep 22.
        assert _utc("2026-09-21T00:00:00Z") in starts

    def test_incomplete_bucket_excluded(self):
        """A bucket whose end is after `now` is excluded from the range."""
        from_date = _utc("2026-09-28T00:00:00Z")
        to_date = _utc("2026-10-20T00:00:00Z")
        now = _utc("2026-10-06T00:00:00Z")
        buckets = _buckets_in_range(from_date, to_date, "week", now=now)
        # Week Sep 28-Oct 4 is complete; week Oct 5-11 is incomplete.
        starts = [b[0] for b in buckets]
        assert _utc("2026-09-28T00:00:00Z") in starts
        assert _utc("2026-10-05T00:00:00Z") not in starts


class TestComputeRangeAggregates:
    def test_range_includes_already_aggregated_buckets(self):
        """compute_range_aggregates does not stop at already-aggregated buckets."""
        in_rec = _raw_record("01_product_docs/issue-classifier", _IN_BUCKET_TS)
        existing_agg = {
            "agent_id": METRICS_AGGREGATOR_ID, "period": "week",
            "timestamp_start": _BUCKET_START, "timestamp_end": _BUCKET_END,
        }
        from_date = _utc(_BUCKET_START)
        to_date = _utc(_BUCKET_END)
        result = compute_range_aggregates(
            [in_rec, existing_agg], from_date, to_date, period="week", now=_RANGE_NOW,
        )
        assert result, "expected rows even when bucket is already aggregated"

    def test_range_blended_rows_carry_count_fields(self):
        """Gherkin R1: every blended row from a range run has the GitHub counts."""
        b1_ts = "2026-09-15T12:00:00Z"
        b2_ts = "2026-09-22T12:00:00Z"
        records = [
            _raw_record("03_execute/coder", b1_ts, github_issue_number=1),
            _raw_record("03_execute/coder", b2_ts, github_issue_number=2),
        ]
        issues = [
            # #1 opened in week 1, completed in week 2.
            _gh_issue(1, "2026-09-15T09:00:00Z", "2026-09-23T09:00:00Z", "completed"),
            # #2 opened in week 1 and still open.
            _gh_issue(2, "2026-09-16T09:00:00Z"),
        ]
        from_date = _utc("2026-09-14T00:00:00Z")
        to_date = _utc("2026-09-27T23:59:59Z")
        result = compute_range_aggregates(
            records, from_date, to_date, period="week",
            github_issues=issues, now=_RANGE_NOW,
        )
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 2
        for row in blended:
            for field in ("count_issues_created", "count_issues_complete",
                          "count_issues_cancelled", "count_issues_open"):
                assert field in row, (field, row)
        week1, week2 = blended
        assert (week1["count_issues_created"], week1["count_issues_complete"],
                week1["count_issues_cancelled"], week1["count_issues_open"]) == (2, 0, 0, 2)
        assert (week2["count_issues_created"], week2["count_issues_complete"],
                week2["count_issues_cancelled"], week2["count_issues_open"]) == (0, 1, 0, 1)

    def test_range_empty_bucket_produces_no_rows(self):
        """A bucket in range with no data produces no rows (old rows must be removed by caller)."""
        from_date = _utc(_BUCKET_START)
        to_date = _utc(_BUCKET_END)
        result = compute_range_aggregates([], from_date, to_date, period="week", now=_RANGE_NOW)
        assert result == []

    def test_range_two_buckets_oldest_first(self):
        """Records are returned oldest-first across two buckets."""
        b1_ts = "2026-09-15T12:00:00Z"
        b2_ts = "2026-09-22T12:00:00Z"
        records = [
            _raw_record("03_execute/coder", b1_ts, github_issue_number=1),
            _raw_record("03_execute/coder", b2_ts, github_issue_number=2),
        ]
        from_date = _utc("2026-09-14T00:00:00Z")
        to_date = _utc("2026-09-27T23:59:59Z")
        result = compute_range_aggregates(records, from_date, to_date, period="week", now=_RANGE_NOW)
        blended = [r for r in result if r["agent_id"] == METRICS_AGGREGATOR_ID]
        assert len(blended) == 2
        assert blended[0]["timestamp_start"] < blended[1]["timestamp_start"]


# ---------------------------------------------------------------------------
# Reconciliation test: open-bucket-end identity (issue #818)
# ---------------------------------------------------------------------------

class TestOpenBucketEndIdentity:
    """Reconciliation test: open_end(t) = open_end(t-1) + created(t) - complete(t) - cancelled(t)
    for consecutive buckets with no reopened issues (issue #818).

    Traceability to Gherkin scenario R2 in
    docs/features/lifecycle-count-metrics-backfill-validation-and-reconciliation-test.md.
    """

    def test_identity_holds_across_consecutive_buckets(self):
        # Two consecutive weekly buckets.
        # Bucket t-1: Sep 21 - Sep 27 2026
        # Bucket t:   Sep 28 - Oct 04 2026
        t_minus_1_start = _utc("2026-09-21T00:00:00Z")
        t_minus_1_end   = _utc("2026-09-27T23:59:59Z")
        t_start         = _utc("2026-09-28T00:00:00Z")
        t_end           = _utc("2026-10-04T23:59:59Z")

        # issue 1: created before t-1, never closed -> open in both buckets
        # issue 2: created in t-1, never closed -> open in both buckets
        # issue 3: created in t-1, completed in t-1 -> open in neither
        # issue 4: created in t, never closed -> open in t only
        # issue 5: created in t, cancelled in t -> open in neither
        issues = [
            _gh_issue(1, "2026-09-01T00:00:00Z"),
            _gh_issue(2, "2026-09-24T12:00:00Z"),
            _gh_issue(3, "2026-09-22T00:00:00Z",
                      closed_at="2026-09-25T00:00:00Z", state_reason="completed"),
            _gh_issue(4, "2026-10-01T00:00:00Z"),
            _gh_issue(5, "2026-10-02T00:00:00Z",
                      closed_at="2026-10-03T00:00:00Z", state_reason="not_planned"),
        ]

        counts_tm1 = compute_lifecycle_counts(issues, t_minus_1_start, t_minus_1_end)
        counts_t   = compute_lifecycle_counts(issues, t_start, t_end)

        # Verify the identity: open_end(t) = open_end(t-1) + created(t) - complete(t) - cancelled(t)
        expected = (
            counts_tm1["count_issues_open"]
            + counts_t["count_issues_created"]
            - counts_t["count_issues_complete"]
            - counts_t["count_issues_cancelled"]
        )
        assert counts_t["count_issues_open"] == expected

    def test_identity_holds_with_multiple_consecutive_buckets(self):
        # Three consecutive weekly buckets; identity must hold at each step.
        buckets = [
            (_utc("2026-09-14T00:00:00Z"), _utc("2026-09-20T23:59:59Z")),
            (_utc("2026-09-21T00:00:00Z"), _utc("2026-09-27T23:59:59Z")),
            (_utc("2026-09-28T00:00:00Z"), _utc("2026-10-04T23:59:59Z")),
        ]
        # issue A: pre-existing, open throughout
        # issue B: created in bucket 0, completed in bucket 1
        # issue C: created in bucket 1, open
        # issue D: created in bucket 2, cancelled in bucket 2
        issues = [
            _gh_issue(100, "2026-09-01T00:00:00Z"),
            _gh_issue(101, "2026-09-15T00:00:00Z",
                      closed_at="2026-09-23T00:00:00Z", state_reason="completed"),
            _gh_issue(102, "2026-09-22T00:00:00Z"),
            _gh_issue(103, "2026-09-29T00:00:00Z",
                      closed_at="2026-10-02T00:00:00Z", state_reason="not_planned"),
        ]

        all_counts = [
            compute_lifecycle_counts(issues, s, e) for s, e in buckets
        ]
        for i in range(1, len(all_counts)):
            prev = all_counts[i - 1]
            curr = all_counts[i]
            expected = (
                prev["count_issues_open"]
                + curr["count_issues_created"]
                - curr["count_issues_complete"]
                - curr["count_issues_cancelled"]
            )
            assert curr["count_issues_open"] == expected, (
                f"identity failed at bucket {i}: "
                f"open={curr['count_issues_open']} expected={expected}"
            )


# ---------------------------------------------------------------------------
# Opt-in live check: count_issues_open matches direct GitHub query (issue #818)
# ---------------------------------------------------------------------------

class TestLiveCheckCountIssuesOpen:
    """Opt-in live check: count_issues_open from the aggregator matches a direct
    GitHub API query of open issues (pull requests excluded).

    Runs only when AI_AGILE_LIVE_CHECK=1 and REPO and a GitHub token are set.
    Skipped (not failed) otherwise, so the default test suite and CI never call GitHub.

    Traceability to Gherkin scenarios R3 and "Live check is skipped not failed when
    opt-in flag is absent" in
    docs/features/lifecycle-count-metrics-backfill-validation-and-reconciliation-test.md.
    """

    @staticmethod
    def _live_check_available():
        return (
            os.environ.get("AI_AGILE_LIVE_CHECK") == "1"
            and bool(os.environ.get("REPO"))
            and bool(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
        )

    def test_live_check_skipped_when_opt_in_flag_absent(self, monkeypatch):
        """Scenario: the live check is unavailable (so it skips, not fails) unless
        AI_AGILE_LIVE_CHECK=1 and REPO and a token are all set."""
        monkeypatch.setenv("REPO", "owner/repo")
        monkeypatch.setenv("GH_TOKEN", "token")
        monkeypatch.delenv("AI_AGILE_LIVE_CHECK", raising=False)
        assert self._live_check_available() is False
        monkeypatch.setenv("AI_AGILE_LIVE_CHECK", "1")
        assert self._live_check_available() is True
        monkeypatch.delenv("REPO")
        assert self._live_check_available() is False

    def test_count_issues_open_matches_direct_github_query(self):
        """Scenario R3: count_issues_open from the aggregator matches a direct GitHub query."""
        if not self._live_check_available():
            pytest.skip(
                "set AI_AGILE_LIVE_CHECK=1, REPO, and GH_TOKEN/GITHUB_TOKEN to run"
            )
        repo = os.environ["REPO"]
        now = datetime.now(timezone.utc)
        # A bucket spanning from epoch to now captures all currently open issues.
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

        issues = fetch_github_issues(repo)
        counts = compute_lifecycle_counts(issues, epoch, now)

        # Direct count via gh CLI, same exclusions as fetch_github_issues.
        env = _gh_env()
        direct_result = subprocess.run(
            ["gh", "api", "--method", "GET",
             f"repos/{repo}/issues?state=open&per_page=100",
             "--paginate", "--jq", ".[]"],
            capture_output=True, text=True, env=env,
        )
        assert direct_result.returncode == 0, (
            f"gh api failed: {direct_result.stderr.strip()}"
        )
        direct_count = 0
        for line in direct_result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and "pull_request" not in item:
                direct_count += 1

        assert counts["count_issues_open"] == direct_count, (
            f"count_issues_open={counts['count_issues_open']} but "
            f"direct GitHub query returned {direct_count} open issues"
        )
