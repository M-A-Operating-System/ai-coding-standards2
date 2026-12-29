"""Tests for pipeline/validate_cases.py (issue #904).

Realises the Gherkin scenarios in
docs/features/case-identity-validator-pipeline-validate-cases-py-and-ci.md:

  Scenario: Validator rejects a scenario with no @id: tag
    -> TestIdTag.test_no_id_tag_rejected

  Scenario: Validator rejects a scenario with more than one @id: tag
    -> TestIdTag.test_multiple_id_tags_rejected

  Scenario: Validator rejects a non-kebab-case scenario ID
    -> TestIdTag.test_non_kebab_case_id_rejected

  Scenario: Validator rejects duplicate scenario IDs within a file
    -> TestIdTag.test_duplicate_ids_in_file_rejected

  Scenario: Validator rejects a scenario outline whose examples table has no row column
    -> TestOutlineRows.test_no_row_column_rejected

  Scenario: Validator rejects an outline row with an empty row key
    -> TestOutlineRows.test_empty_row_value_rejected

  Scenario: Validator rejects duplicate row keys within a scenario outline
    -> TestOutlineRows.test_duplicate_row_keys_rejected

  Scenario: Validator rejects a feature file in a folder with an invalid capability ID
    -> TestFolderName.test_invalid_folder_name_rejected

  Scenario: Validator rejects a feature file whose file name is not kebab-case
    -> TestFolderName.test_invalid_file_stem_rejected
       (TestFolderName.test_underscore_file_stem_rejected covers underscores)

  Scenario: Validator rejects modification of a base-branch scenario ID
    -> TestBaseBranch.test_changed_id_rejected

  Scenario: Validator permits removal of a base-branch scenario ID listed in retired-ids.yaml
    -> TestBaseBranch.test_removal_in_retired_yaml_permitted

  Scenario: Validator rejects removal of a base-branch scenario ID not listed in retired-ids.yaml
    -> TestBaseBranch.test_removal_not_in_retired_yaml_rejected

  Scenario: Validator rejects deletion of a base-branch feature file whose IDs are not retired
    -> TestBaseBranch.test_deleted_file_ids_rejected

  Scenario: Validator rejects reuse of a retired scenario ID
    -> TestRetiredIds.test_retired_id_reuse_rejected

  Scenario: CI pipeline fails when validate_cases.py reports a violation
    -> TestMainCli.test_main_exits_nonzero_on_violation

  Scenario: All compliant feature files pass validation with no violations reported
    -> TestCompliant.test_valid_file_passes
    -> TestMainCli.test_main_exits_zero_on_valid_file
"""

import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from validate_cases import (
    _extract_ids,
    _load_retired_ids,
    check_base_branch,
    check_file,
    check_retired_id_reuse,
)


def _write_feature(tmp_path: Path, rel_path: str, content: str) -> str:
    full = tmp_path / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(textwrap.dedent(content), encoding="utf-8")
    return str(full)


class TestFolderName:
    def test_invalid_folder_name_rejected(self, tmp_path):
        """Scenario: Validator rejects a feature file in a folder with an invalid capability ID.

        A folder named 'InvalidFolder' (uppercase) causes a validation error.
        """
        path = _write_feature(tmp_path, "InvalidFolder/feature.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert any("not a valid kebab-case capability ID" in e for e in errors)
        assert any("InvalidFolder" in e for e in errors)

    def test_underscore_folder_name_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "my_capability/feature.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert any("not a valid kebab-case capability ID" in e for e in errors)

    def test_valid_folder_name_accepted(self, tmp_path):
        path = _write_feature(tmp_path, "valid-capability/feature.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert not any("capability ID" in e for e in errors)

    def test_invalid_file_stem_rejected(self, tmp_path):
        """Feature level of case ID must be kebab-case (STD-PROC-034 'every level').

        A file named MyFeature.feature has a non-kebab stem and must be rejected.
        """
        path = _write_feature(tmp_path, "cap/MyFeature.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert any("not a valid kebab-case feature ID" in e for e in errors)
        assert any("MyFeature" in e for e in errors)

    def test_underscore_file_stem_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "cap/my_feature.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert any("not a valid kebab-case feature ID" in e for e in errors)

    def test_valid_file_stem_accepted(self, tmp_path):
        path = _write_feature(tmp_path, "cap/valid-feature-123.feature", """\
            Feature: X
              @id:some-scenario
              Scenario: A
                Given step
        """)
        errors = check_file(path)
        assert not any("feature ID" in e for e in errors)


class TestIdTag:
    def test_no_id_tag_rejected(self, tmp_path):
        """Scenario: Validator rejects a scenario with no @id: tag."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @some-other-tag
              Scenario: No id tag
                Given step
        """)
        errors = check_file(path)
        assert any("no @id: tag" in e for e in errors)

    def test_no_tags_at_all_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              Scenario: Tagless
                Given step
        """)
        errors = check_file(path)
        assert any("no @id: tag" in e for e in errors)

    def test_multiple_id_tags_rejected(self, tmp_path):
        """Scenario: Validator rejects a scenario with more than one @id: tag."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:first-id
              @id:second-id
              Scenario: Two id tags
                Given step
        """)
        errors = check_file(path)
        assert any("2 @id: tags" in e for e in errors)

    def test_non_kebab_case_id_rejected(self, tmp_path):
        """Scenario: Validator rejects a non-kebab-case scenario ID."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:NotKebab
              Scenario: Uppercase id
                Given step
        """)
        errors = check_file(path)
        assert any("not kebab-case" in e for e in errors)

    def test_underscore_id_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:has_underscore
              Scenario: Underscore id
                Given step
        """)
        errors = check_file(path)
        assert any("not kebab-case" in e for e in errors)

    def test_consecutive_hyphens_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:double--hyphen
              Scenario: Double hyphen
                Given step
        """)
        errors = check_file(path)
        assert any("not kebab-case" in e for e in errors)

    def test_duplicate_ids_in_file_rejected(self, tmp_path):
        """Scenario: Validator rejects duplicate scenario IDs within a file."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:same-id
              Scenario: First
                Given step

              @id:same-id
              Scenario: Second
                Given step
        """)
        errors = check_file(path)
        assert any("duplicate @id:" in e and "same-id" in e for e in errors)

    def test_valid_id_accepted(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:valid-kebab-123
              Scenario: OK
                Given step
        """)
        errors = check_file(path)
        assert errors == []


class TestOutlineRows:
    def test_no_row_column_rejected(self, tmp_path):
        """Scenario: Validator rejects a scenario outline whose examples table has no row column."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | value |
                  | a     |
        """)
        errors = check_file(path)
        assert any("no 'row' column" in e for e in errors)

    def test_empty_row_value_rejected(self, tmp_path):
        """Scenario: Validator rejects an outline row with an empty row key."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | row | value |
                  |     | a     |
        """)
        errors = check_file(path)
        assert any("'row' column value must not be empty" in e for e in errors)

    def test_duplicate_row_keys_rejected(self, tmp_path):
        """Scenario: Validator rejects duplicate row keys within a scenario outline."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | row   | value |
                  | alpha | a     |
                  | alpha | b     |
        """)
        errors = check_file(path)
        assert any("duplicate row key" in e and "alpha" in e for e in errors)

    def test_duplicate_row_keys_across_examples_blocks_rejected(self, tmp_path):
        """Row keys are unique within the whole outline, not only within one Examples block."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples: first block
                  | row   | value |
                  | first | a     |

                Examples: second block
                  | row   | value |
                  | first | b     |
        """)
        errors = check_file(path)
        assert any("duplicate row key" in e and "first" in e for e in errors)

    def test_non_kebab_row_value_rejected(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | row       | value |
                  | NotKebab  | a     |
        """)
        errors = check_file(path)
        assert any("not kebab-case" in e for e in errors)

    def test_valid_outline_accepted(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:outline-id
              Scenario Outline: Outline
                Given <value>

                Examples:
                  | row   | value |
                  | first | a     |
                  | second | b    |
        """)
        errors = check_file(path)
        assert errors == []


class TestBaseBranch:
    def _make_git_show(self, responses: dict):
        """Return a mock for subprocess.run that serves git show responses."""
        def _run(cmd, **kwargs):
            if cmd[0] == "git" and cmd[1] == "show":
                ref_path = cmd[2]
                content = responses.get(ref_path)
                if content is not None:
                    result = subprocess.CompletedProcess(cmd, 0)
                    result.stdout = content
                    result.stderr = ""
                    return result
            result = subprocess.CompletedProcess(cmd, 128)
            result.stdout = ""
            result.stderr = "not found"
            return result
        return _run

    def _make_git_mock(self, show_responses: dict, ls_tree_paths: list):
        """Return a mock for subprocess.run that serves git show and git ls-tree."""
        def _run(cmd, **kwargs):
            if cmd[0] == "git" and cmd[1] == "show":
                ref_path = cmd[2]
                content = show_responses.get(ref_path)
                if content is not None:
                    result = subprocess.CompletedProcess(cmd, 0)
                    result.stdout = content
                    result.stderr = ""
                    return result
            elif cmd[0] == "git" and cmd[1] == "ls-tree":
                result = subprocess.CompletedProcess(cmd, 0)
                result.stdout = "\n".join(ls_tree_paths)
                result.stderr = ""
                return result
            result = subprocess.CompletedProcess(cmd, 128)
            result.stdout = ""
            result.stderr = "not found"
            return result
        return _run

    def test_changed_id_rejected(self, tmp_path):
        """Scenario: Validator rejects modification of a base-branch scenario ID.

        The file on the base branch has @id:old-id; the working branch changed it
        to @id:new-id. The validator reports old-id as removed without retirement.
        """
        rel = "cap/feat.feature"
        path = _write_feature(tmp_path, rel, """\
            Feature: X
              @id:new-id
              Scenario: Renamed
                Given step
        """)
        base_content = textwrap.dedent("""\
            Feature: X
              @id:old-id
              Scenario: Original
                Given step
        """)
        mock_run = self._make_git_show({f"origin/main:{rel}": base_content})
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([path], "origin/main", set(), tmp_path)
        assert any("old-id" in e for e in errors)
        assert any("removed or changed" in e for e in errors)

    def test_removal_in_retired_yaml_permitted(self, tmp_path):
        """Scenario: Validator permits removal of a base-branch scenario ID listed in retired-ids.yaml."""
        rel = "cap/feat.feature"
        path = _write_feature(tmp_path, rel, """\
            Feature: X
              @id:kept-id
              Scenario: Kept
                Given step
        """)
        base_content = textwrap.dedent("""\
            Feature: X
              @id:kept-id
              Scenario: Kept
                Given step

              @id:retired-id
              Scenario: Retired
                Given step
        """)
        mock_run = self._make_git_show({f"origin/main:{rel}": base_content})
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([path], "origin/main", {"retired-id"}, tmp_path)
        assert not any("retired-id" in e for e in errors)

    def test_removal_not_in_retired_yaml_rejected(self, tmp_path):
        """Scenario: Validator rejects removal of a base-branch scenario ID not listed in retired-ids.yaml."""
        rel = "cap/feat.feature"
        path = _write_feature(tmp_path, rel, """\
            Feature: X
              @id:kept-id
              Scenario: Kept
                Given step
        """)
        base_content = textwrap.dedent("""\
            Feature: X
              @id:kept-id
              Scenario: Kept
                Given step

              @id:removed-id
              Scenario: Removed
                Given step
        """)
        mock_run = self._make_git_show({f"origin/main:{rel}": base_content})
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([path], "origin/main", set(), tmp_path)
        assert any("removed-id" in e for e in errors)
        assert any("not listed in _retired-ids.yaml" in e for e in errors)

    def test_new_file_no_base_comparison(self, tmp_path):
        """A file with no base-branch counterpart has no immutability findings."""
        rel = "cap/new-file.feature"
        path = _write_feature(tmp_path, rel, """\
            Feature: X
              @id:brand-new
              Scenario: New
                Given step
        """)
        mock_run = self._make_git_show({})
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([path], "origin/main", set(), tmp_path)
        assert errors == []

    def test_unchanged_ids_accepted(self, tmp_path):
        """When IDs on the base branch are all present on the working branch, no errors."""
        rel = "cap/feat.feature"
        content = textwrap.dedent("""\
            Feature: X
              @id:stable-id
              Scenario: Stable
                Given step
        """)
        path = _write_feature(tmp_path, rel, content)
        mock_run = self._make_git_show({f"origin/main:{rel}": content})
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([path], "origin/main", set(), tmp_path)
        assert errors == []

    def test_deleted_file_ids_rejected(self, tmp_path):
        """Scenario: Validator rejects deletion of a base-branch feature file whose IDs are not retired.

        A file present on the base branch but absent from the working branch has
        its IDs reported as removed without retirement.
        """
        kept_rel = "cap/keep.feature"
        deleted_rel = "cap/deleted.feature"
        kept_content = textwrap.dedent("""\
            Feature: X
              @id:kept-id
              Scenario: Kept
                Given step
        """)
        deleted_content = textwrap.dedent("""\
            Feature: Y
              @id:deleted-id
              Scenario: Was here
                Given step
        """)
        kept_path = _write_feature(tmp_path, kept_rel, kept_content)
        mock_run = self._make_git_mock(
            show_responses={
                f"origin/main:{kept_rel}": kept_content,
                f"origin/main:{deleted_rel}": deleted_content,
            },
            ls_tree_paths=[kept_rel, deleted_rel],
        )
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([kept_path], "origin/main", set(), tmp_path)
        assert any("deleted-id" in e for e in errors)
        assert any("file deleted" in e for e in errors)

    def test_targeted_subset_does_not_report_other_files_as_deleted(self, tmp_path):
        """A base-branch file that still exists on disk is not 'deleted' just because it was not passed."""
        checked_rel = "cap/checked.feature"
        other_rel = "cap/other.feature"
        content = textwrap.dedent("""\
            Feature: X
              @id:stable-id
              Scenario: Stable
                Given step
        """)
        checked_path = _write_feature(tmp_path, checked_rel, content)
        _write_feature(tmp_path, other_rel, content)
        mock_run = self._make_git_mock(
            show_responses={
                f"origin/main:{checked_rel}": content,
                f"origin/main:{other_rel}": content,
            },
            ls_tree_paths=[checked_rel, other_rel],
        )
        with patch("subprocess.run", side_effect=mock_run):
            errors = check_base_branch([checked_path], "origin/main", set(), tmp_path)
        assert errors == []


class TestEmptyIdTag:
    def test_extract_ids_ignores_empty_id_value(self):
        """A bare '@id:' never becomes a base-branch ID that could be reported as removed."""
        text = textwrap.dedent("""\
            Feature: X
              @id:
              Scenario: Empty id
                Given step

              @id:real-id
              Scenario: Real id
                Given step
        """)
        assert _extract_ids(text) == {"real-id"}

    def test_empty_id_value_reports_empty_value(self, tmp_path):
        """A bare '@id:' tag is reported as an empty value, as the loader reports it."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:
              Scenario: Empty id
                Given step
        """)
        errors = check_file(path)
        assert any("@id: tag has an empty value" in e for e in errors)
        assert not any("not kebab-case" in e and "@id:" in e for e in errors)


class TestRetiredIds:
    def test_retired_ids_file_must_be_a_list(self, tmp_path):
        """A _retired-ids.yaml that is not a YAML list fails loudly, not as an empty set."""
        path = tmp_path / "_retired-ids.yaml"
        path.write_text("cap/feat/old-id: gone\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc_info:
            _load_retired_ids(path)
        assert "must be a YAML list" in str(exc_info.value)
        assert str(path) in str(exc_info.value)

    def test_retired_ids_list_is_loaded(self, tmp_path):
        path = tmp_path / "_retired-ids.yaml"
        path.write_text("- cap/feat/old-id\n- cap/feat/older-id\n", encoding="utf-8")
        assert _load_retired_ids(path) == {"cap/feat/old-id", "cap/feat/older-id"}

    def test_missing_retired_ids_file_is_empty(self, tmp_path):
        assert _load_retired_ids(tmp_path / "_retired-ids.yaml") == set()

    def test_retired_id_reuse_rejected(self, tmp_path):
        """Scenario: Validator rejects reuse of a retired scenario ID."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:retired-scenario
              Scenario: Reuses a retired id
                Given step
        """)
        errors = check_retired_id_reuse([path], {"retired-scenario"})
        assert any("retired-scenario" in e for e in errors)
        assert any("retired" in e for e in errors)

    def test_non_retired_id_accepted(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:active-id
              Scenario: Active
                Given step
        """)
        errors = check_retired_id_reuse([path], {"retired-id"})
        assert errors == []

    def test_no_retired_ids_no_errors(self, tmp_path):
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:some-id
              Scenario: X
                Given step
        """)
        errors = check_retired_id_reuse([path], set())
        assert errors == []


class TestCompliant:
    def test_valid_file_passes(self, tmp_path):
        """Scenario: All compliant feature files pass validation with no violations reported."""
        path = _write_feature(tmp_path, "my-capability/my-feature.feature", """\
            Feature: Compliant feature

              @id:plain-scenario
              Scenario: A plain scenario
                Given a precondition
                When an action
                Then a result

              @id:outline-scenario
              Scenario Outline: An outline
                Given a <value>
                When an action
                Then a result

                Examples:
                  | row   | value |
                  | first | a     |
                  | second | b    |
        """)
        errors = check_file(path)
        assert errors == []

    def test_existing_feature_files_pass(self):
        """All pre-existing feature files in docs/features/ comply with STD-PROC-034."""
        root = Path(__file__).parent.parent
        features_dir = root / "docs" / "features"
        feature_files = list(features_dir.rglob("*.feature"))
        assert feature_files, "Expected at least one pre-existing feature file"
        all_errors: list[str] = []
        for path in feature_files:
            all_errors += check_file(str(path))
        assert all_errors == [], f"Pre-existing files have violations:\n" + "\n".join(all_errors)


class TestMainCli:
    """Scenario: CI pipeline fails when validate_cases.py reports a violation.

    Tests that the main() entry point exits non-zero on violations and zero on
    clean files, proving the CI job will fail when validate_cases.py finds a
    violation.
    """

    _SCRIPT = str(Path(__file__).parent.parent / "pipeline" / "validate_cases.py")

    def test_main_exits_nonzero_on_violation(self, tmp_path):
        """Scenario: CI pipeline fails when validate_cases.py reports a violation."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              Scenario: No id tag
                Given step
        """)
        result = subprocess.run(
            [sys.executable, self._SCRIPT, str(path), "--skip-base-check"],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0

    def test_main_exits_zero_on_valid_file(self, tmp_path):
        """Scenario: All compliant feature files pass validation with no violations reported."""
        path = _write_feature(tmp_path, "cap/feat.feature", """\
            Feature: X
              @id:valid-id
              Scenario: OK
                Given step
        """)
        result = subprocess.run(
            [sys.executable, self._SCRIPT, str(path), "--skip-base-check"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
