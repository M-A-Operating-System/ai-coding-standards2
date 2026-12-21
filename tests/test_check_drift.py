"""Unit tests for pipeline/check_drift.py (issue #895).

Realises the Gherkin scenarios in docs/features/testing.md:

  Scenario: Drift detected when non-pending scenario has no passing result
    -> TestDrift.test_non_pending_scenario_with_no_result_is_drift

  Scenario: Failing test result for a non-pending scenario is reported as drift
    -> TestDrift.test_non_pending_scenario_with_failing_result_is_drift

  Scenario: Orphan test detected when product test realizes no scenario
    -> TestOrphan.test_product_test_with_no_scenario_is_orphan

  Scenario: Unit tests are excluded from drift and orphan checks
    -> TestUnitTestExclusion.test_unit_test_not_reported_as_orphan

  Scenario: No drift when all non-pending scenarios have passing results and all tests map to scenarios
    -> TestClean.test_clean_run_exits_zero
"""

import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))

from check_drift import check_drift


def _write_feature(features_dir: Path, capability: str, feature: str, content: str) -> Path:
    cap_dir = features_dir / capability
    cap_dir.mkdir(parents=True, exist_ok=True)
    path = cap_dir / f"{feature}.feature"
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def _write_junit(tmp_path: Path, cases: list[dict]) -> Path:
    """Write a minimal JUnit XML file.

    Each entry in cases is a dict with:
      - case_id (str or None): if None, no case_id property (unit test)
      - status: 'pass', 'fail', 'error', or 'skip'
    """
    testcase_lines = []
    for i, case in enumerate(cases):
        case_id = case.get("case_id")
        status = case.get("status", "pass")

        props = ""
        if case_id is not None:
            props = (
                f"      <properties>"
                f"<property name=\"case_id\" value=\"{case_id}\"/>"
                f"</properties>"
            )

        if status == "pass":
            inner = props
        elif status == "fail":
            inner = f"{props}<failure message=\"assert\">details</failure>"
        elif status == "error":
            inner = f"{props}<error message=\"err\">details</error>"
        elif status == "skip":
            inner = f"{props}<skipped/>"
        else:
            inner = props

        testcase_lines.append(
            f"    <testcase classname=\"tests.test_x\" name=\"test_{i}\">{inner}</testcase>"
        )

    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<testsuites>"
        "<testsuite name=\"pytest\">"
        + "".join(testcase_lines)
        + "</testsuite></testsuites>"
    )
    path = tmp_path / "results.xml"
    path.write_text(xml, encoding="utf-8")
    return path


class TestDrift:
    def test_non_pending_scenario_with_no_result_is_drift(self, tmp_path):
        """A non-pending scenario with no matching result is reported as drift."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [])  # no product tests at all
        failures = check_drift(features_dir, junit)
        assert any("drift" in f and "auth/login/valid-credentials" in f for f in failures)

    def test_non_pending_scenario_with_failing_result_is_drift(self, tmp_path):
        """A non-pending scenario whose test result is a failure is reported as drift."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "fail"},
        ])
        failures = check_drift(features_dir, junit)
        assert any("drift" in f and "auth/login/valid-credentials" in f for f in failures)

    def test_non_pending_scenario_with_skipped_result_is_drift(self, tmp_path):
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "skip"},
        ])
        failures = check_drift(features_dir, junit)
        assert any("drift" in f and "auth/login/valid-credentials" in f for f in failures)

    def test_pending_scenario_is_not_drift(self, tmp_path):
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              @pending
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [])
        failures = check_drift(features_dir, junit)
        assert not any("drift" in f for f in failures)

    def test_pending_outline_rows_are_not_drift(self, tmp_path):
        """Rows of a @pending Scenario Outline are excluded from drift (feature_files.py:112)."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:modes
              @pending
              Scenario Outline: Access mode
                Given a <mode> user

                Examples:
                  | row   | mode  |
                  | basic | basic |
                  | admin | admin |
        """)
        junit = _write_junit(tmp_path, [])  # no results at all
        failures = check_drift(features_dir, junit)
        assert not any("drift" in f for f in failures)


class TestOrphan:
    def test_product_test_with_no_scenario_is_orphan(self, tmp_path):
        """A product test whose case_id matches no scenario is an orphan."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "pass"},
            {"case_id": "auth/login/nonexistent-scenario", "status": "pass"},
        ])
        failures = check_drift(features_dir, junit)
        assert any("orphan" in f and "auth/login/nonexistent-scenario" in f for f in failures)

    def test_known_product_test_is_not_orphan(self, tmp_path):
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "pass"},
        ])
        failures = check_drift(features_dir, junit)
        assert not any("orphan" in f for f in failures)


class TestUnitTestExclusion:
    def test_unit_test_not_reported_as_orphan(self, tmp_path):
        """A test with no case_id property is a unit test and is not checked."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        # Unit test has no case_id; product test maps to the known scenario
        junit = _write_junit(tmp_path, [
            {"case_id": None, "status": "pass"},  # unit test
            {"case_id": "auth/login/valid-credentials", "status": "pass"},
        ])
        failures = check_drift(features_dir, junit)
        assert not failures


class TestClean:
    def test_clean_run_exits_zero(self, tmp_path):
        """When all non-pending scenarios pass and all tests map to scenarios, no failures."""
        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
              @id:future-work
              @pending
              Scenario: Future work
                Given something
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "pass"},
        ])
        failures = check_drift(features_dir, junit)
        assert not failures


class TestMainCli:
    def test_main_exits_nonzero_on_drift(self, tmp_path):
        """main() exits with status 1 when drift is detected."""
        from check_drift import main

        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:missing-test
              Scenario: No test written for this
                Given a user
        """)
        junit = _write_junit(tmp_path, [])
        with pytest.raises(SystemExit) as exc_info:
            main([
                "--junit", str(junit),
                "--features", str(features_dir),
            ])
        assert exc_info.value.code == 1

    def test_main_exits_zero_on_clean_run(self, tmp_path, capsys):
        from check_drift import main

        features_dir = tmp_path / "features"
        _write_feature(features_dir, "auth", "login", """\
            Feature: Login
              @id:valid-credentials
              Scenario: Valid credentials
                Given a user
        """)
        junit = _write_junit(tmp_path, [
            {"case_id": "auth/login/valid-credentials", "status": "pass"},
        ])
        main([
            "--junit", str(junit),
            "--features", str(features_dir),
        ])
        out = capsys.readouterr().out
        assert "ok" in out

    def test_main_exits_nonzero_on_missing_junit(self, tmp_path):
        from check_drift import main

        features_dir = tmp_path / "features"
        features_dir.mkdir()
        with pytest.raises(SystemExit) as exc_info:
            main([
                "--junit", str(tmp_path / "nonexistent.xml"),
                "--features", str(features_dir),
            ])
        assert exc_info.value.code != 0

    def test_main_exits_nonzero_on_malformed_junit(self, tmp_path, capsys):
        """Malformed JUnit XML produces a clean error message, not a traceback."""
        from check_drift import main

        features_dir = tmp_path / "features"
        features_dir.mkdir()
        bad_xml = tmp_path / "bad.xml"
        bad_xml.write_text("<testsuites><broken", encoding="utf-8")
        with pytest.raises(SystemExit) as exc_info:
            main([
                "--junit", str(bad_xml),
                "--features", str(features_dir),
            ])
        assert exc_info.value.code != 0
        err = capsys.readouterr().err
        assert "malformed" in err
