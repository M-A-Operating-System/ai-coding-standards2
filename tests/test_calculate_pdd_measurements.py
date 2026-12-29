"""Tests for pipeline/calculate_pdd_measurements.py (issue #759 / #760).

Realises the Gherkin scenarios in
docs/features/gherkin-parser-section-extraction-and-step-counting.md:

  Scenario: Parser produces validated measurement object for well-formed input
    -> TestWellFormedInput.test_eleven_fields_present
    -> TestWellFormedInput.test_reconciliation_checks_pass
    -> TestWellFormedInput.test_metric_version

  Scenario: Keyword counts include step lines with leading whitespace
    -> TestKeywordCounting.test_leading_whitespace_counted

  Scenario: Content after a horizontal rule boundary is not parsed
    -> TestSectionBoundary.test_stops_at_horizontal_rule

  Scenario: Content after a heading-level boundary is not parsed
    -> TestSectionBoundary.test_stops_at_heading

  Scenario: Step-like lines inside fenced code blocks are not counted
    -> TestFencedCodeBlocks.test_fenced_steps_excluded

  Scenario: Script exits non-zero for a scenario with no step lines
    -> TestMalformedInput.test_zero_step_scenario_fails

  Scenario: User stories counted when User stories section is present
    -> TestUserStories.test_user_stories_counted

  Scenario: User stories is null when User stories section is absent
    -> TestUserStories.test_user_stories_null_when_absent

  Scenario: Output contains no score, index, band, threshold, or coefficient fields
    -> TestWellFormedInput.test_no_forbidden_fields

docs/features/pdd-measurement-pipeline-integration-and-schema-extension.md:

  Scenario: Script skips execution when approval label is absent
    -> TestPipelineIntegration.test_absent_label_exits_cleanly

  Scenario: Script writes complete record and emits success status for approved issue with valid Gherkin
    -> TestPipelineIntegration.test_approved_writes_record_and_emits_complete

  Scenario: Record includes hierarchy fields for a sub-issue
    -> TestPipelineIntegration.test_sub_issue_hierarchy_fields_non_null

  Scenario: Script emits blocked status on malformed or missing Gherkin
    -> TestMainErrors.test_missing_gherkin_section_exits_nonzero

  Scenario: Any reconciliation inconsistency in parsed step counts blocks the step
    -> TestMalformedInput.test_zero_step_scenario_fails
"""

import sys
import os
import json
import subprocess
import uuid
from unittest.mock import patch, MagicMock
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

from calculate_pdd_measurements import (
    _extract_gherkin_section,
    _extract_user_stories_count,
    _extract_dependency_count,
    _parse_gherkin_section,
    _find_native_gherkin_fence,
    _parse_native_gherkin,
    _validate,
    _extract_classification,
    _extract_parent_issue_number,
    _compute_hierarchy,
    _load_all_cycle_ids,
    _load_all_pdd_records,
    _backfill_one_issue,
    _read_existing_pdd_record,
    _replace_metrics_record,
    main,
    METRIC_VERSION,
    AGENT_ID,
    CYCLE_ID_NAMESPACE,
    METRICS_BRANCH,
    PRD_WRITER_ARTEFACT_MARKER,
)


BODY_TWO_SCENARIOS = """
### Acceptance criteria (Gherkin)

#### Scenario: First scenario
**Given** some precondition
**When** an action is taken
**Then** a result is observed

#### Scenario: Second scenario
**Given** another precondition
**When** another action
**Then** another result
**And** an additional check
"""

BODY_WITH_USER_STORIES = """
### User stories

- As a developer I want to run the parser
- As an operator I want to get measurements
- As a user I want correct output
- Not matching bullet

### Acceptance criteria (Gherkin)

#### Scenario: One step scenario
**Given** a precondition
"""

BODY_NO_USER_STORIES = """
### Acceptance criteria (Gherkin)

#### Scenario: One step scenario
**Given** a precondition
"""

BODY_AFTER_HORIZONTAL_RULE = """
### Acceptance criteria (Gherkin)

#### Scenario: Before boundary
**Given** counted step

---

#### Scenario: After boundary
**Given** not counted
"""

BODY_AFTER_HEADING = """
### Acceptance criteria (Gherkin)

#### Scenario: Before boundary
**Given** counted step

## Another Section

#### Scenario: After boundary
**Given** not counted
"""

BODY_AFTER_SIBLING_HEADING = """
### Acceptance criteria (Gherkin)

#### Scenario: Before boundary
**Given** counted step

### Out of scope

#### Scenario: After boundary
**Given** not counted
"""

# Shaped like a real prd-writer PRD (Step 6b): "## PRD" with every subsection,
# including "### Acceptance criteria (Gherkin)", nested one level under it.
BODY_REAL_PRD_SHAPED = """
## PRD — Example feature

### Release Notes

Adds an example feature.

### Problem

Users cannot do the example thing.

### Goal

Users can do the example thing.

### User stories

- As a user, I want the example thing, so that I benefit.

### Acceptance criteria (Gherkin)

#### Scenario: Example thing works
**Given** a user on the page
**When** they do the example thing
**Then** it succeeds

### Out of scope

Omitted.
"""

BODY_FENCED_CODE = """
### Acceptance criteria (Gherkin)

#### Scenario: Real steps only
**Given** real step
```
**When** inside fence - not counted
**Then** also not counted
```
**Then** real step after fence
"""

BODY_ZERO_STEP_SCENARIO = """
### Acceptance criteria (Gherkin)

#### Scenario: Empty scenario

#### Scenario: Valid scenario
**Given** a step
"""

BODY_LEADING_WHITESPACE = """
### Acceptance criteria (Gherkin)

#### Scenario: Whitespace scenario
  **Given** step with leading spaces
\t**When** step with leading tab
**Then** step without leading whitespace
"""


def _parse_body(body: str) -> dict:
    section = _extract_gherkin_section(body)
    assert section is not None
    result = _parse_gherkin_section(section)
    _validate(result)
    return result


class TestWellFormedInput:
    def test_eleven_fields_present(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        result["user_stories"] = None
        result["dependency_count"] = None
        result["metric_version"] = METRIC_VERSION
        expected_fields = {
            "scenarios", "scenario_step_counts", "total_steps",
            "given_steps", "when_steps", "then_steps",
            "and_steps", "but_steps", "user_stories", "dependency_count",
            "metric_version",
        }
        assert set(result.keys()) == expected_fields

    def test_scenario_count(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        assert result["scenarios"] == 2

    def test_scenario_step_counts_shape(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        counts = result["scenario_step_counts"]
        assert len(counts) == 2
        assert counts[0]["scenario_index"] == 1
        assert counts[0]["scenario_title"] == "First scenario"
        assert counts[0]["steps"] == 3
        assert counts[1]["scenario_index"] == 2
        assert counts[1]["scenario_title"] == "Second scenario"
        assert counts[1]["steps"] == 4

    def test_total_steps(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        assert result["total_steps"] == 7

    def test_keyword_counts(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        assert result["given_steps"] == 2
        assert result["when_steps"] == 2
        assert result["then_steps"] == 2
        assert result["and_steps"] == 1
        assert result["but_steps"] == 0

    def test_reconciliation_checks_pass(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        assert result["scenarios"] == len(result["scenario_step_counts"])
        assert result["total_steps"] == sum(
            s["steps"] for s in result["scenario_step_counts"]
        )
        keyword_sum = (
            result["given_steps"] + result["when_steps"] + result["then_steps"]
            + result["and_steps"] + result["but_steps"]
        )
        assert result["total_steps"] == keyword_sum

    def test_metric_version(self):
        assert METRIC_VERSION == "pdd-measures-v1"

    def test_no_forbidden_fields(self):
        result = _parse_body(BODY_TWO_SCENARIOS)
        result["user_stories"] = None
        result["metric_version"] = METRIC_VERSION
        forbidden = {"score", "index", "band", "threshold", "coefficient"}
        assert not forbidden.intersection(result.keys())


class TestKeywordCounting:
    def test_leading_whitespace_counted(self):
        result = _parse_body(BODY_LEADING_WHITESPACE)
        assert result["total_steps"] == 3
        assert result["given_steps"] == 1
        assert result["when_steps"] == 1
        assert result["then_steps"] == 1

    def test_each_line_counted_once(self):
        result = _parse_body(BODY_LEADING_WHITESPACE)
        keyword_sum = (
            result["given_steps"] + result["when_steps"] + result["then_steps"]
            + result["and_steps"] + result["but_steps"]
        )
        assert result["total_steps"] == keyword_sum


class TestSectionBoundary:
    def test_stops_at_horizontal_rule(self):
        result = _parse_body(BODY_AFTER_HORIZONTAL_RULE)
        assert result["scenarios"] == 1
        assert result["scenario_step_counts"][0]["scenario_title"] == "Before boundary"
        assert result["total_steps"] == 1

    def test_stops_at_heading(self):
        result = _parse_body(BODY_AFTER_HEADING)
        assert result["scenarios"] == 1
        assert result["scenario_step_counts"][0]["scenario_title"] == "Before boundary"
        assert result["total_steps"] == 1

    def test_stops_at_sibling_heading_same_level(self):
        """Regression: prd-writer's real sections are siblings at the same
        '###' level (e.g. '### Out of scope' after '### Acceptance criteria
        (Gherkin)'), not a '##'-or-higher heading."""
        result = _parse_body(BODY_AFTER_SIBLING_HEADING)
        assert result["scenarios"] == 1
        assert result["scenario_step_counts"][0]["scenario_title"] == "Before boundary"

    def test_real_prd_shaped_body(self):
        """Regression: prd-writer's actual output nests every section,
        including Acceptance criteria (Gherkin), at '###' under '## PRD'."""
        section = _extract_gherkin_section(BODY_REAL_PRD_SHAPED)
        assert section is not None
        result = _parse_gherkin_section(section)
        _validate(result)
        assert result["scenarios"] == 1
        assert result["total_steps"] == 3
        assert _extract_user_stories_count(BODY_REAL_PRD_SHAPED) == 1

    def test_no_section_returns_none(self):
        body = "## Some Other Section\n\n#### Scenario: Foo\n**Given** bar\n"
        assert _extract_gherkin_section(body) is None


class TestFencedCodeBlocks:
    def test_fenced_steps_excluded(self):
        result = _parse_body(BODY_FENCED_CODE)
        assert result["total_steps"] == 2
        assert result["given_steps"] == 1
        assert result["when_steps"] == 0
        assert result["then_steps"] == 1

    def test_fenced_steps_not_in_counts(self):
        section = _extract_gherkin_section(BODY_FENCED_CODE)
        result = _parse_gherkin_section(section)
        assert result["total_steps"] == 2


class TestNativeGherkinFence:
    """Realises the native Gherkin fenced block scenarios (issue #898, step 3.8).

    Scenario: Count scenarios in a native Gherkin fenced block
      -> test_three_scenarios_in_gherkin_fence
    Scenario: Fall back to the existing format when no fenced gherkin block is present
      -> test_fallback_to_old_format
    Scenario: Ignore a fenced block with a non-gherkin info string
      -> test_non_gherkin_fence_ignored
    Scenario: A comment inside a gherkin fence does not end the section
      -> test_comment_inside_fence_does_not_end_section
    Scenario: Count Given, When, Then, And, and But steps
      -> test_all_step_keywords_counted
    """

    _BODY_THREE_SCENARIOS = """
### Acceptance criteria (Gherkin)

```gherkin
Feature: Example

  Scenario: First
    Given a precondition
    When an action
    Then a result

  Scenario: Second
    Given another precondition
    When another action
    Then another result

  Scenario: Third
    Given yet another precondition
    When yet another action
    Then yet another result
```
"""

    _BODY_NO_GHERKIN_FENCE = """
### Acceptance criteria (Gherkin)

#### Scenario: Old format scenario
**Given** a precondition
**When** an action
**Then** a result
"""

    _BODY_NON_GHERKIN_FENCE = """
### Acceptance criteria (Gherkin)

```yaml
key: value
```

```gherkin
Feature: Example

  Scenario: One
    Given first
    When action
    Then result

  Scenario: Two
    Given second
    When action
    Then result
```
"""

    _BODY_COMMENT_IN_FENCE = """
### Acceptance criteria (Gherkin)

```gherkin
Feature: Example

  # This comment must not end the section
  Scenario: First
    Given a precondition
    When an action
    Then a result

  Scenario: Second
    Given another precondition
    When another action
    Then another result
```
"""

    _BODY_ALL_KEYWORDS = """
### Acceptance criteria (Gherkin)

```gherkin
Feature: Example

  Scenario: All keywords
    Given a precondition
    When an action
    Then a result
    And additional check
    But excluded check
```
"""

    def test_three_scenarios_in_gherkin_fence(self):
        """3.8-R1: gherkin fence with three scenarios reports count of 3."""
        section = _extract_gherkin_section(self._BODY_THREE_SCENARIOS)
        assert section is not None
        fence = _find_native_gherkin_fence(section)
        assert fence is not None
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["scenarios"] == 3

    def test_fallback_to_old_format(self):
        """3.8-R2: no gherkin fence falls back to old Markdown format."""
        section = _extract_gherkin_section(self._BODY_NO_GHERKIN_FENCE)
        assert section is not None
        fence = _find_native_gherkin_fence(section)
        assert fence is None
        result = _parse_gherkin_section(section)
        _validate(result)
        assert result["scenarios"] == 1

    def test_non_gherkin_fence_ignored(self):
        """3.8-R3: only the gherkin fence is counted; yaml fence is ignored."""
        section = _extract_gherkin_section(self._BODY_NON_GHERKIN_FENCE)
        assert section is not None
        fence = _find_native_gherkin_fence(section)
        assert fence is not None
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["scenarios"] == 2

    def test_comment_inside_fence_does_not_end_section(self):
        """3.8-R4: a # comment inside the gherkin fence does not end section extraction."""
        section = _extract_gherkin_section(self._BODY_COMMENT_IN_FENCE)
        assert section is not None
        fence = _find_native_gherkin_fence(section)
        assert fence is not None
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["scenarios"] == 2

    def test_all_step_keywords_counted(self):
        """3.8-R5: Given, When, Then, And, But are all counted as steps."""
        section = _extract_gherkin_section(self._BODY_ALL_KEYWORDS)
        assert section is not None
        fence = _find_native_gherkin_fence(section)
        assert fence is not None
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["total_steps"] == 5
        assert result["given_steps"] == 1
        assert result["when_steps"] == 1
        assert result["then_steps"] == 1
        assert result["and_steps"] == 1
        assert result["but_steps"] == 1

    def test_scenario_outline_counted_as_scenario(self):
        """Scenario Outline is counted like Scenario."""
        body = """
### Acceptance criteria (Gherkin)

```gherkin
Feature: Outlines

  Scenario Outline: Parameterised
    Given a <param>
    When action
    Then result

    Examples:
      | row | param |
      | a   | foo   |
```
"""
        section = _extract_gherkin_section(body)
        fence = _find_native_gherkin_fence(section)
        assert fence is not None
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["scenarios"] == 1

    def test_tags_ignored(self):
        """Tags (@) are ignored, not counted as steps."""
        body = """
### Acceptance criteria (Gherkin)

```gherkin
Feature: Example

  @id:my-scenario
  @another-tag
  Scenario: Tagged
    Given a precondition
    When action
    Then result
```
"""
        section = _extract_gherkin_section(body)
        fence = _find_native_gherkin_fence(section)
        result = _parse_native_gherkin(fence)
        _validate(result)
        assert result["scenarios"] == 1
        assert result["total_steps"] == 3


class TestMalformedInput:
    def test_zero_step_scenario_fails(self):
        section = _extract_gherkin_section(BODY_ZERO_STEP_SCENARIO)
        assert section is not None
        with pytest.raises(SystemExit) as exc_info:
            _parse_gherkin_section(section)
        assert exc_info.value.code != 0


class TestUserStories:
    def test_user_stories_counted(self):
        count = _extract_user_stories_count(BODY_WITH_USER_STORIES)
        assert count == 3

    def test_user_stories_null_when_absent(self):
        count = _extract_user_stories_count(BODY_NO_USER_STORIES)
        assert count is None

    def test_non_matching_bullets_not_counted(self):
        body = """
### User stories

- Not matching
- Also not matching
"""
        count = _extract_user_stories_count(body)
        assert count == 0

    def test_stops_at_horizontal_rule(self):
        body = """
### User stories

- As a user I want something

---

- As a user I want something else (after boundary, not counted)
"""
        count = _extract_user_stories_count(body)
        assert count == 1


class TestDependencyCount:
    def test_none_phrasing_yields_zero(self):
        body = """
## Dependencies

None -- can be delivered independently.
"""
        assert _extract_dependency_count(body) == 0

    def test_single_dependency_counted(self):
        body = """
## Dependencies

Depends on #760 -- must be merged before this one starts.
"""
        assert _extract_dependency_count(body) == 1

    def test_absent_section_is_null(self):
        body = """
## Problem Statement

No Dependencies section at all.
"""
        assert _extract_dependency_count(body) is None

    def test_duplicate_reference_deduped(self):
        body = """
## Dependencies

Depends on #760 -- see also #760 for context.
"""
        assert _extract_dependency_count(body) == 1

    def test_stops_at_next_heading(self):
        body = """
## Dependencies

Depends on #760.

### Acceptance criteria (Gherkin)

#### Scenario: Not a dependency
**Given** issue #999 mentioned in an unrelated scenario
"""
        assert _extract_dependency_count(body) == 1

    def test_stops_at_horizontal_rule(self):
        body = """
## Dependencies

Depends on #760.

---

Depends on #999 (after boundary, not counted).
"""
        assert _extract_dependency_count(body) == 1


def _make_issue_response(body: str, labels: list[str] | None = None) -> MagicMock:
    mock = MagicMock()
    mock.stdout = json.dumps({
        "body": body,
        "labels": [{"name": lbl} for lbl in (labels or ["prd-writer:approved"])],
    })
    mock.returncode = 0
    return mock


_VALID_BODY = """
### Acceptance criteria (Gherkin)

#### Scenario: One step scenario
**Given** a precondition
"""


class TestMainErrors:
    def test_called_process_error_exits_nonzero(self):
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "gh", stderr="network error"),
        ):
            with pytest.raises(SystemExit) as exc_info:
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()
        assert exc_info.value.code != 0

    def test_missing_gherkin_section_exits_nonzero(self, monkeypatch):
        monkeypatch.setenv("REPO", "owner/repo")
        body_no_gherkin = "## Some other section\n\nContent without Gherkin.\n"
        mock_resp = _make_issue_response(body_no_gherkin)
        with patch("calculate_pdd_measurements.subprocess.run", return_value=mock_resp):
            with pytest.raises(SystemExit) as exc_info:
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()
        assert exc_info.value.code != 0

    def test_missing_repo_env_exits_nonzero(self, monkeypatch):
        monkeypatch.delenv("REPO", raising=False)
        with pytest.raises(SystemExit) as exc_info:
            sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
            main()
        assert exc_info.value.code != 0


class TestHierarchy:
    def test_extract_classification_found(self):
        labels = ["classification: enhancement", "prd-writer:approved"]
        assert _extract_classification(labels) == "enhancement"

    def test_extract_classification_missing(self):
        labels = ["prd-writer:approved", "sub-issue"]
        assert _extract_classification(labels) is None

    def test_extract_parent_issue_number_found(self):
        labels = ["parent-issue:507", "sub-issue"]
        assert _extract_parent_issue_number(labels) == 507

    def test_extract_parent_issue_number_missing(self):
        labels = ["prd-writer:approved", "classification: enhancement"]
        assert _extract_parent_issue_number(labels) is None

    def test_compute_hierarchy_root_issue(self):
        parent, root, depth = _compute_hierarchy(["prd-writer:approved"])
        assert parent is None
        assert root is None
        assert depth is None

    def test_compute_hierarchy_sub_issue(self, monkeypatch):
        monkeypatch.setenv("REPO", "owner/repo")
        parent_issue_resp = MagicMock()
        parent_issue_resp.stdout = json.dumps({
            "body": "",
            "labels": [{"name": "classification: enhancement"}],
        })
        parent_issue_resp.returncode = 0
        with patch("calculate_pdd_measurements.subprocess.run", return_value=parent_issue_resp):
            parent, root, depth = _compute_hierarchy(["parent-issue:507", "sub-issue"])
        assert parent == 507
        assert root == 507
        assert depth == 1

    def test_compute_hierarchy_nested_sub_issue(self, monkeypatch):
        monkeypatch.setenv("REPO", "owner/repo")
        grandparent_resp = MagicMock()
        grandparent_resp.stdout = json.dumps({
            "body": "",
            "labels": [{"name": "parent-issue:100"}],
        })
        grandparent_resp.returncode = 0
        root_resp = MagicMock()
        root_resp.stdout = json.dumps({
            "body": "",
            "labels": [{"name": "classification: enhancement"}],
        })
        root_resp.returncode = 0
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[grandparent_resp, root_resp],
        ):
            parent, root, depth = _compute_hierarchy(["parent-issue:507"])
        assert parent == 507
        assert root == 100
        assert depth == 2


class TestPipelineIntegration:
    """Realises scenarios in pdd-measurement-pipeline-integration-and-schema-extension.md."""

    def test_absent_label_exits_cleanly(self, monkeypatch):
        """Scenario: Script skips execution when approval label is absent."""
        monkeypatch.setenv("REPO", "owner/repo")
        mock_resp = _make_issue_response(_VALID_BODY, labels=["some-other-label"])
        with patch("calculate_pdd_measurements.subprocess.run", return_value=mock_resp):
            with pytest.raises(SystemExit) as exc_info:
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()
        assert exc_info.value.code == 0

    def test_approved_writes_record_and_emits_complete(self, capsys, monkeypatch):
        """Scenario: Script writes complete record for approved issue with valid Gherkin."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )

        git_fetch_miss = MagicMock()
        git_fetch_miss.returncode = 1
        git_fetch_miss.stdout = ""
        git_fetch_miss.stderr = "fatal: couldn't find remote ref"

        append_ok = MagicMock()
        append_ok.returncode = 0
        append_ok.stdout = "appended"
        append_ok.stderr = ""

        call_responses = [fetch_resp, git_fetch_miss, append_ok]

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=call_responses,
        ):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

        captured = capsys.readouterr()
        record_out = json.loads(captured.out)
        assert "scenarios" in record_out
        assert "total_steps" in record_out
        assert "metric_version" in record_out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_fetch_ok_show_miss_proceeds_to_append(self, capsys, monkeypatch):
        """_ledger_has_cycle_id returns False when fetch succeeds but show fails."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )

        git_fetch_ok = MagicMock()
        git_fetch_ok.returncode = 0

        git_show_miss = MagicMock()
        git_show_miss.returncode = 1
        git_show_miss.stdout = ""
        git_show_miss.stderr = "fatal: not found"

        append_ok = MagicMock()
        append_ok.returncode = 0
        append_ok.stdout = "appended"
        append_ok.stderr = ""

        call_responses = [fetch_resp, git_fetch_ok, git_show_miss, append_ok]

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=call_responses,
        ):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

        captured = capsys.readouterr()
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_duplicate_cycle_id_skips_append(self, capsys, monkeypatch):
        """Scenario: Script skips the append when cycle_id already exists in the ledger."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )

        existing_cycle_id = str(
            uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-1")
        )

        git_fetch_ok = MagicMock()
        git_fetch_ok.returncode = 0

        append_calls: list = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_ok
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                git_show_hit = MagicMock()
                git_show_hit.returncode = 0
                git_show_hit.stdout = json.dumps({"cycle_id": existing_cycle_id}) + "\n"
                return git_show_hit
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch(
            "calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run,
        ):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

        assert append_calls == []
        captured = capsys.readouterr()
        assert "already in ledger; skipping duplicate append" in captured.err
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_sub_issue_hierarchy_fields_non_null(self, monkeypatch):
        """Scenario: Record includes hierarchy fields for a sub-issue."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "parent-issue:507", "classification: enhancement"],
        )
        parent_resp = MagicMock()
        parent_resp.stdout = json.dumps({
            "body": "",
            "labels": [{"name": "classification: enhancement"}],
        })
        parent_resp.returncode = 0

        append_ok = MagicMock()
        append_ok.returncode = 0
        append_ok.stdout = "appended"
        append_ok.stderr = ""

        written_records: list[dict] = []
        fetch_calls: list = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                fetch_calls.append(cmd)
                if len(fetch_calls) == 1:
                    return fetch_resp
                return parent_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return MagicMock(returncode=1, stdout="", stderr="")
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return append_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

        assert len(written_records) == 1
        rec = written_records[0]
        assert rec["parent_issue_number"] is not None
        assert rec["root_issue_number"] is not None
        assert rec["decomposition_depth"] is not None

    def test_record_contains_required_fields(self, monkeypatch):
        """Record has all required metrics fields."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        append_ok = MagicMock()
        append_ok.returncode = 0
        append_ok.stdout = "appended"
        append_ok.stderr = ""

        written_records: list[dict] = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return append_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "42"]
                main()

        assert len(written_records) == 1
        rec = written_records[0]
        required = {
            "record_type", "github_issue_number", "timestamp_start", "timestamp_end",
            "agent_id", "cycle_id", "duration_ms", "input_tokens", "output_tokens",
            "retry_count", "retry_errors",
        }
        assert required.issubset(rec.keys())
        assert rec["record_type"] == "pdd_measurements"
        assert rec["github_issue_number"] == 42
        assert rec["agent_id"] == AGENT_ID
        assert rec["input_tokens"] == 0
        assert rec["output_tokens"] == 0
        assert rec["retry_count"] == 0
        assert rec["retry_errors"] == []


_ARTEFACT_COMMENT_BODY = (
    PRD_WRITER_ARTEFACT_MARKER + "\n\nSome artefact content here."
)
_ARTEFACT_CREATED_AT = "2026-01-15T10:00:00Z"


def _make_approved_issue(number: int, body: str, state: str = "open") -> dict:
    return {
        "number": number,
        "state": state,
        "body": body,
        "labels": [{"name": "prd-writer:approved"}, {"name": "classification: enhancement"}],
    }


def _make_comments_response(created_at: str = _ARTEFACT_CREATED_AT) -> MagicMock:
    mock = MagicMock()
    mock.stdout = json.dumps([
        {"body": _ARTEFACT_COMMENT_BODY, "created_at": created_at},
    ])
    mock.returncode = 0
    return mock


def _make_no_comments_response() -> MagicMock:
    mock = MagicMock()
    mock.stdout = json.dumps([{"body": "unrelated comment", "created_at": "2026-01-01T00:00:00Z"}])
    mock.returncode = 0
    return mock


class TestBackfill:
    """Realises scenarios in docs/features/pdd-measurement-backfill-mode.md."""

    def test_load_all_cycle_ids_returns_set(self):
        """_load_all_cycle_ids reads cycle IDs from the metrics ledger."""
        cid = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-10"))
        ledger_line = json.dumps({"record_type": "pdd_measurements", "cycle_id": cid})

        git_fetch_ok = MagicMock(returncode=0)
        git_show_ok = MagicMock(returncode=0, stdout=ledger_line + "\n")

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[git_fetch_ok, git_show_ok],
        ):
            result = _load_all_cycle_ids({})

        assert cid in result

    def test_load_all_cycle_ids_fetch_fails_returns_empty(self):
        """_load_all_cycle_ids returns empty set when git fetch fails."""
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            return_value=MagicMock(returncode=1),
        ):
            result = _load_all_cycle_ids({})
        assert result == set()

    def test_already_measured_skips(self, monkeypatch):
        """Scenario: Backfill skips issues that already have a measurement record."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(10, _VALID_BODY)
        cycle_id = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-10"))
        known = {cycle_id}

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=AssertionError("should not call subprocess"),
        ):
            result = _backfill_one_issue(issue, known)

        assert result is False

    def test_timestamps_from_artefact_comment(self, monkeypatch):
        """Scenario: Backfill records the artefact comment timestamp as both measurement timestamps."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(20, _VALID_BODY)
        known: set = set()
        written_records: list = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response()
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(issue, known)

        assert result is True
        assert len(written_records) == 1
        rec = written_records[0]
        assert rec["timestamp_start"] == _ARTEFACT_CREATED_AT
        assert rec["timestamp_end"] == _ARTEFACT_CREATED_AT

    def test_no_artefact_comment_skips_and_logs(self, capsys, monkeypatch):
        """Scenario: Backfill skips and logs an approved issue with no prd-writer artefact comment."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(30, _VALID_BODY)
        known: set = set()

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            return_value=_make_no_comments_response(),
        ):
            import pytest
            with pytest.raises(ValueError, match="no prd-writer artefact comment"):
                _backfill_one_issue(issue, known)

    def test_malformed_issue_continues_batch(self, monkeypatch):
        """Scenario: Backfill continues after a malformed issue."""
        monkeypatch.setenv("REPO", "owner/repo")

        malformed_body = "## Acceptance criteria (Gherkin)\n\n#### Scenario: Empty\n"
        good_body = _VALID_BODY

        issues_data = json.dumps([
            _make_approved_issue(40, malformed_body),
            _make_approved_issue(41, good_body),
        ])

        approved_resp = MagicMock(returncode=0, stdout=issues_data)
        written_records: list = []
        comments_call_count = [0]

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                url = cmd[2] if len(cmd) > 2 else ""
                if "per_page" in url:
                    return approved_resp
                if "comments" in url:
                    comments_call_count[0] += 1
                    return _make_comments_response()
                return MagicMock(returncode=0, stdout=json.dumps({}))
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--backfill"]
                main()

        assert len(written_records) == 1
        assert written_records[0]["github_issue_number"] == 41

    def test_closed_issue_measured(self, monkeypatch):
        """Scenario: Backfill measures closed approved issues."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(50, _VALID_BODY, state="closed")
        known: set = set()
        written_records: list = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response()
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(issue, known)

        assert result is True
        assert len(written_records) == 1

    def test_record_has_no_forbidden_fields(self, monkeypatch):
        """Scenario: Backfill records pass the same structural validation and no forbidden fields."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(60, _VALID_BODY)
        known: set = set()
        written_records: list = []

        def side_effect_run(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response()
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect_run):
            with patch("os.path.isfile", return_value=True):
                _backfill_one_issue(issue, known)

        assert len(written_records) == 1
        rec = written_records[0]
        forbidden = {"score", "index", "band", "threshold", "coefficient"}
        assert not forbidden.intersection(rec.keys())
        assert rec["record_type"] == "pdd_measurements"
        assert "scenarios" in rec
        assert "total_steps" in rec

    def test_backfill_flag_absent_preserves_live_path(self, monkeypatch):
        """Scenario: Running without --backfill preserves live pipeline behavior."""
        monkeypatch.setenv("REPO", "owner/repo")
        fetch_resp = _make_issue_response(
            _VALID_BODY, labels=["prd-writer:approved", "classification: enhancement"],
        )
        git_fetch_miss = MagicMock(returncode=1, stdout="", stderr="")
        append_ok = MagicMock(returncode=0, stdout="appended", stderr="")

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[fetch_resp, git_fetch_miss, append_ok],
        ):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

    def test_missing_issue_and_no_backfill_exits_nonzero(self):
        """--issue is required when --backfill is not specified."""
        sys.argv = ["calculate_pdd_measurements.py"]
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code != 0


class TestGhEnv:
    def test_proxy_and_ca_settings_reach_gh(self, monkeypatch):
        """Regression: gh api must route through a configured proxy."""
        from calculate_pdd_measurements import _gh_env
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("SSL_CERT_FILE", "/tmp/ca.crt")
        monkeypatch.setenv("UNRELATED_SECRET", "x")
        env = _gh_env()
        assert env["HTTPS_PROXY"] == "http://127.0.0.1:9"
        assert env["SSL_CERT_FILE"] == "/tmp/ca.crt"
        assert "UNRELATED_SECRET" not in env


_EXISTING_CYCLE_ID = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-1"))
_EXISTING_TIMESTAMP_START = "2026-01-01T10:00:00Z"
_EXISTING_TIMESTAMP_END = "2026-01-01T10:00:01Z"


def _make_ledger_response(issue_number: int, extra_rows: int = 0) -> MagicMock:
    """Return a mock git-show response with one pdd_measurements row for issue_number."""
    rows = [json.dumps({
        "record_type": "pdd_measurements",
        "github_issue_number": issue_number,
        "cycle_id": _EXISTING_CYCLE_ID,
        "timestamp_start": _EXISTING_TIMESTAMP_START,
        "timestamp_end": _EXISTING_TIMESTAMP_END,
    })]
    for i in range(extra_rows):
        rows.append(json.dumps({
            "record_type": "pdd_measurements",
            "github_issue_number": 999 + i,
            "cycle_id": str(uuid.uuid5(CYCLE_ID_NAMESPACE, f"pdd-measurements/issue-{999 + i}")),
        }))
    mock = MagicMock()
    mock.returncode = 0
    mock.stdout = "\n".join(rows) + "\n"
    return mock


class TestOverwrite:
    """Realises the --overwrite scenarios from issue #785.

    Scenario map:
      R1 -- test_overwrite_no_existing_row_behaves_like_normal_run
      R2 -- test_overwrite_preserves_cycle_id_and_timestamps
      R3 -- test_overwrite_other_rows_unchanged (via _read_existing_pdd_record)
      R4 -- test_overwrite_replace_called_not_append; the CAS retry is in the
            shell script and is tested in tests/test_metrics_replace_script.py
      R5 -- test_no_overwrite_uses_append_not_replace
      R6 -- covered by existing TestBackfill tests (backfill unchanged)
    """

    def test_read_existing_pdd_record_found(self):
        """_read_existing_pdd_record returns the matching record from the ledger."""
        git_fetch_ok = MagicMock(returncode=0)
        git_show_ok = _make_ledger_response(1)

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[git_fetch_ok, git_show_ok],
        ):
            rec = _read_existing_pdd_record(1, {})

        assert rec is not None
        assert rec["github_issue_number"] == 1
        assert rec["cycle_id"] == _EXISTING_CYCLE_ID

    def test_read_existing_pdd_record_not_found(self):
        """_read_existing_pdd_record returns None when no matching row exists."""
        git_fetch_ok = MagicMock(returncode=0)
        ledger = MagicMock(returncode=0, stdout=json.dumps({
            "record_type": "pdd_measurements",
            "github_issue_number": 999,
            "cycle_id": "other",
        }) + "\n")

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[git_fetch_ok, ledger],
        ):
            rec = _read_existing_pdd_record(1, {})

        assert rec is None

    def test_read_existing_pdd_record_fetch_fails_returns_none(self):
        """_read_existing_pdd_record returns None when git fetch fails."""
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            return_value=MagicMock(returncode=1),
        ):
            rec = _read_existing_pdd_record(1, {})
        assert rec is None

    def test_replace_metrics_record_raises_on_script_failure(self, monkeypatch):
        """_replace_metrics_record raises RuntimeError when the script exits non-zero."""
        monkeypatch.setenv("REPO", "owner/repo")
        script_fail = MagicMock(returncode=1, stdout="", stderr="push failed")
        with patch("calculate_pdd_measurements.subprocess.run", return_value=script_fail):
            with patch("os.path.isfile", return_value=True):
                with pytest.raises(RuntimeError, match="replace-metrics-record.sh exited 1"):
                    _replace_metrics_record({
                        "record_type": "pdd_measurements",
                        "github_issue_number": 1,
                        "agent_id": AGENT_ID,
                    })

    def test_overwrite_no_existing_row_behaves_like_normal_run(self, capsys, monkeypatch):
        """R1: --overwrite on unmeasured issue writes one row (same as normal run)."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        # _read_existing_pdd_record: fetch fails -> no existing row
        git_fetch_miss = MagicMock(returncode=1)
        # _replace_metrics_record script call
        replace_ok = MagicMock(returncode=0, stdout="replaced", stderr="")

        written_records: list[dict] = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_miss
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return replace_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1", "--overwrite"]
                main()

        assert len(written_records) == 1
        rec = written_records[0]
        assert rec["record_type"] == "pdd_measurements"
        assert rec["github_issue_number"] == 1
        captured = capsys.readouterr()
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_overwrite_preserves_cycle_id_and_timestamps(self, monkeypatch):
        """R2: --overwrite on measured issue recomputes values but keeps original cycle_id and timestamps."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        # _read_existing_pdd_record: fetch succeeds, show returns existing row
        git_fetch_ok = MagicMock(returncode=0)
        git_show_existing = _make_ledger_response(1)
        replace_ok = MagicMock(returncode=0, stdout="replaced", stderr="")

        written_records: list[dict] = []
        fetch_count = [0]

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_ok
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return git_show_existing
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return replace_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1", "--overwrite"]
                main()

        assert len(written_records) == 1
        rec = written_records[0]
        # Original cycle_id and timestamps preserved
        assert rec["cycle_id"] == _EXISTING_CYCLE_ID
        assert rec["timestamp_start"] == _EXISTING_TIMESTAMP_START
        assert rec["timestamp_end"] == _EXISTING_TIMESTAMP_END
        # Recomputed values present
        assert "scenarios" in rec
        assert "total_steps" in rec

    def test_overwrite_existing_record_missing_field_fails_cleanly(self, monkeypatch, capsys):
        """An existing row lacking a preserved field fails via _fail(), not a bare KeyError."""
        monkeypatch.setenv("REPO", "owner/repo")
        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        partial_row = MagicMock(returncode=0, stdout=json.dumps({
            "record_type": "pdd_measurements",
            "github_issue_number": 1,
            "cycle_id": _EXISTING_CYCLE_ID,
        }) + "\n")

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return partial_row
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1", "--overwrite"]
                with pytest.raises(SystemExit) as exc:
                    main()

        assert exc.value.code == 1
        assert "has no timestamp_start" in capsys.readouterr().err

    def test_overwrite_other_rows_not_in_replace_call(self, monkeypatch):
        """R3: _read_existing_pdd_record returns only the target row; other rows untouched."""
        monkeypatch.setenv("REPO", "owner/repo")

        git_fetch_ok = MagicMock(returncode=0)
        # Ledger has rows for issues 1, 2, and 3; we look up issue 1
        rows = "\n".join([
            json.dumps({"record_type": "pdd_measurements", "github_issue_number": 1,
                        "cycle_id": _EXISTING_CYCLE_ID,
                        "timestamp_start": _EXISTING_TIMESTAMP_START,
                        "timestamp_end": _EXISTING_TIMESTAMP_END}),
            json.dumps({"record_type": "pdd_measurements", "github_issue_number": 2,
                        "cycle_id": "cid-2"}),
            json.dumps({"record_type": "pdd_measurements", "github_issue_number": 3,
                        "cycle_id": "cid-3"}),
        ]) + "\n"
        git_show_multi = MagicMock(returncode=0, stdout=rows)

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[git_fetch_ok, git_show_multi],
        ):
            rec = _read_existing_pdd_record(1, {})

        # Only issue 1's record returned; issues 2 and 3 not affected
        assert rec is not None
        assert rec["github_issue_number"] == 1
        assert rec["cycle_id"] == _EXISTING_CYCLE_ID

    def test_overwrite_replace_called_not_append(self, monkeypatch):
        """R4: When --overwrite is set, replace script is called (not append script)."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        git_fetch_miss = MagicMock(returncode=1)
        replace_ok = MagicMock(returncode=0, stdout="replaced", stderr="")

        append_calls: list = []
        replace_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_miss
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return replace_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1", "--overwrite"]
                main()

        assert append_calls == [], "append script must not be called when --overwrite is set"
        assert len(replace_calls) == 1

    def test_no_overwrite_uses_append_not_replace(self, monkeypatch):
        """R5 (complementary): Without --overwrite the append path is used."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        git_fetch_miss = MagicMock(returncode=1, stdout="", stderr="")
        append_ok = MagicMock(returncode=0, stdout="appended", stderr="")

        replace_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_miss
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                return append_ok
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = ["calculate_pdd_measurements.py", "--issue", "1"]
                main()

        assert replace_calls == [], "replace script must not be called without --overwrite"

    def test_replace_metrics_record_passes_issue_number_env(self, monkeypatch):
        """replace-metrics-record.sh receives AI_AGILE_METRICS_ISSUE_NUMBER and RECORD_TYPE."""
        monkeypatch.setenv("REPO", "owner/repo")

        captured_env: dict = {}

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                captured_env.update(kwargs.get("env", {}))
                return MagicMock(returncode=0, stdout="replaced", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                _replace_metrics_record({
                    "record_type": "pdd_measurements",
                    "github_issue_number": 42,
                    "agent_id": AGENT_ID,
                })

        assert captured_env.get("AI_AGILE_METRICS_RECORD_TYPE") == "pdd_measurements"
        assert captured_env.get("AI_AGILE_METRICS_ISSUE_NUMBER") == "42"


_RANGE_FROM = "2026-11-01"
_RANGE_TO = "2026-11-30"
_IN_RANGE_CREATED_AT = "2026-11-15T10:00:00Z"
_OUT_OF_RANGE_CREATED_AT = "2026-10-01T10:00:00Z"


class TestDateRangeValidation:
    """Realises AC4 scenarios from date-range-parameters-and-backfill-from-to.md.

    Scenario: inverted date range exits non-zero without touching the ledger
      -> test_inverted_date_range_exits_nonzero
      -> test_inverted_range_does_not_touch_ledger
    Scenario: future date exits non-zero without touching the ledger
      -> test_future_from_date_exits_nonzero
      -> test_future_to_date_exits_nonzero
    Scenario: unparseable date exits non-zero without touching the ledger
      -> test_unparseable_from_date_exits_nonzero
      -> test_unparseable_to_date_exits_nonzero
    """

    def _run_with_args(self, argv):
        sys.argv = argv
        with pytest.raises(SystemExit) as exc_info:
            main()
        return exc_info.value.code

    def test_inverted_date_range_exits_nonzero(self):
        code = self._run_with_args([
            "calculate_pdd_measurements.py", "--backfill",
            "--from", "2026-11-30", "--to", "2026-11-01",
        ])
        assert code != 0

    def test_future_from_date_exits_nonzero(self):
        code = self._run_with_args([
            "calculate_pdd_measurements.py", "--backfill",
            "--from", "2099-01-01", "--to", "2099-01-02",
        ])
        assert code != 0

    def test_future_to_date_exits_nonzero(self):
        code = self._run_with_args([
            "calculate_pdd_measurements.py", "--backfill",
            "--from", "2026-01-01", "--to", "2099-12-31",
        ])
        assert code != 0

    def test_unparseable_from_date_exits_nonzero(self):
        code = self._run_with_args([
            "calculate_pdd_measurements.py", "--backfill",
            "--from", "not-a-date", "--to", "2026-11-30",
        ])
        assert code != 0

    def test_unparseable_to_date_exits_nonzero(self):
        code = self._run_with_args([
            "calculate_pdd_measurements.py", "--backfill",
            "--from", "2026-11-01", "--to", "2026/11/30",
        ])
        assert code != 0

    def test_inverted_range_does_not_touch_ledger(self, monkeypatch):
        """Scenario: inverted date range exits before any ledger I/O."""
        monkeypatch.setenv("REPO", "owner/repo")
        subprocess_calls: list = []

        def side_effect(cmd, **kwargs):
            subprocess_calls.append(cmd)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            sys.argv = [
                "calculate_pdd_measurements.py", "--backfill",
                "--from", "2026-11-30", "--to", "2026-11-01",
            ]
            with pytest.raises(SystemExit):
                main()

        assert subprocess_calls == [], "no subprocess calls expected before date validation fails"


class TestDateRangeBackfill:
    """Realises AC2 and AC3 scenarios from date-range-parameters-and-backfill-from-to.md.

    Scenario: backfill with date range replaces existing rows for in-range issues
      -> test_range_replaces_existing_in_range_row
    Scenario: backfill with date range writes new rows for unmeasured in-range issues
      -> test_range_writes_new_in_range_row
    Scenario: backfill with date range leaves out-of-range rows unchanged
      -> test_range_skips_out_of_range_issue
    Scenario: malformed in-range issue is logged and skipped without aborting the run
      -> test_range_malformed_issue_logged_and_skipped
    """

    def _make_in_range_comments_resp(self) -> MagicMock:
        mock = MagicMock()
        mock.stdout = json.dumps([
            {"body": _ARTEFACT_COMMENT_BODY, "created_at": _IN_RANGE_CREATED_AT},
        ])
        mock.returncode = 0
        return mock

    def _make_out_of_range_comments_resp(self) -> MagicMock:
        mock = MagicMock()
        mock.stdout = json.dumps([
            {"body": _ARTEFACT_COMMENT_BODY, "created_at": _OUT_OF_RANGE_CREATED_AT},
        ])
        mock.returncode = 0
        return mock

    def test_range_replaces_existing_in_range_row(self, monkeypatch):
        """AC2: in-range issue with an existing row is replaced, not skipped."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(100, _VALID_BODY)
        known: set = set()

        existing_cycle_id = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-100"))
        existing_ts_start = "2026-11-01T08:00:00Z"
        existing_ts_end = "2026-11-01T08:00:01Z"

        replace_calls: list = []
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return self._make_in_range_comments_resp()
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                ledger_row = json.dumps({
                    "record_type": "pdd_measurements",
                    "github_issue_number": 100,
                    "cycle_id": existing_cycle_id,
                    "timestamp_start": existing_ts_start,
                    "timestamp_end": existing_ts_end,
                })
                return MagicMock(returncode=0, stdout=ledger_row + "\n")
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    replace_calls.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="replaced", stderr="")
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(issue, known, from_date, to_date, {})

        assert result is True
        assert append_calls == [], "append must not be called when existing row is found"
        assert len(replace_calls) == 1
        rec = replace_calls[0]
        assert rec["cycle_id"] == existing_cycle_id
        assert rec["timestamp_start"] == existing_ts_start
        assert rec["timestamp_end"] == existing_ts_end
        assert "scenarios" in rec

    def test_range_writes_new_in_range_row(self, monkeypatch):
        """AC2: in-range issue with no existing row gets a new row appended."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(101, _VALID_BODY)
        known: set = set()
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return self._make_in_range_comments_resp()
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    append_calls.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(issue, known, from_date, to_date, {})

        assert result is True
        assert len(append_calls) == 1
        assert append_calls[0]["github_issue_number"] == 101

    def test_range_skips_out_of_range_issue(self, monkeypatch):
        """AC2: out-of-range issue is skipped and its existing row is not modified."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(102, _VALID_BODY)
        known: set = set()

        replace_calls: list = []
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return self._make_out_of_range_comments_resp()
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            result = _backfill_one_issue(issue, known, from_date, to_date, {})

        assert result is False
        assert replace_calls == []
        assert append_calls == []

    def test_range_malformed_issue_logged_and_skipped(self, capsys, monkeypatch):
        """AC3: malformed in-range issue logs to stderr and batch continues."""
        monkeypatch.setenv("REPO", "owner/repo")

        malformed_body = "## Acceptance criteria (Gherkin)\n\n#### Scenario: Empty\n"
        good_body = _VALID_BODY

        issues_data = json.dumps([
            _make_approved_issue(110, malformed_body),
            _make_approved_issue(111, good_body),
        ])
        approved_resp = MagicMock(returncode=0, stdout=issues_data)
        written_records: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                url = cmd[2] if len(cmd) > 2 else ""
                if "per_page" in url:
                    return approved_resp
                if "comments" in url:
                    return MagicMock(
                        returncode=0,
                        stdout=json.dumps([
                            {"body": _ARTEFACT_COMMENT_BODY, "created_at": _IN_RANGE_CREATED_AT},
                        ]),
                    )
                return MagicMock(returncode=0, stdout=json.dumps({}))
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    written_records.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--backfill",
                    "--from", _RANGE_FROM, "--to", _RANGE_TO,
                ]
                main()

        captured = capsys.readouterr()
        assert "110" in captured.err
        assert "skipped" in captured.err.lower() or "invalid gherkin" in captured.err.lower()
        assert len(written_records) == 1
        assert written_records[0]["github_issue_number"] == 111


class TestDryRun:
    """Realises the dry-run scenarios from docs/features/dry-run-mode-and-module-docstring.md.

    Scenario: dry-run on issue-overwrite mode reports replacements without committing
      -> test_dry_run_overwrite_existing_reports_replace_no_write
      -> test_dry_run_overwrite_no_existing_reports_write_no_write

    Scenario: dry-run on backfill mode reports writes without committing
      -> test_dry_run_backfill_reports_writes_no_commit

    Scenario: module docstring describes idempotency semantics for both record types
      -> test_module_docstring_idempotency_semantics
    """

    def test_dry_run_overwrite_existing_reports_replace_no_write(self, capsys, monkeypatch):
        """Scenario: dry-run on issue-overwrite mode reports replacements without committing."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        git_fetch_ok = MagicMock(returncode=0)
        git_show_existing = _make_ledger_response(1)

        replace_calls: list = []
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_ok
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return git_show_existing
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--issue", "1",
                    "--overwrite", "--dry-run",
                ]
                main()

        captured = capsys.readouterr()
        assert replace_calls == [], "ledger must not be written in dry-run mode"
        assert append_calls == [], "ledger must not be written in dry-run mode"
        assert "dry-run" in captured.out
        assert "would replace" in captured.out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_dry_run_overwrite_no_existing_reports_write_no_write(self, capsys, monkeypatch):
        """dry-run --overwrite on unmeasured issue reports 'would write', touches nothing."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        git_fetch_miss = MagicMock(returncode=1)

        replace_calls: list = []
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return git_fetch_miss
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--issue", "1",
                    "--overwrite", "--dry-run",
                ]
                main()

        captured = capsys.readouterr()
        assert replace_calls == [], "ledger must not be written in dry-run mode"
        assert append_calls == [], "ledger must not be written in dry-run mode"
        assert "dry-run" in captured.out
        assert "would write" in captured.out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_dry_run_no_overwrite_reports_write_no_write(self, capsys, monkeypatch):
        """dry-run without --overwrite reports 'would write', touches nothing."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--issue", "1", "--dry-run",
                ]
                main()

        captured = capsys.readouterr()
        assert append_calls == [], "ledger must not be written in dry-run mode"
        assert "dry-run" in captured.out
        assert "would write" in captured.out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_dry_run_no_overwrite_already_measured_reports_skip(self, capsys, monkeypatch):
        """dry-run without --overwrite on an already-measured issue reports 'would skip'."""
        monkeypatch.setenv("REPO", "owner/repo")

        fetch_resp = _make_issue_response(
            _VALID_BODY,
            labels=["prd-writer:approved", "classification: enhancement"],
        )
        existing_cycle_id = str(
            uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-1")
        )
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                return fetch_resp
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=0, stdout="", stderr="")
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return MagicMock(
                    returncode=0,
                    stdout=json.dumps({"cycle_id": existing_cycle_id}) + "\n",
                )
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--issue", "1", "--dry-run",
                ]
                main()

        captured = capsys.readouterr()
        assert append_calls == [], "ledger must not be written in dry-run mode"
        assert "dry-run" in captured.out
        assert "would skip" in captured.out
        assert "already measured" in captured.out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_dry_run_backfill_reports_writes_no_commit(self, capsys, monkeypatch):
        """Scenario: dry-run on backfill mode reports writes without committing."""
        monkeypatch.setenv("REPO", "owner/repo")

        issues_data = json.dumps([
            _make_approved_issue(200, _VALID_BODY),
            _make_approved_issue(201, _VALID_BODY),
        ])
        approved_resp = MagicMock(returncode=0, stdout=issues_data)
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                url = cmd[2] if len(cmd) > 2 else ""
                if "per_page" in url:
                    return approved_resp
                if "comments" in url:
                    return _make_comments_response(_IN_RANGE_CREATED_AT)
                return MagicMock(returncode=0, stdout=json.dumps({}))
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                append_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                sys.argv = [
                    "calculate_pdd_measurements.py", "--backfill",
                    "--from", _RANGE_FROM, "--to", _RANGE_TO,
                    "--dry-run",
                ]
                main()

        captured = capsys.readouterr()
        assert append_calls == [], "ledger must not be written in dry-run mode"
        assert "dry-run" in captured.out
        assert "would write" in captured.out
        assert "AI_AGILE_STATUS: complete" in captured.err

    def test_dry_run_backfill_one_issue_replace(self, monkeypatch):
        """_backfill_one_issue in dry-run mode reports replace without calling the script."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(300, _VALID_BODY)
        known: set = set()
        replace_calls: list = []

        existing_cycle_id = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-300"))
        existing_ts = "2026-11-01T08:00:00Z"

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response(_IN_RANGE_CREATED_AT)
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                ledger_row = json.dumps({
                    "record_type": "pdd_measurements",
                    "github_issue_number": 300,
                    "cycle_id": existing_cycle_id,
                    "timestamp_start": existing_ts,
                    "timestamp_end": existing_ts,
                })
                return MagicMock(returncode=0, stdout=ledger_row + "\n")
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                replace_calls.append(cmd)
                return MagicMock(returncode=0)
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(
                    issue, known, from_date, to_date, {}, dry_run=True,
                )

        assert result is True
        assert replace_calls == [], "replace script must not be called in dry-run"

    def test_module_docstring_idempotency_semantics(self):
        """Scenario: module docstring states idempotency semantics for both record types."""
        import calculate_pdd_measurements as _mod
        doc = _mod.__doc__ or ""
        assert "pdd_measurements" in doc
        assert "replaceable" in doc
        assert "append-only" in doc


class TestAppendMetricsRecordScriptPath:
    def test_ignores_ai_agile_root_pointed_at_the_consuming_repo(self, monkeypatch, tmp_path):
        """Regression (issue #874): append-metrics-record.sh lives only in this
        submodule and is never symlinked into a consuming repo, so resolving it
        under AI_AGILE_ROOT (the consuming repo's root, per convention) finds
        nothing there. It must resolve relative to this file instead, exactly
        as aggregate-metrics.sh and the orchestrator's own
        _orchestration_script_path() do."""
        from calculate_pdd_measurements import _append_metrics_record
        import calculate_pdd_measurements as m

        monkeypatch.setenv("AI_AGILE_ROOT", str(tmp_path))

        captured_cmd: list = []

        def fake_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return MagicMock(returncode=0, stdout="appended", stderr="")

        with patch.object(m.subprocess, "run", side_effect=fake_run):
            _append_metrics_record({"agent_id": "x", "github_issue_number": 1})

        expected_script = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(m.__file__))),
            "scripts", "append-metrics-record.sh",
        )
        assert captured_cmd[1] == expected_script
        assert not captured_cmd[1].startswith(str(tmp_path))


class TestRangeBackfillSingleFetch:
    """Scenario R1: range backfill fetches the ledger exactly once, not N times.

    Scenario: Range backfill fetches the ledger exactly once
      -> test_range_backfill_fetches_ledger_exactly_once

    Scenario: Range backfill preserves per-issue replace/skip/write decisions
      -> test_backfill_one_issue_preloaded_existing_record_replaced
      -> test_backfill_one_issue_preloaded_no_record_appended
    """

    def test_load_all_pdd_records_returns_dict(self):
        """_load_all_pdd_records returns a dict keyed by github_issue_number."""
        existing = {
            "record_type": "pdd_measurements",
            "github_issue_number": 10,
            "cycle_id": "cid-10",
            "timestamp_start": "2026-01-01T00:00:00Z",
            "timestamp_end": "2026-01-01T00:00:01Z",
        }
        git_fetch_ok = MagicMock(returncode=0)
        git_show_ok = MagicMock(returncode=0, stdout=json.dumps(existing) + "\n")

        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[git_fetch_ok, git_show_ok],
        ):
            result = _load_all_pdd_records({})

        assert result[10]["cycle_id"] == "cid-10"

    def test_load_all_pdd_records_fetch_fails_returns_none(self):
        """A failed fetch is None, not {}: distinguishable from an empty ledger."""
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            return_value=MagicMock(returncode=1),
        ):
            result = _load_all_pdd_records({})
        assert result is None

    def test_load_all_pdd_records_show_fails_returns_none(self):
        """A failed git show after a successful fetch is also None."""
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[MagicMock(returncode=0), MagicMock(returncode=1)],
        ):
            result = _load_all_pdd_records({})
        assert result is None

    def test_load_all_pdd_records_empty_ledger_is_an_empty_dict(self):
        """A readable but empty ledger stays {}, not None."""
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[MagicMock(returncode=0), MagicMock(returncode=0, stdout="")],
        ):
            result = _load_all_pdd_records({})
        assert result == {}

    def test_load_all_pdd_records_ignores_non_pdd_rows(self):
        """_load_all_pdd_records skips rows with a different record_type."""
        rows = "\n".join([
            json.dumps({"record_type": "step", "github_issue_number": 1, "cycle_id": "s1"}),
            json.dumps({"record_type": "pdd_measurements", "github_issue_number": 2,
                        "cycle_id": "p2", "timestamp_start": "t", "timestamp_end": "t"}),
        ]) + "\n"
        with patch(
            "calculate_pdd_measurements.subprocess.run",
            side_effect=[MagicMock(returncode=0), MagicMock(returncode=0, stdout=rows)],
        ):
            result = _load_all_pdd_records({})

        assert 1 not in result
        assert 2 in result

    def _run_range_backfill(self, monkeypatch, ledger_ok):
        """Run a 2-issue --dry-run range backfill; return the list of git fetch calls."""
        monkeypatch.setenv("REPO", "owner/repo")
        issues_data = json.dumps([
            _make_approved_issue(500, _VALID_BODY),
            _make_approved_issue(501, _VALID_BODY),
        ])
        approved_resp = MagicMock(returncode=0, stdout=issues_data)
        existing = {
            "record_type": "pdd_measurements", "github_issue_number": 500,
            "cycle_id": "cid-500", "timestamp_start": "2026-01-01T00:00:00Z",
            "timestamp_end": "2026-01-01T00:00:01Z",
        }
        fetch_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
                url = cmd[2] if len(cmd) > 2 else ""
                if "per_page" in url:
                    return approved_resp
                if "comments" in url:
                    return _make_comments_response(_IN_RANGE_CREATED_AT)
                return MagicMock(returncode=0, stdout=json.dumps({}))
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                fetch_calls.append(cmd)
                return MagicMock(returncode=0 if ledger_ok else 1)
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"]:
                return MagicMock(returncode=0, stdout=json.dumps(existing) + "\n")
            return MagicMock(returncode=0)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            sys.argv = [
                "calculate_pdd_measurements.py", "--backfill",
                "--from", _RANGE_FROM, "--to", _RANGE_TO, "--dry-run",
            ]
            main()
        return fetch_calls

    def test_range_backfill_fetches_ledger_exactly_once(self, monkeypatch, capsys):
        """R1 and R2: a readable ledger is fetched once for the whole range, and the
        per-issue decisions come from it (500 has a record, 501 has none).

        Uses --dry-run so the only git fetch is the single pre-load in
        _load_all_pdd_records, not one per issue from _read_existing_pdd_record.
        """
        fetch_calls = self._run_range_backfill(monkeypatch, ledger_ok=True)

        assert len(fetch_calls) == 1, (
            f"expected exactly 1 git fetch for a 2-issue range backfill, got {len(fetch_calls)}"
        )
        out = capsys.readouterr().out
        assert "issue #500: would replace row (cycle_id='cid-500')" in out
        assert "issue #501: would write new row" in out

    def test_range_backfill_reads_per_issue_when_the_ledger_cannot_be_read(
        self, monkeypatch, capsys,
    ):
        """A failed single read is not an empty ledger: the backfill falls back to the
        per-issue read (1 failed pre-load + 1 fetch per issue), as it did before."""
        fetch_calls = self._run_range_backfill(monkeypatch, ledger_ok=False)

        assert len(fetch_calls) == 3
        assert "reading it once per issue instead" in capsys.readouterr().err

    def test_backfill_one_issue_preloaded_existing_record_replaced(self, monkeypatch):
        """R2: when pdd_records is supplied, existing record is used without a git fetch."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(502, _VALID_BODY)
        known: set = set()

        existing_cycle_id = str(uuid.uuid5(CYCLE_ID_NAMESPACE, "pdd-measurements/issue-502"))
        existing_ts = "2026-11-01T08:00:00Z"
        pdd_records_map = {
            502: {
                "record_type": "pdd_measurements",
                "github_issue_number": 502,
                "cycle_id": existing_cycle_id,
                "timestamp_start": existing_ts,
                "timestamp_end": existing_ts,
            }
        }

        fetch_calls: list = []
        replace_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response(_IN_RANGE_CREATED_AT)
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                fetch_calls.append(cmd)
                return MagicMock(returncode=0)
            if isinstance(cmd, list) and "replace-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    replace_calls.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="replaced", stderr="")
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(
                    issue, known, from_date, to_date, {}, pdd_records=pdd_records_map,
                )

        assert result is True
        assert fetch_calls == [], "no per-issue git fetch when pdd_records is preloaded"
        assert len(replace_calls) == 1
        assert replace_calls[0]["cycle_id"] == existing_cycle_id
        assert replace_calls[0]["timestamp_start"] == existing_ts

    def test_backfill_one_issue_preloaded_no_record_appended(self, monkeypatch):
        """R2: when pdd_records has no entry for the issue, a new row is appended."""
        monkeypatch.setenv("REPO", "owner/repo")
        issue = _make_approved_issue(503, _VALID_BODY)
        known: set = set()

        pdd_records_map: dict = {}
        append_calls: list = []

        def side_effect(cmd, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["gh", "api"] and "comments" in str(cmd):
                return _make_comments_response(_IN_RANGE_CREATED_AT)
            if isinstance(cmd, list) and cmd[:2] == ["git", "fetch"]:
                return MagicMock(returncode=1)
            if isinstance(cmd, list) and "append-metrics-record.sh" in str(cmd):
                record_path = cmd[-1]
                with open(record_path) as f:
                    append_calls.append(json.loads(f.read().strip()))
                return MagicMock(returncode=0, stdout="appended", stderr="")
            return MagicMock(returncode=0)

        import datetime as _dt
        from_date = _dt.date.fromisoformat(_RANGE_FROM)
        to_date = _dt.date.fromisoformat(_RANGE_TO)

        with patch("calculate_pdd_measurements.subprocess.run", side_effect=side_effect):
            with patch("os.path.isfile", return_value=True):
                result = _backfill_one_issue(
                    issue, known, from_date, to_date, {}, pdd_records=pdd_records_map,
                )

        assert result is True
        assert len(append_calls) == 1
        assert append_calls[0]["github_issue_number"] == 503


class TestReplaceMetricsRecordScriptPath:
    def test_ignores_ai_agile_root_pointed_at_the_consuming_repo(self, monkeypatch, tmp_path):
        """Regression: replace-metrics-record.sh lives only in this submodule,
        like append-metrics-record.sh, so it must resolve relative to this file
        and never under AI_AGILE_ROOT (the consuming repo's root)."""
        from calculate_pdd_measurements import _replace_metrics_record
        import calculate_pdd_measurements as m

        monkeypatch.setenv("AI_AGILE_ROOT", str(tmp_path))

        captured_cmd: list = []

        def fake_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return MagicMock(returncode=0, stdout="replaced", stderr="")

        with patch.object(m.subprocess, "run", side_effect=fake_run):
            _replace_metrics_record({"agent_id": "x", "github_issue_number": 1})

        expected_script = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(m.__file__))),
            "scripts", "replace-metrics-record.sh",
        )
        assert captured_cmd[1] == expected_script
        assert not captured_cmd[1].startswith(str(tmp_path))
