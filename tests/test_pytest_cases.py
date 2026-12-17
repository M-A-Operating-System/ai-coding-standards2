"""
Unit tests for pipeline/pytest_cases.py.

Covers:
  - plain scenario with @id: tag: case ID recorded as JUnit property
  - scenario outline with several Examples rows: row-qualified case IDs
  - pending scenario with @id: and @pending: handled normally (no failure)
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest_plugins = ["pytester"]

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))

from pytest_cases import (
    _get_id_marker_value,
    _get_row,
    _id_values_in_file,
    build_case_id,
)

_PIPELINE_DIR = str(Path(__file__).parent.parent / "pipeline")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _make_marker(name):
    return SimpleNamespace(name=name)


def _make_item(marker_names, params=None):
    """Create a minimal item-like object with the given marker names."""
    markers = [_make_marker(n) for n in marker_names]
    item = SimpleNamespace(
        nodeid="tests/test_foo.py::test_foo",
        user_properties=[],
        callspec=SimpleNamespace(params=params) if params is not None else None,
        function=None,
    )
    item.iter_markers = lambda: iter(markers)
    return item


def _write_feature(pytester, rel_path, id_tag):
    """Create a minimal feature file at docs/features/{rel_path}."""
    full = pytester.path / "docs" / "features" / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(
        f"Feature: Test\n  {id_tag}\n  Scenario: test\n    Given ...\n"
    )


def _make_conftest(pytester, marker_assignments):
    """Write a conftest.py that loads the plugin and applies marker assignments.

    marker_assignments is a list of (fn_name_substr, marker_names, row_or_None).
    """
    lines = [
        f"import sys",
        f"sys.path.insert(0, r'{_PIPELINE_DIR}')",
        "pytest_plugins = ['pytest_cases']",
        "",
        "import pytest",
        "",
        "def pytest_collection_modifyitems(items):",
        "    for item in items:",
    ]
    for fn_substr, marker_names, row in marker_assignments:
        lines.append(f"        if {fn_substr!r} in item.name:")
        for name in marker_names:
            # add_marker accepts a string; it creates Mark(name, (), {}) internally
            lines.append(f"            item.add_marker({name!r})")
        if row is not None:
            lines.extend([
                f"            class _CS:",
                f"                params = {{'row': {row!r}}}",
                f"            item.callspec = _CS()",
            ])
    pytester.makeconftest("\n".join(lines))


# ---------------------------------------------------------------------------
# _get_id_marker_value
# ---------------------------------------------------------------------------

class TestGetIdMarkerValue:
    def test_plain_scenario(self):
        item = _make_item(["product", "id:valid-credentials"])
        assert _get_id_marker_value(item) == "valid-credentials"

    def test_no_id_marker_returns_none(self):
        item = _make_item(["product", "pending"])
        assert _get_id_marker_value(item) is None

    def test_pending_scenario_still_has_id(self):
        item = _make_item(["product", "id:mfa", "pending"])
        assert _get_id_marker_value(item) == "mfa"


# ---------------------------------------------------------------------------
# _get_row
# ---------------------------------------------------------------------------

class TestGetRow:
    def test_outline_row_param(self):
        item = _make_item(["product", "id:read-by-visibility"], params={"row": "opt-in"})
        assert _get_row(item) == "opt-in"

    def test_no_callspec_returns_none(self):
        item = _make_item(["product", "id:plain"])
        assert _get_row(item) is None

    def test_no_row_key_in_params(self):
        item = _make_item(["product", "id:other"], params={"other_col": "x"})
        assert _get_row(item) is None


# ---------------------------------------------------------------------------
# _id_values_in_file
# ---------------------------------------------------------------------------

class TestIdValuesInFile:
    def test_extracts_multiple_ids(self, tmp_path):
        fp = tmp_path / "test.feature"
        fp.write_text(
            "Feature: Test\n"
            "  @id:first-case\n"
            "  Scenario: first\n"
            "  @id:second-case\n"
            "  Scenario: second\n"
        )
        assert _id_values_in_file(fp) == ["first-case", "second-case"]

    def test_outline_id(self, tmp_path):
        fp = tmp_path / "test.feature"
        fp.write_text(
            "Feature: Outline\n"
            "  @id:read-by-visibility\n"
            "  Scenario Outline: ...\n"
        )
        assert _id_values_in_file(fp) == ["read-by-visibility"]

    def test_pending_tag_not_extracted(self, tmp_path):
        fp = tmp_path / "test.feature"
        fp.write_text("Feature: T\n  @pending @id:my-case\n  Scenario: ...\n")
        assert _id_values_in_file(fp) == ["my-case"]


# ---------------------------------------------------------------------------
# build_case_id -- plain scenario
# ---------------------------------------------------------------------------

class TestBuildCaseIdPlain:
    def test_plain_scenario(self, tmp_path):
        """Plain scenario: ID is capability/feature/scenario."""
        feat_root = tmp_path / "docs" / "features"
        feat_dir = feat_root / "auth"
        feat_dir.mkdir(parents=True)
        fp = feat_dir / "login.feature"
        fp.write_text("Feature: Login\n  @id:valid-credentials\n  Scenario: ...\n")

        id_map = {"valid-credentials": [fp]}
        item = _make_item(["product", "id:valid-credentials"])

        assert build_case_id(item, feat_root, id_map) == "auth/login/valid-credentials"

    def test_no_id_marker_returns_none(self, tmp_path):
        feat_root = tmp_path / "docs" / "features"
        feat_root.mkdir(parents=True)
        item = _make_item(["product"])
        assert build_case_id(item, feat_root, {}) is None


# ---------------------------------------------------------------------------
# build_case_id -- scenario outline with several Examples rows
# ---------------------------------------------------------------------------

class TestBuildCaseIdOutline:
    def test_first_examples_row(self, tmp_path):
        """First row of an Examples block."""
        feat_root, fp, id_map = _outline_fixture(tmp_path)
        item = _make_item(
            ["product", "id:read-by-visibility"], params={"row": "opt-in"}
        )
        assert build_case_id(item, feat_root, id_map) == "auth/login/read-by-visibility/opt-in"

    def test_second_examples_row(self, tmp_path):
        """Second row of the same Examples block."""
        feat_root, fp, id_map = _outline_fixture(tmp_path)
        item = _make_item(
            ["product", "id:read-by-visibility"], params={"row": "opt-out"}
        )
        assert build_case_id(item, feat_root, id_map) == "auth/login/read-by-visibility/opt-out"

    def test_third_examples_row(self, tmp_path):
        """Row from a second Examples block."""
        feat_root, fp, id_map = _outline_fixture(tmp_path)
        item = _make_item(
            ["product", "id:read-by-visibility"], params={"row": "inherited"}
        )
        assert build_case_id(item, feat_root, id_map) == "auth/login/read-by-visibility/inherited"


def _outline_fixture(tmp_path):
    feat_root = tmp_path / "docs" / "features"
    feat_dir = feat_root / "auth"
    feat_dir.mkdir(parents=True)
    fp = feat_dir / "login.feature"
    fp.write_text(
        "Feature: Login\n"
        "  @id:read-by-visibility\n"
        "  Scenario Outline: Visibility\n"
        "    Given ...\n"
        "    Examples: Explicit\n"
        "      | row     |\n"
        "      | opt-in  |\n"
        "      | opt-out |\n"
        "    Examples: Inherited\n"
        "      | row       |\n"
        "      | inherited |\n"
    )
    return feat_root, fp, {"read-by-visibility": [fp]}


# ---------------------------------------------------------------------------
# build_case_id -- pending scenario
# ---------------------------------------------------------------------------

class TestBuildCaseIdPending:
    def test_pending_scenario_has_case_id(self, tmp_path):
        """Pending scenario with @id: still gets its case ID; no failure here."""
        feat_root = tmp_path / "docs" / "features"
        feat_dir = feat_root / "auth"
        feat_dir.mkdir(parents=True)
        fp = feat_dir / "login.feature"
        fp.write_text(
            "Feature: Login\n"
            "  @id:mfa\n"
            "  @pending\n"
            "  Scenario: MFA login\n"
        )

        id_map = {"mfa": [fp]}
        item = _make_item(["product", "id:mfa", "pending"])

        assert build_case_id(item, feat_root, id_map) == "auth/login/mfa"


# ---------------------------------------------------------------------------
# plugin integration via pytester
# ---------------------------------------------------------------------------

def test_plugin_records_case_id_for_plain_scenario(pytester):
    """The plugin records the case ID as a JUnit property for a plain product test."""
    _write_feature(pytester, "auth/login.feature", "@id:valid-credentials")
    _make_conftest(
        pytester,
        [("test_valid", ["product", "id:valid-credentials"], None)],
    )
    pytester.makepyfile("def test_valid(): pass")

    result = pytester.runpytest("--junit-xml=report.xml")
    result.assert_outcomes(passed=1)
    report = (pytester.path / "report.xml").read_text()
    assert "auth/login/valid-credentials" in report


def test_plugin_records_case_id_with_row(pytester):
    """The plugin records a row-qualified case ID for an outline item."""
    _write_feature(pytester, "auth/login.feature", "@id:read-by-visibility")
    _make_conftest(
        pytester,
        [("test_outline_opt_in", ["product", "id:read-by-visibility"], "opt-in")],
    )
    pytester.makepyfile("def test_outline_opt_in(): pass")

    result = pytester.runpytest("--junit-xml=report.xml")
    result.assert_outcomes(passed=1)
    report = (pytester.path / "report.xml").read_text()
    assert "auth/login/read-by-visibility/opt-in" in report


def test_plugin_pending_scenario_has_case_id(pytester):
    """A pending product test (with @id: and @pending) is not an error."""
    _write_feature(pytester, "auth/login.feature", "@id:mfa")
    _make_conftest(
        pytester,
        [("test_mfa", ["product", "id:mfa", "pending"], None)],
    )
    pytester.makepyfile("def test_mfa(): pass")

    result = pytester.runpytest("-v")
    result.assert_outcomes(passed=1)


def _load_plugin(pytester):
    """Write a conftest that only loads the plugin, with no marker assignments."""
    pytester.makeconftest(
        f"import sys\nsys.path.insert(0, r'{_PIPELINE_DIR}')\npytest_plugins = ['pytest_cases']\n"
    )


_STRICT_MODULE = (
    "import pytest\n"
    "@getattr(pytest.mark, 'id:strict-case')\n"
    "def test_strict(): pass\n"
)


def test_plugin_registers_id_markers_for_strict_markers(pytester):
    """An @id: marker found in a feature file is registered, so --strict-markers passes."""
    _write_feature(pytester, "auth/login.feature", "@id:strict-case")
    _load_plugin(pytester)
    pytester.makepyfile(_STRICT_MODULE)

    result = pytester.runpytest("--strict-markers")
    result.assert_outcomes(passed=1)


def test_unregistered_id_marker_fails_strict_markers(pytester):
    """Control: with no feature file declaring the id, --strict-markers rejects the marker."""
    _load_plugin(pytester)
    pytester.makepyfile(_STRICT_MODULE.replace("strict-case", "never-declared"))

    result = pytester.runpytest("--strict-markers")
    assert result.ret != 0


def test_case_id_runs_a_pending_case_despite_the_pending_filter(pytester):
    """--case-id overrides -m "not pending": a named pending case still runs."""
    _write_feature(pytester, "auth/login.feature", "@id:mfa")
    _make_conftest(
        pytester,
        [("test_mfa", ["product", "id:mfa", "pending"], None)],
    )
    pytester.makepyfile("def test_mfa(): pass")

    result = pytester.runpytest("-m", "not pending", "--case-id", "auth/login/mfa")
    result.assert_outcomes(passed=1)


def test_pending_filter_still_excludes_without_case_id(pytester):
    """Without --case-id, -m "not pending" deselects the pending case."""
    _write_feature(pytester, "auth/login.feature", "@id:mfa")
    _make_conftest(
        pytester,
        [("test_mfa", ["product", "id:mfa", "pending"], None)],
    )
    pytester.makepyfile("def test_mfa(): pass")

    result = pytester.runpytest("-m", "not pending")
    result.assert_outcomes(passed=0, deselected=1)


def test_same_id_in_two_feature_files_is_ambiguous_without_a_scenario_path(pytester):
    """An @id: only has to be unique within its file; an item that cannot say which file fails loudly."""
    _write_feature(pytester, "auth/login.feature", "@id:shared-id")
    _write_feature(pytester, "auth/register.feature", "@id:shared-id")
    _make_conftest(pytester, [("test_shared", ["product", "id:shared-id"], None)])
    pytester.makepyfile("def test_shared(): pass")

    result = pytester.runpytest("-v")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*declared in several feature files*"])


def test_case_id_runs_exactly_the_named_case_and_no_other_test(pytester):
    """--case-id also deselects tests that are not product tests."""
    _write_feature(pytester, "auth/login.feature", "@id:valid-credentials")
    _make_conftest(
        pytester,
        [("test_valid_credentials", ["product", "id:valid-credentials"], None)],
    )
    pytester.makepyfile(
        test_mixed="def test_valid_credentials(): pass\ndef test_ordinary_unit(): pass\n"
    )

    result = pytester.runpytest("--case-id", "auth/login/valid-credentials")
    result.assert_outcomes(passed=1, deselected=1)


def test_case_id_with_an_untagged_product_test_still_fails_the_run(pytester):
    """--case-id must not hide a product test that has no @id: tag."""
    _write_feature(pytester, "auth/login.feature", "@id:valid-credentials")
    _make_conftest(
        pytester,
        [
            ("test_valid_credentials", ["product", "id:valid-credentials"], None),
            ("test_no_id", ["product"], None),
        ],
    )
    pytester.makepyfile(
        test_two="def test_valid_credentials(): pass\ndef test_no_id(): pass\n"
    )

    result = pytester.runpytest("--case-id", "auth/login/valid-credentials")
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*no @id: tag*"])


def test_case_id_is_repeatable_and_deselects_the_rest(pytester):
    """Two --case-id values run both named cases; a third case and an ordinary test are deselected."""
    _write_feature(pytester, "auth/login.feature", "@id:valid-credentials")
    _write_feature(pytester, "auth/register.feature", "@id:new-user")
    _write_feature(pytester, "auth/logout.feature", "@id:sign-out")
    _make_conftest(
        pytester,
        [
            ("test_valid_credentials", ["product", "id:valid-credentials"], None),
            ("test_new_user", ["product", "id:new-user"], None),
            ("test_sign_out", ["product", "id:sign-out"], None),
        ],
    )
    pytester.makepyfile(
        test_many=(
            "def test_valid_credentials(): pass\n"
            "def test_new_user(): pass\n"
            "def test_sign_out(): pass\n"
            "def test_ordinary_unit(): pass\n"
        )
    )

    result = pytester.runpytest(
        "--case-id", "auth/login/valid-credentials", "--case-id", "auth/register/new-user"
    )
    result.assert_outcomes(passed=2, deselected=2)


def test_plugin_fails_product_test_without_id(pytester):
    """A product test with no @id: tag causes the run to exit non-zero."""
    _make_conftest(pytester, [("test_no_id", ["product"], None)])
    pytester.makepyfile("def test_no_id(): pass")

    result = pytester.runpytest("-v")
    # pytest.fail() in setup phase appears as an ERROR, not FAILED
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*no @id: tag*"])


def test_case_id_option_filters_items(pytester):
    """--case-id runs only the named test; the other is deselected."""
    _write_feature(pytester, "auth/login.feature", "@id:valid-credentials")
    _write_feature(pytester, "auth/register.feature", "@id:new-user")
    _make_conftest(
        pytester,
        [
            ("test_valid_credentials", ["product", "id:valid-credentials"], None),
            ("test_new_user", ["product", "id:new-user"], None),
        ],
    )
    pytester.makepyfile(
        test_multi="def test_valid_credentials(): pass\ndef test_new_user(): pass\n"
    )

    result = pytester.runpytest("--case-id", "auth/login/valid-credentials", "-v")
    result.assert_outcomes(passed=1, deselected=1)
