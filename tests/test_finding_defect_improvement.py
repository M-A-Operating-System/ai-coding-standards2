"""Conformance tests for the unified finding schema (issue #841).

Every finding now carries severity, effort, and type. The defect/improvement
split is removed; a finding that was previously an improvement is reported as
Informational severity with the appropriate type and effort.
"""
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
PR_REVIEWER = REPO_ROOT / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
SCHEMA_PATH = REPO_ROOT / "pipeline" / "schemas" / "pr-review.schema.json"
PIPELINE_JSON = REPO_ROOT / "pipeline" / "pipeline.json"


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text())


def _review(finding: dict) -> dict:
    return {"head_sha": "abc123", "findings": [finding]}


def _finding(**overrides):
    base = {
        "id": "RV-001", "title": "t", "type": "correctness",
        "severity": "High", "effort": "simple",
        "confidence": 1.0, "evidence": "e", "fix": "f",
    }
    base.update(overrides)
    return base


class TestSchemaRequiresAllThreeScores:
    """Gherkin: Valid finding passes schema validation;
    Finding missing a required field fails schema validation."""

    def test_type_enum_covers_technical_areas(self):
        properties = _schema()["definitions"]["Finding"]["properties"]
        assert properties["type"]["enum"] == [
            "correctness", "spec", "security", "tests", "standard", "consistency",
        ]

    def test_severity_enum_has_five_levels(self):
        properties = _schema()["definitions"]["Finding"]["properties"]
        assert properties["severity"]["enum"] == [
            "Critical", "High", "Medium", "Low", "Informational",
        ]

    def test_effort_enum_has_three_levels(self):
        properties = _schema()["definitions"]["Finding"]["properties"]
        assert properties["effort"]["enum"] == ["simple", "medium", "complex"]

    def test_valid_finding_validates(self):
        """Gherkin: Valid finding passes schema validation."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        errors = list(validator.iter_errors(_review(_finding())))
        assert not errors, f"unexpected: {[e.message for e in errors]}"

    def test_finding_without_type_fails_validation(self):
        """Gherkin: Finding missing a required field (type) fails validation."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding()
        del f["type"]
        errors = list(validator.iter_errors(_review(f)))
        assert errors, "a finding without type must fail schema validation"

    def test_finding_without_severity_fails_validation(self):
        """Gherkin: Finding missing a required field (severity) fails validation."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding()
        del f["severity"]
        errors = list(validator.iter_errors(_review(f)))
        assert errors, "a finding without severity must fail schema validation"

    def test_finding_without_effort_fails_validation(self):
        """Gherkin: Finding missing a required field (effort) fails validation."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding()
        del f["effort"]
        errors = list(validator.iter_errors(_review(f)))
        assert errors, "a finding without effort must fail schema validation"

    def test_finding_with_blocking_field_fails_validation(self):
        """Gherkin: Finding with blocking field fails schema validation."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        errors = list(validator.iter_errors(_review(_finding(blocking=True))))
        assert errors, "a finding must not carry blocking"

    def test_finding_with_category_field_fails_validation(self):
        """The defect/improvement split is removed; category is not a valid field."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        errors = list(validator.iter_errors(_review(_finding(category="defect"))))
        assert errors, "category is not a permitted field in the new schema"

    def test_obsolete_complexity_field_is_rejected(self):
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        errors = list(validator.iter_errors(_review(_finding(complexity="low"))))
        assert errors, "the obsolete complexity field must be rejected"

    def test_type_standard_requires_standard_field(self):
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding(type="standard")
        errors = list(validator.iter_errors(_review(f)))
        assert errors, "type: standard must still require the standard field"

    def test_type_standard_with_standard_field_validates(self):
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding(type="standard", standard="STD-ARCH-001")
        errors = list(validator.iter_errors(_review(f)))
        assert not errors, f"unexpected: {[e.message for e in errors]}"

    def test_finding_without_path_or_line_validates(self):
        """Path and line are optional for findings not scoped to one file."""
        jsonschema = pytest.importorskip("jsonschema")
        validator = jsonschema.Draft7Validator(_schema())
        f = _finding()
        f.pop("path", None)
        f.pop("line", None)
        errors = list(validator.iter_errors(_review(f)))
        assert not errors, f"unexpected: {[e.message for e in errors]}"


class TestPrReviewerDocumentsUnifiedShape:
    def _text(self) -> str:
        return PR_REVIEWER.read_text()

    def test_unified_finding_shape_documented(self):
        """The prompt documents a single finding shape with severity, effort,
        type (not the old defect/improvement split)."""
        text = self._text()
        assert '"severity"' in text
        assert '"effort"' in text
        assert '"type"' in text

    def test_effort_levels_documented(self):
        text = self._text()
        assert "`simple`" in text and "`medium`" in text and "`complex`" in text

    def test_no_obsolete_complexity_field(self):
        assert '"complexity"' not in self._text()

    def test_blocking_field_forbidden(self):
        """Prompt must warn against outputting a blocking field."""
        text = " ".join(self._text().split())
        assert "never carries `blocking`" in text or "never carries blocking" in text
        assert "fails schema validation" in text


class TestPipelineDeclaresCreatesIssues:
    def test_pr_reviewer_step_declares_creates_issues(self):
        pipeline = json.loads(PIPELINE_JSON.read_text())
        entry = next(
            step
            for flow in pipeline["flows"].values()
            for step in flow["steps"]
            if step["agent"] == "03_execute/pr-reviewer"
        )
        assert entry["expected_effect"]["creates_issues"] is True
