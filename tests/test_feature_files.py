"""Tests for pipeline/feature_files.py (issue #903).

Realises the Gherkin scenarios in
docs/features/gherkin-feature-file-loader-pipeline-feature-files-py.md:

  Scenario: Parse plain scenario and return kebab-case case ID
    -> TestPlainScenario.test_plain_scenario_relative_path
       (TestPlainScenario.test_plain_scenario_case_id covers the absolute-path form)

  Scenario: Expand Scenario Outline rows using the row column value
    -> TestScenarioOutline.test_outline_row_expansion

  Scenario: Expand Scenario Outline with multiple Examples blocks
    -> TestScenarioOutline.test_multiple_examples_blocks

  Scenario: Derive case ID from @id: tag with scenario title absent from ID
    -> TestPlainScenario.test_title_not_in_case_id

  Scenario: Report file path and line number on parse error
    -> TestErrors.test_parse_error_names_file_and_line

  Scenario: Raise error when scenario has no @id: tag
    -> TestErrors.test_missing_id_tag_names_file_and_line
"""

import os
import textwrap

import pytest

from feature_files import FeatureFileError, parse_feature_file


def _write_feature(tmp_path, rel_path, content):
    """Write content to tmp_path / rel_path, creating parent dirs, and return the path."""
    full = tmp_path / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(textwrap.dedent(content), encoding="utf-8")
    return str(full.parent / full.name)


class TestRoot:
    def test_root_makes_absolute_path_ids_match_relative(self, tmp_path):
        """With root given, an absolute path yields capability/feature/scenario."""
        path = _write_feature(tmp_path, "docs/features/cap/feat.feature", """\
            Feature: Rooted

              @id:do-it
              Scenario: Title
                Given step
        """)
        cases = parse_feature_file(path, root=str(tmp_path / "docs" / "features"))
        assert [c["id"] for c in cases] == ["cap/feat/do-it"]

    def test_root_is_applied_to_outline_rows(self, tmp_path):
        path = _write_feature(tmp_path, "docs/features/cap/feat.feature", """\
            Feature: Rooted outline

              @id:modes
              Scenario Outline: Title
                Given <mode>

                Examples:
                  | row   | mode  |
                  | one   | a     |
                  | two   | b     |
        """)
        cases = parse_feature_file(path, root=str(tmp_path / "docs" / "features"))
        assert [c["id"] for c in cases] == ["cap/feat/modes/one", "cap/feat/modes/two"]

    def test_file_directly_under_root_has_no_capability(self, tmp_path):
        path = _write_feature(tmp_path, "docs/features/feat.feature", """\
            Feature: Top level

              @id:do-it
              Scenario: Title
                Given step
        """)
        cases = parse_feature_file(path, root=str(tmp_path / "docs" / "features"))
        assert [c["id"] for c in cases] == ["feat/do-it"]

    def test_file_outside_root_is_an_error_naming_the_file(self, tmp_path):
        path = _write_feature(tmp_path, "elsewhere/feat.feature", """\
            Feature: Outside

              @id:do-it
              Scenario: Title
                Given step
        """)
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(path, root=str(tmp_path / "docs" / "features"))
        assert path in str(exc_info.value)


class TestPlainScenario:
    def test_plain_scenario_case_id(self, tmp_path):
        """Scenario: Parse plain scenario and return kebab-case case ID.

        A file at capability/feature.feature with @id:do-the-thing yields
        exactly one case with ID capability/feature/do-the-thing.
        """
        path = _write_feature(tmp_path, "capability/feature.feature", """\
            Feature: My feature

              @id:do-the-thing
              Scenario: A human-readable title
                Given a precondition
                When an action
                Then a result
        """)
        cases = parse_feature_file(path, root=str(tmp_path))
        assert [c["id"] for c in cases] == ["capability/feature/do-the-thing"]

    def test_absolute_path_without_root_is_an_error(self, tmp_path):
        """An absolute path without a root would put the filesystem prefix in the ID."""
        path = _write_feature(tmp_path, "capability/feature.feature", """\
            Feature: My feature

              @id:do-the-thing
              Scenario: Title
                Given step
        """)
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(path)
        assert path in str(exc_info.value)
        assert "root" in str(exc_info.value)

    def test_plain_scenario_relative_path(self, tmp_path, monkeypatch):
        """PDD scenario: given path 'capability/feature.feature', ID is 'capability/feature/do-the-thing'.

        Passes the relative path form documented in the module and specified
        in the PDD acceptance scenario.
        """
        _write_feature(tmp_path, "capability/feature.feature", """\
            Feature: My feature

              @id:do-the-thing
              Scenario: Title
                Given step
        """)
        monkeypatch.chdir(tmp_path)
        cases = parse_feature_file("capability/feature.feature")
        assert len(cases) == 1
        assert cases[0]["id"] == "capability/feature/do-the-thing"

    def test_title_not_in_case_id(self, tmp_path):
        """Scenario: Derive case ID from @id: tag with scenario title absent from ID.

        The human-readable title does not appear anywhere in the case ID.
        """
        path = _write_feature(tmp_path, "capability/feature.feature", """\
            Feature: My feature

              @id:machine-id
              Scenario: A human-readable scenario title
                Given step
        """)
        cases = parse_feature_file(path, root=str(tmp_path))
        assert len(cases) == 1
        case_id = cases[0]["id"]
        assert "machine-id" in case_id
        assert "human-readable" not in case_id
        assert "A human-readable scenario title" not in case_id

    def test_multiple_plain_scenarios(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: Multi

              @id:first-case
              Scenario: First
                Given step

              @id:second-case
              Scenario: Second
                Given step
        """)
        cases = parse_feature_file(path, root=str(tmp_path))
        ids = [c["id"] for c in cases]
        assert any(i.endswith("cap/feat/first-case") for i in ids)
        assert any(i.endswith("cap/feat/second-case") for i in ids)


class TestScenarioOutline:
    def test_outline_row_expansion(self, tmp_path):
        """Scenario: Expand Scenario Outline rows using the row column value.

        One Examples table with a 'row' column containing 'first' and 'second'
        yields exactly two cases.
        """
        path = _write_feature(tmp_path, "capability/feature.feature", """\
            Feature: My feature

              @id:outline-case
              Scenario Outline: An outline
                Given a precondition with <value>
                When an action
                Then a result

                Examples:
                  | row    | value       |
                  | first  | first-value |
                  | second | second-value |
        """)
        cases = parse_feature_file(path, root=str(tmp_path))
        ids = [c["id"] for c in cases]
        assert len(cases) == 2
        assert any(i.endswith("outline-case/first") for i in ids)
        assert any(i.endswith("outline-case/second") for i in ids)

    def test_multiple_examples_blocks(self, tmp_path):
        """Scenario: Expand Scenario Outline with multiple Examples blocks.

        First block has 3 rows, second has 2 rows; result is 5 cases total.
        """
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: Multi block

              @id:multi-block
              Scenario Outline: Multiple blocks
                Given a <value>

                Examples:
                  | row   | value |
                  | alpha | a     |
                  | beta  | b     |
                  | gamma | c     |

                Examples:
                  | row   | value |
                  | delta | d     |
                  | epsilon | e   |
        """)
        cases = parse_feature_file(path, root=str(tmp_path))
        assert len(cases) == 5
        ids = [c["id"] for c in cases]
        assert any(i.endswith("multi-block/alpha") for i in ids)
        assert any(i.endswith("multi-block/beta") for i in ids)
        assert any(i.endswith("multi-block/gamma") for i in ids)
        assert any(i.endswith("multi-block/delta") for i in ids)
        assert any(i.endswith("multi-block/epsilon") for i in ids)

    def test_outline_empty_row_value_raises_error(self, tmp_path):
        """An empty value in the 'row' column raises FeatureFileError naming file and line."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: Empty row

              @id:empty-row
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | row | value |
                  |     | a     |
        """)
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(path)
        msg = str(exc_info.value)
        assert str(tmp_path / "cap" / "feat.feature") in msg
        assert "row" in msg.lower()

    def test_outline_no_row_column_raises_error(self, tmp_path):
        """An outline without a 'row' column raises FeatureFileError naming file and line."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: No row col

              @id:no-row
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | value |
                  | a     |
                  | b     |
        """)
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(path)
        msg = str(exc_info.value)
        assert str(tmp_path / "cap" / "feat.feature") in msg
        assert "row" in msg


class TestErrors:
    def test_parse_error_names_file_and_line(self, tmp_path):
        """Scenario: Report file path and line number on parse error.

        A syntax error at line 7 produces a FeatureFileError that names the
        file path and line 7.
        """
        content = (
            "Feature: Broken\n"
            "\n"
            "  Scenario: Has error\n"
            "    Given step one\n"
            "    When step two\n"
            "    Then step three\n"
            "  NotAKeyword: bad line\n"
        )
        path = tmp_path / "cap" / "broken.feature"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(str(path))

        msg = str(exc_info.value)
        assert str(path) in msg
        assert f"{path}:7:" in msg

    def test_missing_id_tag_names_file_and_line(self, tmp_path):
        """Scenario: Raise error when scenario has no @id: tag.

        A scenario at line 5 with no @id: tag raises FeatureFileError
        naming the file and line 5.
        """
        content = (
            "Feature: Missing tag\n"
            "\n"
            "\n"
            "  @some-other-tag\n"
            "  Scenario: No id tag\n"
            "    Given step\n"
        )
        path = tmp_path / "cap" / "missing.feature"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(str(path), root=str(tmp_path))

        msg = str(exc_info.value)
        assert f"{path}:5:" in msg

    def test_missing_id_tag_no_tags_at_all(self, tmp_path):
        """A scenario with no tags at all also raises FeatureFileError."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: No tags

              Scenario: Tagless
                Given step
        """)
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(path)
        msg = str(exc_info.value)
        assert str(tmp_path / "cap" / "feat.feature") in msg

    def test_empty_id_tag_value_raises_error(self, tmp_path):
        """An @id: tag with nothing after the colon raises FeatureFileError."""
        content = (
            "Feature: Empty id\n"
            "\n"
            "  @id:\n"
            "  Scenario: Empty tag value\n"
            "    Given step\n"
        )
        path = tmp_path / "cap" / "empty.feature"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        with pytest.raises(FeatureFileError) as exc_info:
            parse_feature_file(str(path))
        msg = str(exc_info.value)
        assert str(path) in msg
        assert "empty" in msg.lower()

    def test_file_not_found_raises_os_error(self, tmp_path):
        with pytest.raises(OSError):
            parse_feature_file(str(tmp_path / "nonexistent.feature"))
