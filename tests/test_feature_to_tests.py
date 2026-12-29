"""Tests for pipeline/feature_to_tests.py (issue #896, step 3.1).

Covers the acceptance scenarios from the PRD:
  R5/R6: valid feature files -> case inventory published
  R7:    invalid Gherkin -> blocked
  R8:    duplicate case ID -> blocked
  R9:    no cases -> completes with note
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from feature_files import FeatureFileError
from feature_to_tests import compile_inventory


def _write_feature(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


class TestCompileInventory:
    def test_valid_feature_with_pending_scenario(self, tmp_path):
        """R5/R6: valid approved feature files produce a case inventory."""
        feature = _write_feature(
            tmp_path / "cap" / "feat.feature",
            """\
            Feature: Example

              @pending
              @id:my-scenario
              Scenario: A pending scenario
                Given something
                When something happens
                Then something is observed
            """,
        )

        inv = compile_inventory(
            [str(feature)],
            root=str(tmp_path),
            revision="abc123",
        )

        assert inv["revision"] == "abc123"
        assert "cap/feat/my-scenario" in inv["cases"]
        assert "cap/feat/my-scenario" in inv["pending"]
        assert str(feature) in inv["files"]

    def test_non_pending_scenario_not_in_pending_list(self, tmp_path):
        """A scenario without @pending is in cases but not pending."""
        feature = _write_feature(
            tmp_path / "cap" / "feat.feature",
            """\
            Feature: Example

              @id:built-scenario
              Scenario: An already-built scenario
                Given something
                When something happens
                Then something is observed
            """,
        )

        inv = compile_inventory([str(feature)], root=str(tmp_path))

        assert "cap/feat/built-scenario" in inv["cases"]
        assert inv["pending"] == []

    def test_no_feature_files_gives_empty_inventory(self):
        """R9: no feature files -> empty inventory (no cases)."""
        inv = compile_inventory([], root="/irrelevant")

        assert inv["files"] == []
        assert inv["cases"] == []
        assert inv["pending"] == []

    def test_invalid_gherkin_raises_error(self, tmp_path):
        """R7: invalid Gherkin (parse error) blocks with a named reason."""
        feature = _write_feature(
            tmp_path / "cap" / "bad.feature",
            # A Scenario without a Feature: header causes a Gherkin ParserError.
            "Scenario: orphan scenario\n  Given something\n",
        )

        with pytest.raises(FeatureFileError):
            compile_inventory([str(feature)], root=str(tmp_path))

    def test_duplicate_case_id_raises_error(self, tmp_path):
        """R8: duplicate case ID blocks with a named reason."""
        feature = _write_feature(
            tmp_path / "cap" / "dupe.feature",
            """\
            Feature: Duplicates

              @id:same-id
              Scenario: First scenario
                Given something
                When something happens
                Then something is observed

              @id:same-id
              Scenario: Second scenario with duplicate id
                Given something else
                When something else happens
                Then something else is observed
            """,
        )

        with pytest.raises(FeatureFileError):
            compile_inventory([str(feature)], root=str(tmp_path))

    def test_outline_with_pending_produces_pending_rows(self, tmp_path):
        """Scenario Outline rows inherit @pending from the outline tag."""
        feature = _write_feature(
            tmp_path / "cap" / "outline.feature",
            """\
            Feature: Outlines

              @pending
              @id:my-outline
              Scenario Outline: An outline
                Given a <value>
                When something happens
                Then something is observed

                Examples:
                  | row   | value |
                  | first | foo   |
                  | second| bar   |
            """,
        )

        inv = compile_inventory([str(feature)], root=str(tmp_path))

        assert "cap/outline/my-outline/first" in inv["pending"]
        assert "cap/outline/my-outline/second" in inv["pending"]
        assert len(inv["pending"]) == 2

    def test_multiple_files_combined(self, tmp_path):
        """Multiple feature files are all included in the inventory."""
        f1 = _write_feature(
            tmp_path / "cap" / "feat-a.feature",
            """\
            Feature: A

              @pending
              @id:scenario-a
              Scenario: A
                Given something
                When something happens
                Then something is observed
            """,
        )
        f2 = _write_feature(
            tmp_path / "cap" / "feat-b.feature",
            """\
            Feature: B

              @pending
              @id:scenario-b
              Scenario: B
                Given something
                When something happens
                Then something is observed
            """,
        )

        inv = compile_inventory([str(f1), str(f2)], root=str(tmp_path))

        assert "cap/feat-a/scenario-a" in inv["pending"]
        assert "cap/feat-b/scenario-b" in inv["pending"]
        assert len(inv["pending"]) == 2


class TestMainCLI:
    """Test the command-line interface of feature_to_tests.py."""

    def test_cli_valid_file_outputs_json(self, tmp_path, monkeypatch):
        """The CLI outputs valid JSON for a valid feature file."""
        import subprocess
        import sys

        feature = _write_feature(
            tmp_path / "cap" / "feat.feature",
            """\
            Feature: Example

              @pending
              @id:cli-scenario
              Scenario: CLI scenario
                Given something
                When something happens
                Then something is observed
            """,
        )

        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).parent.parent / "pipeline" / "feature_to_tests.py"),
                "--root",
                str(tmp_path),
                str(feature),
            ],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0
        inv = json.loads(result.stdout)
        assert "cap/feat/cli-scenario" in inv["pending"]

    def test_cli_invalid_gherkin_exits_1(self, tmp_path):
        """The CLI exits 1 and prints to stderr for invalid Gherkin."""
        import subprocess
        import sys

        feature = _write_feature(
            tmp_path / "cap" / "bad.feature",
            # A Scenario without a Feature: header causes a Gherkin ParserError.
            "Scenario: orphan scenario\n  Given something\n",
        )

        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).parent.parent / "pipeline" / "feature_to_tests.py"),
                "--root",
                str(tmp_path),
                str(feature),
            ],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 1
        assert result.stderr.strip()

    def test_cli_no_files_outputs_empty_inventory(self, tmp_path):
        """The CLI outputs an empty inventory when no files are given."""
        import subprocess
        import sys

        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).parent.parent / "pipeline" / "feature_to_tests.py"),
                "--root",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0
        inv = json.loads(result.stdout)
        assert inv["cases"] == []
        assert inv["pending"] == []
