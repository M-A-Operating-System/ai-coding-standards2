"""Tests for pipeline/testing_process_metrics.py (issue #1023).

Realises the Gherkin scenarios in the issue body:

  @id:bug-report-where-found-field-required
  Scenario: Bug report form has a required where-found field
    -> TestBugReportTemplate.test_where_found_field_is_required

  @id:bug-report-root-cause-class-field-required
  Scenario: Bug report form has a required root-cause class field
    -> TestBugReportTemplate.test_root_cause_class_field_is_required

  @id:metrics-script-reports-all-process-measures
  Scenario: Metrics script outputs all required process and vocabulary measures
    -> TestAllMeasuresPresent

  @id:baselines-recorded-after-metrics-run
  Scenario: Baseline values are recorded after the metrics script runs
    -> TestBaselineRecording
"""

import json
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

from testing_process_metrics import (
    ROOT_CAUSE_CLASSES,
    WHERE_FOUND_OPTIONS,
    _extract_dropdown_value,
    _load_all_catalogue_entries,
    _oldest_pending_age_days,
    collect_bug_metrics,
    collect_catalogue_metrics,
    collect_scenario_metrics,
    compute_all_metrics,
    load_baselines,
    record_baselines,
)


# ---------------------------------------------------------------------------
# Bug report template checks (@id:bug-report-where-found-field-required,
# @id:bug-report-root-cause-class-field-required)
# ---------------------------------------------------------------------------

class TestBugReportTemplate:
    _template_path = REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"

    def _load_template(self):
        with open(self._template_path, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def test_template_file_exists(self):
        assert self._template_path.exists()

    def test_where_found_field_is_required(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        assert "where-found" in fields, "where-found field must be present"
        wf = fields["where-found"]
        assert wf.get("validations", {}).get("required") is True, (
            "where-found must be required"
        )

    def test_where_found_field_is_dropdown(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        wf = fields["where-found"]
        assert wf.get("type") == "dropdown"

    def test_where_found_options_match_design(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        options = fields["where-found"]["attributes"]["options"]
        for expected in WHERE_FOUND_OPTIONS:
            assert expected in options, f"where-found option missing: {expected!r}"

    def test_root_cause_class_field_is_required(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        assert "root-cause-class" in fields, "root-cause-class field must be present"
        rc = fields["root-cause-class"]
        assert rc.get("validations", {}).get("required") is True, (
            "root-cause-class must be required"
        )

    def test_root_cause_class_field_is_dropdown(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        rc = fields["root-cause-class"]
        assert rc.get("type") == "dropdown"

    def test_root_cause_class_options_match_design(self):
        tmpl = self._load_template()
        fields = {f["id"]: f for f in tmpl["body"] if "id" in f}
        options = fields["root-cause-class"]["attributes"]["options"]
        for expected in ROOT_CAUSE_CLASSES:
            assert expected in options, (
                f"root-cause-class option missing: {expected!r}"
            )


# ---------------------------------------------------------------------------
# Scenario metrics
# ---------------------------------------------------------------------------

class TestScenarioMetrics:
    def _write_feature(self, features_dir: Path, cap: str, name: str, content: str) -> Path:
        d = features_dir / cap
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{name}.feature"
        p.write_text(textwrap.dedent(content), encoding="utf-8")
        return p

    def test_empty_features_dir_returns_zero_counts(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = collect_scenario_metrics(features_dir)
        assert result["total_scenarios"] == 0
        assert result["pending_count"] == 0
        assert result["scenarios_realised_share"] is None

    def test_missing_features_dir_returns_zero_counts(self, tmp_path):
        features_dir = tmp_path / "nonexistent"
        result = collect_scenario_metrics(features_dir)
        assert result["total_scenarios"] == 0
        assert result["pending_count"] == 0

    def test_non_pending_scenarios_counted_as_realised(self, tmp_path):
        features_dir = tmp_path / "features"
        self._write_feature(features_dir, "cap", "feat", """
            Feature: Example
              @id:scenario-one
              Scenario: First
                Given a thing
                When something happens
                Then the result is correct
        """)
        result = collect_scenario_metrics(features_dir)
        assert result["total_scenarios"] == 1
        assert result["pending_count"] == 0
        assert result["realised_count"] == 1
        assert result["scenarios_realised_share"] == 1.0

    def test_pending_scenario_reduces_realised_share(self, tmp_path):
        features_dir = tmp_path / "features"
        self._write_feature(features_dir, "cap", "feat", """
            Feature: Example
              @pending
              @id:scenario-one
              Scenario: First
                Given a thing
                When something happens
                Then the result is correct

              @id:scenario-two
              Scenario: Second
                Given another thing
                When it happens
                Then it works
        """)
        result = collect_scenario_metrics(features_dir)
        assert result["total_scenarios"] == 2
        assert result["pending_count"] == 1
        assert result["realised_count"] == 1
        assert result["scenarios_realised_share"] == 0.5

    def test_all_pending_gives_zero_realised_share(self, tmp_path):
        features_dir = tmp_path / "features"
        self._write_feature(features_dir, "cap", "feat", """
            Feature: Example
              @pending
              @id:scenario-one
              Scenario: First
                Given a thing
                When something happens
                Then the result is correct
        """)
        result = collect_scenario_metrics(features_dir)
        assert result["scenarios_realised_share"] == 0.0


# ---------------------------------------------------------------------------
# Catalogue metrics
# ---------------------------------------------------------------------------

class TestCatalogueMetrics:
    def _write_catalogue(self, features_dir: Path, kind: str, entries: list, cap: str = None) -> Path:
        if cap:
            d = features_dir / cap / "_steps"
        else:
            d = features_dir / "_steps"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{kind}.yaml"
        with open(p, "w", encoding="utf-8") as f:
            yaml.dump(entries, f)
        return p

    def test_empty_catalogue_returns_zero_counts(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = collect_catalogue_metrics(features_dir)
        assert result["total_entries"] == 0
        assert result["code_backed_entries"] == 0
        assert result["code_backed_share"] is None

    def test_phrase_count_per_kind(self, tmp_path):
        features_dir = tmp_path / "features"
        self._write_catalogue(features_dir, "http", [
            {
                "phrase": "the response status is {status}",
                "role": "observation",
                "kind": "http",
                "parameters": {"status": "integer"},
                "oracle": {"observable": "response.status", "compare": "equals", "expected": "{status}"},
                "description": "HTTP status equals expected.",
            },
            {
                "phrase": "the response body contains {text}",
                "role": "observation",
                "kind": "http",
                "parameters": {"text": "string"},
                "oracle": {"observable": "response.body", "compare": "contains", "expected": "{text}"},
                "description": "Response body contains text.",
            },
        ])
        self._write_catalogue(features_dir, "file", [
            {
                "phrase": "the file {path} exists",
                "role": "observation",
                "kind": "file",
                "parameters": {"path": "string"},
                "oracle": {"observable": "file", "compare": "exists", "expected": "{path}"},
                "description": "File exists.",
            },
        ])
        result = collect_catalogue_metrics(features_dir)
        assert result["total_entries"] == 3
        assert result["phrases_per_kind"]["http"] == 2
        assert result["phrases_per_kind"]["file"] == 1

    def test_code_backed_share_computed_correctly(self, tmp_path):
        features_dir = tmp_path / "features"
        self._write_catalogue(features_dir, "misc", [
            {
                "phrase": "the system is healthy",
                "role": "observation",
                "kind": "process",
                "oracle": {"observable": "exit_code", "compare": "equals", "expected": "0"},
                "description": "System is healthy.",
                "code_backed": {"function": "check_health", "reason": "no executor kind"},
            },
            {
                "phrase": "the service responds",
                "role": "observation",
                "kind": "http",
                "oracle": {"observable": "response.status", "compare": "equals", "expected": "200"},
                "description": "Service responds.",
            },
        ])
        result = collect_catalogue_metrics(features_dir)
        assert result["total_entries"] == 2
        assert result["code_backed_entries"] == 1
        assert result["code_backed_share"] == 0.5


# ---------------------------------------------------------------------------
# Bug metrics
# ---------------------------------------------------------------------------

class TestBugMetrics:
    def _make_issue(self, closed_at: str, where_found: str, root_cause: str) -> dict:
        body = (
            f"### Where found\n\n{where_found}\n\n"
            f"### Root-cause class\n\n{root_cause}\n"
        )
        return {
            "number": 1,
            "state": "closed",
            "closed_at": closed_at,
            "body": body,
            "labels": [{"name": "classification: bug"}],
        }

    def test_github_failure_returns_error(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=1,
            stdout="",
            stderr="auth failed",
        )))
        result = collect_bug_metrics("owner/repo")
        assert result["_error"] is not None
        assert result["total_bugs_in_window"] == 0

    def test_bug_counted_in_correct_where_found_bucket(self, monkeypatch):
        from datetime import datetime, timezone, timedelta
        recent = (datetime.now(timezone.utc) - timedelta(days=3)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        issue = self._make_issue(recent, "development", "test gap")
        lines = json.dumps(issue)
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=0,
            stdout=lines,
            stderr="",
        )))
        result = collect_bug_metrics("owner/repo", weeks=4)
        assert result["total_bugs_in_window"] == 1
        assert result["bugs_per_week_by_where_found"]["development"] > 0

    def test_bug_counted_in_correct_root_cause_bucket(self, monkeypatch):
        from datetime import datetime, timezone, timedelta
        recent = (datetime.now(timezone.utc) - timedelta(days=3)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        issue = self._make_issue(recent, "review", "mode parity")
        lines = json.dumps(issue)
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=0,
            stdout=lines,
            stderr="",
        )))
        result = collect_bug_metrics("owner/repo", weeks=4)
        assert result["bugs_per_week_by_root_cause_class"]["mode parity"] > 0

    def test_old_bug_outside_window_excluded(self, monkeypatch):
        from datetime import datetime, timezone, timedelta
        old = (datetime.now(timezone.utc) - timedelta(weeks=10)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        issue = self._make_issue(old, "development", "test gap")
        lines = json.dumps(issue)
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=0,
            stdout=lines,
            stderr="",
        )))
        result = collect_bug_metrics("owner/repo", weeks=4)
        assert result["total_bugs_in_window"] == 0

    def test_all_where_found_options_present_in_output(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=0,
            stdout="",
            stderr="",
        )))
        result = collect_bug_metrics("owner/repo")
        for option in WHERE_FOUND_OPTIONS:
            assert option in result["bugs_per_week_by_where_found"]

    def test_all_root_cause_options_present_in_output(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", MagicMock(return_value=MagicMock(
            returncode=0,
            stdout="",
            stderr="",
        )))
        result = collect_bug_metrics("owner/repo")
        for option in ROOT_CAUSE_CLASSES:
            assert option in result["bugs_per_week_by_root_cause_class"]


# ---------------------------------------------------------------------------
# All measures present (@id:metrics-script-reports-all-process-measures)
# ---------------------------------------------------------------------------

class TestAllMeasuresPresent:
    def test_compute_all_metrics_contains_scenarios_realised_share(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "scenarios_realised_share" in result

    def test_compute_all_metrics_contains_drift_count(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "drift_count" in result

    def test_compute_all_metrics_contains_pending_count(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "pending_count" in result

    def test_compute_all_metrics_contains_oldest_pending_age(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "oldest_pending_age_days" in result

    def test_compute_all_metrics_contains_bugs_per_week_by_where_found(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "bugs_per_week_by_where_found" in result

    def test_compute_all_metrics_contains_bugs_per_week_by_root_cause_class(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "bugs_per_week_by_root_cause_class" in result

    def test_compute_all_metrics_contains_steps_matched_share(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "steps_matched_share" in result

    def test_compute_all_metrics_contains_phrases_per_kind(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "phrases_per_kind" in result

    def test_compute_all_metrics_contains_code_backed_share(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "code_backed_share" in result

    def test_compute_all_metrics_contains_executor_mutation_score(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert "executor_mutation_score" in result

    def test_executor_mutation_score_is_null(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        result = compute_all_metrics(features_dir)
        assert result["executor_mutation_score"] is None


# ---------------------------------------------------------------------------
# Baseline recording (@id:baselines-recorded-after-metrics-run)
# ---------------------------------------------------------------------------

class TestBaselineRecording:
    def test_load_baselines_returns_none_when_file_missing(self, tmp_path):
        result = load_baselines(tmp_path / "nonexistent.json")
        assert result is None

    def test_record_baselines_writes_json_file(self, tmp_path):
        baselines_path = tmp_path / "baselines.json"
        metrics = {
            "scenarios_realised_share": 0.9,
            "pending_count": 2,
        }
        record_baselines(baselines_path, metrics)
        assert baselines_path.exists()
        data = json.loads(baselines_path.read_text())
        assert "recorded_at" in data
        assert data["measures"]["scenarios_realised_share"] == 0.9

    def test_load_baselines_reads_written_file(self, tmp_path):
        baselines_path = tmp_path / "baselines.json"
        metrics = {"drift_count": 3, "pending_count": 1}
        record_baselines(baselines_path, metrics)
        loaded = load_baselines(baselines_path)
        assert loaded is not None
        assert loaded["measures"]["drift_count"] == 3

    def test_baselines_contain_all_required_measures(self, tmp_path):
        features_dir = tmp_path / "features"
        features_dir.mkdir()
        metrics = compute_all_metrics(features_dir)
        baselines_path = tmp_path / "baselines.json"
        record_baselines(baselines_path, metrics)
        loaded = load_baselines(baselines_path)
        required_keys = [
            "scenarios_realised_share",
            "drift_count",
            "pending_count",
            "oldest_pending_age_days",
            "bugs_per_week_by_where_found",
            "bugs_per_week_by_root_cause_class",
            "steps_matched_share",
            "phrases_per_kind",
            "code_backed_share",
            "executor_mutation_score",
        ]
        for key in required_keys:
            assert key in loaded["measures"], f"baseline missing measure: {key}"


# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------

class TestPipelineIntegration:
    _pipeline_path = REPO_ROOT / "pipeline" / "pipeline.json"

    def _pipeline(self):
        return json.loads(self._pipeline_path.read_text())

    def test_testing_process_metrics_flow_exists(self):
        pipeline = self._pipeline()
        assert "testing-process-metrics" in pipeline["flows"]

    def test_testing_process_metrics_flow_has_schedule(self):
        pipeline = self._pipeline()
        flow = pipeline["flows"]["testing-process-metrics"]
        assert "schedule" in flow["trigger"]

    def test_testing_process_metrics_step_names_script(self):
        pipeline = self._pipeline()
        steps = pipeline["flows"]["testing-process-metrics"]["steps"]
        assert len(steps) == 1
        assert steps[0]["script"] == "scripts/measure-testing-process.sh"

    def test_measure_testing_process_sh_exists(self):
        script_path = REPO_ROOT / "scripts" / "measure-testing-process.sh"
        assert script_path.exists()

    def test_measure_testing_process_sh_accepts_dry_run(self):
        script_path = REPO_ROOT / "scripts" / "measure-testing-process.sh"
        content = script_path.read_text()
        assert "--dry-run" in content

    def test_testing_process_metrics_py_exists(self):
        script_path = REPO_ROOT / "pipeline" / "testing_process_metrics.py"
        assert script_path.exists()


# ---------------------------------------------------------------------------
# Dropdown value extraction helper
# ---------------------------------------------------------------------------

class TestExtractDropdownValue:
    def test_extracts_where_found_from_body(self):
        body = "### Where found\n\ndevelopment\n\n### Other\n\nblah"
        result = _extract_dropdown_value(body, "where-found", WHERE_FOUND_OPTIONS)
        assert result == "development"

    def test_extracts_root_cause_class_from_body(self):
        body = "### Root-cause class\n\ntest gap\n\n### Other\n\nblah"
        result = _extract_dropdown_value(body, "root-cause-class", ROOT_CAUSE_CLASSES)
        assert result == "test gap"

    def test_fallback_heading_match_stops_at_the_next_section(self):
        """The case-insensitive fallback bounds the snippet with the matched heading length."""
        body = "where found\n### Root-cause class\n\nreview"
        assert _extract_dropdown_value(body, "where-found", WHERE_FOUND_OPTIONS) is None

    def test_returns_none_when_no_match(self):
        body = "### Some other heading\n\nsome value"
        result = _extract_dropdown_value(body, "where-found", WHERE_FOUND_OPTIONS)
        assert result is None

    def test_does_not_bleed_into_subsequent_section(self):
        # 'mode parity' appears only in the Steps to reproduce section, not in
        # Root-cause class. The function must return 'test gap', not 'mode parity'.
        body = (
            "### Root-cause class\n\ntest gap\n\n"
            "### Steps to reproduce\n\nmode parity caused the regression"
        )
        result = _extract_dropdown_value(body, "root-cause-class", ROOT_CAUSE_CLASSES)
        assert result == "test gap"

    def test_first_option_in_subsequent_section_does_not_win(self):
        # 'mode parity' (first in ROOT_CAUSE_CLASSES) appears only after the next ###.
        # The actual selection 'test gap' is in the target section.
        body = (
            "### Root-cause class\n\ntest gap\n\n"
            "### Description\n\nThis is related to mode parity behaviour"
        )
        result = _extract_dropdown_value(body, "root-cause-class", ROOT_CAUSE_CLASSES)
        assert result == "test gap"
