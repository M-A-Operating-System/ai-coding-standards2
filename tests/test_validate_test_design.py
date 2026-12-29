"""Tests for pipeline/validate_test_design.py (issue #896, step 3.4).

Covers the acceptance scenarios from the PRD:
  R10/R20: delivered case missing from feature files -> blocked
  R11:     step resolves to no entry / >1 entry -> blocked
  R12:     pending cases run by case ID, overriding @pending exclusion
  R13/R14: setup failure -> review (return to test-writer)
  R13/R15: new-behaviour case does not fail with assertion failure -> review
  R13:     unreadable response / fixture failure / unavailable -> review
  R16:     records observed and expected values for failing assertions
  R17:     removes @pending from exactly delivered cases on success
  R18/R19: refuses to commit when diff touches non-pending lines
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from validate_test_design import (
    BaselineResult,
    DesignError,
    ReviewError,
    _case_is_pending,
    _remove_pending_for_scenario,
    check_diff_only_pending_lines,
    load_all_cases,
    remove_pending_from_cases,
    validate_baseline_results,
    verify_delivered_cases_present,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def _feature(tmp_path: Path, scenarios: list[tuple[str, bool]]) -> Path:
    """Write a minimal .feature file with the given (id, pending) scenario pairs."""
    lines = ["Feature: Test feature\n"]
    for sid, pending in scenarios:
        if pending:
            lines.append("  @pending\n")
        lines.append(f"  @id:{sid}\n")
        lines.append(f"  Scenario: {sid}\n")
        lines.append("    Given something\n")
        lines.append("    When something happens\n")
        lines.append("    Then something is observed\n")
        lines.append("\n")
    path = tmp_path / "cap" / "feat.feature"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# verify_delivered_cases_present (R10 / R20)
# ---------------------------------------------------------------------------

class TestVerifyDeliveredCasesPresent:
    def test_all_present_raises_nothing(self, tmp_path):
        """R10: when every delivered case is in the feature files, no error."""
        path = _feature(tmp_path, [("my-case", True)])
        cases = load_all_cases([path], tmp_path)
        verify_delivered_cases_present(["cap/feat/my-case"], cases)  # No exception.

    def test_missing_case_raises_design_error(self, tmp_path):
        """R10/R20: a delivered case that is not in the feature files blocks."""
        path = _feature(tmp_path, [("other-case", True)])
        cases = load_all_cases([path], tmp_path)
        with pytest.raises(DesignError, match="missing-case"):
            verify_delivered_cases_present(["cap/feat/missing-case"], cases)


# ---------------------------------------------------------------------------
# validate_baseline_results (R13 / R14 / R15)
# ---------------------------------------------------------------------------

class TestValidateBaselineResults:
    def test_all_assertion_failures_raises_nothing(self):
        """All new-behaviour cases fail on baseline with assertion failures -- OK."""
        results = [
            BaselineResult("cap/feat/case-a", BaselineResult.ASSERTION_FAILURE),
            BaselineResult("cap/feat/case-b", BaselineResult.ASSERTION_FAILURE),
        ]
        validate_baseline_results(results)  # No exception.

    def test_pass_on_baseline_raises_review_error(self):
        """R15: a new-behaviour case that PASSES on the baseline returns to test-writer."""
        results = [BaselineResult("cap/feat/case-a", BaselineResult.PASS)]
        with pytest.raises(ReviewError, match="passed on the baseline"):
            validate_baseline_results(results)

    def test_setup_failure_raises_review_error(self):
        """R14: a setup failure returns to test-writer."""
        results = [BaselineResult("cap/feat/case-a", BaselineResult.SETUP_FAILURE)]
        with pytest.raises(ReviewError, match="setup_failure"):
            validate_baseline_results(results)

    def test_unreadable_response_raises_review_error(self):
        """R13: an unreadable response returns to test-writer."""
        results = [
            BaselineResult("cap/feat/case-a", BaselineResult.UNREADABLE_RESPONSE)
        ]
        with pytest.raises(ReviewError, match="unreadable_response"):
            validate_baseline_results(results)

    def test_error_raises_review_error(self):
        """R13: a generic error returns to test-writer."""
        results = [BaselineResult("cap/feat/case-a", BaselineResult.ERROR)]
        with pytest.raises(ReviewError, match="error"):
            validate_baseline_results(results)

    def test_mixed_assertion_and_other_raises_on_first_non_assertion(self):
        """When one result is not assertion_failure, ReviewError is raised."""
        results = [
            BaselineResult("cap/feat/case-a", BaselineResult.ASSERTION_FAILURE),
            BaselineResult("cap/feat/case-b", BaselineResult.SETUP_FAILURE),
        ]
        with pytest.raises(ReviewError):
            validate_baseline_results(results)


# ---------------------------------------------------------------------------
# BaselineResult values (R16)
# ---------------------------------------------------------------------------

class TestBaselineResultValues:
    def test_assertion_failure_records_observed_and_expected(self):
        """R16: assertion failures carry observed and expected values."""
        result = BaselineResult(
            "cap/feat/my-case",
            BaselineResult.ASSERTION_FAILURE,
            observed="404",
            expected="200",
        )
        d = result.to_dict()
        assert d["observed"] == "404"
        assert d["expected"] == "200"
        assert d["result_type"] == BaselineResult.ASSERTION_FAILURE

    def test_non_assertion_result_has_none_values(self):
        """Non-assertion results have None for observed/expected."""
        result = BaselineResult("cap/feat/case", BaselineResult.SETUP_FAILURE)
        d = result.to_dict()
        assert d["observed"] is None
        assert d["expected"] is None


# ---------------------------------------------------------------------------
# remove_pending_from_cases (R17)
# ---------------------------------------------------------------------------

class TestRemovePendingFromCases:
    def test_removes_pending_from_delivered_scenario(self, tmp_path):
        """R17: @pending is removed from exactly the delivered cases."""
        path = _feature(tmp_path, [("my-case", True), ("other-case", True)])
        cases = load_all_cases([path], tmp_path)
        updates = remove_pending_from_cases(["cap/feat/my-case"], cases)

        new_text = updates[path]
        # @pending removed before my-case but kept for other-case.
        assert "@id:my-case" in new_text
        assert "@id:other-case" in new_text
        # Count @pending occurrences.
        import re
        pending_lines = [l for l in new_text.splitlines() if re.match(r"\s*@pending\s*$", l)]
        assert len(pending_lines) == 1  # Only other-case still has @pending.

    def test_does_not_touch_non_delivered_cases(self, tmp_path):
        """Only the delivered cases have @pending removed."""
        path = _feature(tmp_path, [("case-a", True), ("case-b", True)])
        cases = load_all_cases([path], tmp_path)
        updates = remove_pending_from_cases(["cap/feat/case-a"], cases)

        new_text = updates[path]
        lines = new_text.splitlines()
        # case-b's @pending should still be there.
        pending_before_case_b = False
        for i, line in enumerate(lines):
            if "@id:case-b" in line:
                for j in range(max(0, i - 3), i):
                    if "@pending" in lines[j]:
                        pending_before_case_b = True
        assert pending_before_case_b

    def test_no_pending_scenario_no_update(self, tmp_path):
        """When no case has @pending, no files are updated."""
        path = _feature(tmp_path, [("built-case", False)])
        cases = load_all_cases([path], tmp_path)
        updates = remove_pending_from_cases(["cap/feat/built-case"], cases)
        assert updates == {}

    def test_multiple_delivered_cases_all_removed(self, tmp_path):
        """All delivered pending cases have @pending removed."""
        path = _feature(
            tmp_path,
            [("case-a", True), ("case-b", True), ("case-c", False)],
        )
        cases = load_all_cases([path], tmp_path)
        updates = remove_pending_from_cases(
            ["cap/feat/case-a", "cap/feat/case-b"], cases
        )

        new_text = updates[path]
        import re
        pending_lines = [l for l in new_text.splitlines() if re.match(r"\s*@pending\s*$", l)]
        assert len(pending_lines) == 0  # Both pending cases were delivered.


# ---------------------------------------------------------------------------
# _remove_pending_for_scenario (unit tests)
# ---------------------------------------------------------------------------

class TestRemovePendingForScenario:
    def test_removes_only_the_matching_scenario(self):
        text = textwrap.dedent("""\
            Feature: Test

              @pending
              @id:case-a
              Scenario: A
                Given something
                When something happens
                Then something is observed

              @pending
              @id:case-b
              Scenario: B
                Given something
                When something happens
                Then something is observed
        """)
        result = _remove_pending_for_scenario(text, "cap/feat/case-a")
        lines = result.splitlines()
        pending_before_case_a = any(
            "@pending" in lines[i]
            for i in range(len(lines))
            if "@id:case-a" in lines[min(i + 1, len(lines) - 1)]
        )
        assert not pending_before_case_a
        assert "@pending" in result  # case-b's @pending still there

    def test_prefix_id_does_not_remove_wrong_pending(self):
        """Delivering 'case-a' must not remove @pending from 'case-ab' (prefix collision)."""
        text = textwrap.dedent("""\
            Feature: Test

              @pending
              @id:case-a
              Scenario: A
                Given something

              @pending
              @id:case-ab
              Scenario: AB
                Given something
        """)
        result = _remove_pending_for_scenario(text, "cap/feat/case-a")
        assert result.count("@pending") == 1  # case-ab's @pending must survive


# ---------------------------------------------------------------------------
# check_diff_only_pending_lines (R18 / R19)
# ---------------------------------------------------------------------------

class TestCheckDiffOnlyPendingLines:
    def test_clean_diff_returns_none(self, tmp_path):
        """When only @pending lines changed, check returns None."""
        import subprocess
        # Set up a minimal git repo.
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=tmp_path, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=tmp_path, check=True, capture_output=True,
        )

        feat = tmp_path / "feat.feature"
        feat.write_text("Feature: Test\n  @pending\n  @id:case-a\n")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True
        )

        # Remove @pending (the only change).
        feat.write_text("Feature: Test\n  @id:case-a\n")
        result = check_diff_only_pending_lines(tmp_path, [feat])
        assert result is None

    def test_non_pending_change_returns_error(self, tmp_path):
        """R18/R19: when non-@pending lines changed, an error is returned."""
        import subprocess
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=tmp_path, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=tmp_path, check=True, capture_output=True,
        )

        feat = tmp_path / "feat.feature"
        feat.write_text("Feature: Test\n  @pending\n  @id:case-a\n  Scenario: A\n")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True
        )

        # Modify both @pending and the scenario line.
        feat.write_text("Feature: Test\n  @id:case-a\n  Scenario: B renamed\n")
        result = check_diff_only_pending_lines(tmp_path, [feat])
        assert result is not None
        assert "non-@pending" in result


# ---------------------------------------------------------------------------
# Adoption check (RV-001): scripts/test.sh absent -> complete cleanly
# ---------------------------------------------------------------------------

class TestAdoptionCheck:
    def test_no_test_sh_exits_complete(self, tmp_path, capsys):
        """When scripts/test.sh is absent, main() completes cleanly with no action."""
        import sys
        from validate_test_design import main

        # Repo root with docs/features/ present but no scripts/test.sh.
        (tmp_path / "docs" / "features").mkdir(parents=True)

        old_argv = sys.argv
        sys.argv = ["validate_test_design.py", "--repo-root", str(tmp_path)]
        try:
            rc = main()
        finally:
            sys.argv = old_argv

        import json
        captured = capsys.readouterr()
        result = json.loads(captured.out)
        assert rc == 0
        assert result["outcome"] == "complete"
        assert "not adopted" in result["summary"]

    def test_no_steps_catalogue_exits_complete(self, tmp_path, capsys):
        """scripts/test.sh and docs/features/ present but no _steps/ -> not adopted."""
        import json
        import sys
        from validate_test_design import main

        (tmp_path / "docs" / "features").mkdir(parents=True)
        (tmp_path / "scripts").mkdir()
        (tmp_path / "scripts" / "test.sh").write_text("#!/bin/bash\n")

        old_argv = sys.argv
        sys.argv = ["validate_test_design.py", "--repo-root", str(tmp_path)]
        try:
            rc = main()
        finally:
            sys.argv = old_argv

        result = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert result["outcome"] == "complete"
        assert "not adopted" in result["summary"]


# ---------------------------------------------------------------------------
# Baseline isolation: cases run in a throwaway worktree, not the main tree
# ---------------------------------------------------------------------------

class TestBaselineWorktree:
    def _git_repo(self, tmp_path):
        import subprocess
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        (tmp_path / "scripts").mkdir()
        script = tmp_path / "scripts" / "test.sh"
        script.write_text(
            "#!/usr/bin/env bash\n"
            "echo ran-in-$(pwd) > side-effect.txt\n"
            "exit 0\n"
        )
        script.chmod(0o755)
        subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
             "commit", "-q", "-m", "init"],
            check=True,
        )

    def test_side_effects_stay_out_of_the_main_tree(self, tmp_path):
        from validate_test_design import run_cases_on_baseline
        self._git_repo(tmp_path)
        results = run_cases_on_baseline(["a/b/c"], tmp_path)
        assert results[0].result_type == "pass"
        assert not (tmp_path / "side-effect.txt").exists()

    def test_worktree_is_removed_afterwards(self, tmp_path):
        import subprocess
        from validate_test_design import run_cases_on_baseline
        self._git_repo(tmp_path)
        run_cases_on_baseline(["a/b/c"], tmp_path)
        listing = subprocess.run(
            ["git", "-C", str(tmp_path), "worktree", "list"],
            capture_output=True, text=True, check=True,
        ).stdout.strip().splitlines()
        assert len(listing) == 1

    def test_directory_that_is_not_a_repository_runs_in_place(self, tmp_path):
        from validate_test_design import run_cases_on_baseline
        (tmp_path / "scripts").mkdir()
        script = tmp_path / "scripts" / "test.sh"
        script.write_text("#!/usr/bin/env bash\nexit 0\n")
        script.chmod(0o755)
        results = run_cases_on_baseline(["a/b/c"], tmp_path)
        assert results[0].result_type == "pass"


class TestClassifyFailureOrder:
    def test_assertion_error_wins_over_setup_wording(self):
        from validate_test_design import BaselineResult, _classify_failure
        output = "ERROR in test_setup_helpers\nAssertionError: assert 1 == 2\n"
        r = _classify_failure("a/b/c", output)
        assert r.result_type == BaselineResult.ASSERTION_FAILURE

    def test_setup_error_without_assertion_is_still_a_setup_failure(self):
        from validate_test_design import BaselineResult, _classify_failure
        r = _classify_failure("a/b/c", "ERROR at setup of test_x\nfixture 'db' error\n")
        assert r.result_type == BaselineResult.SETUP_FAILURE


class TestClassifyWithoutAssertion:
    def test_import_error_with_pytest_summary_is_not_an_assertion_failure(self):
        from validate_test_design import BaselineResult, _classify_failure
        output = (
            "E   ModuleNotFoundError: No module named 'x'\n"
            "FAILED tests/test_a.py::test_one - ModuleNotFoundError\n"
        )
        r = _classify_failure("a/b/c", output)
        assert r.result_type == BaselineResult.ERROR

    def test_pytest_assert_line_is_an_assertion_failure(self):
        from validate_test_design import BaselineResult, _classify_failure
        r = _classify_failure("a/b/c", "E   assert 1 == 2\nFAILED tests/test_a.py::t\n")
        assert r.result_type == BaselineResult.ASSERTION_FAILURE
        assert r.observed == "1"
        assert r.expected == "2"


class TestPendingRemovalWithManyTags:
    def test_pending_removed_when_id_is_the_sixth_tag(self):
        from validate_test_design import _next_tags_contain_id
        lines = ["@a\n", "@b\n", "@c\n", "@d\n", "@e\n", "@id:target\n", "Scenario: S\n"]
        assert _next_tags_contain_id(lines, 0, "target")

    def test_scan_stops_at_the_end_of_the_tag_block(self):
        from validate_test_design import _next_tags_contain_id
        lines = ["@a\n", "Scenario: S\n", "@id:target\n"]
        assert not _next_tags_contain_id(lines, 0, "target")
