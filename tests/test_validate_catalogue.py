"""Tests for pipeline/validate_catalogue.py (issue #892).

Covers each rejection scenario from
docs/features/product-verification/step-catalogue.feature and the acceptance
criteria in issue #892:

  Scenario: Reject duplicate phrase across capability and shared catalogue
    -> TestLoader.test_duplicate_phrase_rejected

  Scenario: Reject catalogue entry that fails schema validation (missing field)
    -> TestLoader.test_missing_required_field_rejected

  Scenario: Reject catalogue entry that fails schema validation (invalid role)
    -> TestLoader.test_invalid_role_rejected

  Scenario: Reject code-backed catalogue entry without a stated reason
    -> TestLoader.test_code_backed_without_reason_rejected

  Scenario: Reject scenario step with no matching catalogue entry
    -> TestValidator.test_unknown_step_rejected

  Scenario: Reject scenario step matching more than one catalogue entry
    -> TestValidator.test_ambiguous_step_rejected

  Scenario: Reject scenario step whose kind has no registered executor
    -> TestValidator.test_no_executor_rejected

  Scenario: Select role from step keyword
    -> TestValidator.test_role_from_keyword

  Scenario: And and But inherit the previous step role
    -> TestValidator.test_and_but_inherit_role

  Scenario: Reject scenario outline row whose substituted value fails type validation
    -> TestValidator.test_outline_row_type_mismatch_rejected

  Scenario: Reject Then step whose oracle has an empty expected value
    -> TestValidator.test_empty_oracle_expected_rejected

  Scenario: Reject scenario with no Then step
    -> TestValidator.test_no_then_step_rejected

  Scenario: Reject Then step whose oracle kind is not in the closed set
    -> TestValidator.test_invalid_oracle_compare_rejected

  Scenario: Report single-use phrases without failing validation
    -> TestSingleUse.test_single_use_phrase_reported

  Scenario: Exit zero when every step matches exactly one catalogue entry
    -> TestMainCli.test_valid_feature_file_exits_zero
    -> TestMainCli.test_invalid_feature_file_exits_nonzero
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from validate_catalogue import (
    CatalogueError,
    CatalogueEntry,
    VALID_ORACLES,
    _load_schema,
    load_catalogue_file,
    load_catalogue,
    validate_feature_file,
    phrase_to_regex,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write(tmp_path: Path, rel: str, content: str) -> Path:
    """Write content (auto-dedented) to tmp_path / rel and return the path."""
    full = tmp_path / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(textwrap.dedent(content), encoding="utf-8")
    return full


def _catalogue_yaml(entries: list[dict]) -> str:
    """Render a minimal YAML catalogue string from a list of dicts."""
    import yaml
    return yaml.dump(entries, default_flow_style=False, allow_unicode=True)


def _minimal_entry(
    phrase: str = "a step",
    role: str = "precondition",
    kind: str = "test",
    description: str = "A test step.",
    **kwargs,
) -> dict:
    entry = {
        "phrase": phrase,
        "role": role,
        "kind": kind,
        "description": description,
    }
    entry.update(kwargs)
    return entry


def _observation_entry(phrase: str, compare: str = "equals", expected: str = "ok") -> dict:
    return _minimal_entry(
        phrase=phrase,
        role="observation",
        oracle={"observable": "result", "compare": compare, "expected": expected},
    )


def _write_catalogue(tmp_path: Path, rel: str, entries: list[dict]) -> Path:
    return _write(tmp_path, rel, _catalogue_yaml(entries))


SCHEMA = None


def _schema():
    global SCHEMA
    if SCHEMA is None:
        SCHEMA = _load_schema()
    return SCHEMA


def _write_feature(tmp_path: Path, rel: str, scenarios: str) -> Path:
    content = "Feature: Test\n\n" + textwrap.dedent(scenarios)
    return _write(tmp_path, rel, content)


# ---------------------------------------------------------------------------
# TestLoader - catalogue loading and schema validation
# ---------------------------------------------------------------------------

class TestLoader:
    def test_missing_required_field_rejected(self, tmp_path):
        """Scenario: Reject catalogue entry that fails schema validation (missing field)."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            {"role": "precondition", "kind": "test", "description": "No phrase."},
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue_file(f, _schema())
        msg = str(exc.value)
        assert str(f) in msg
        assert "phrase" in msg

    def test_invalid_role_rejected(self, tmp_path):
        """Scenario: Reject catalogue entry that fails schema validation (invalid role)."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(phrase="a step", role="unknown_role"),
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue_file(f, _schema())
        msg = str(exc.value)
        assert str(f) in msg
        assert "unknown_role" in msg or "role" in msg

    def test_valid_entry_loads(self, tmp_path):
        """A well-formed entry loads without error."""
        f = _write_catalogue(tmp_path, "cat.yaml", [_minimal_entry()])
        entries = load_catalogue_file(f, _schema())
        assert len(entries) == 1
        assert entries[0].phrase == "a step"

    def test_observation_entry_loads_with_oracle(self, tmp_path):
        """An observation entry with oracle loads without error."""
        f = _write_catalogue(tmp_path, "cat.yaml", [_observation_entry("it passes")])
        entries = load_catalogue_file(f, _schema())
        assert len(entries) == 1

    def test_observation_without_oracle_rejected(self, tmp_path):
        """An observation entry with no oracle is rejected at load time."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(phrase="it passes", role="observation"),
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue_file(f, _schema())
        assert "observation has no oracle" in str(exc.value)

    def test_code_backed_without_reason_rejected(self, tmp_path):
        """Scenario: Reject code-backed catalogue entry without a stated reason."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(code_backed={"function": "do_step"}),
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue_file(f, _schema())
        msg = str(exc.value)
        assert str(f) in msg
        assert "reason" in msg

    def test_code_backed_with_reason_loads(self, tmp_path):
        """A code-backed entry with a reason loads without error."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(code_backed={"function": "do_step", "reason": "needs special logic"}),
        ])
        entries = load_catalogue_file(f, _schema())
        assert entries[0].code_backed["reason"] == "needs special logic"

    def test_duplicate_phrase_rejected(self, tmp_path):
        """Scenario: Reject duplicate phrase across capability and shared catalogue."""
        shared_steps = tmp_path / "_steps"
        shared_steps.mkdir()
        cap_steps = tmp_path / "cap" / "_steps"
        cap_steps.mkdir(parents=True)

        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([_minimal_entry(phrase="the step")]))
        _write(tmp_path, "cap/_steps/kind.yaml", _catalogue_yaml([_minimal_entry(phrase="the step")]))

        with pytest.raises(CatalogueError) as exc:
            load_catalogue(tmp_path, "cap", _schema())
        msg = str(exc.value)
        assert "the step" in msg
        assert "duplicate" in msg.lower()

    def test_no_duplicate_when_different_phrases(self, tmp_path):
        """Different phrases in shared and capability catalogues load fine."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([_minimal_entry(phrase="phrase one")]))
        _write(tmp_path, "cap/_steps/kind.yaml", _catalogue_yaml([_minimal_entry(phrase="phrase two")]))

        entries = load_catalogue(tmp_path, "cap", _schema())
        assert len(entries) == 2

    def test_empty_yaml_file_returns_no_entries(self, tmp_path):
        """An empty YAML file (null/empty) loads without error and yields no entries."""
        f = _write(tmp_path, "cat.yaml", "")
        entries = load_catalogue_file(f, _schema())
        assert entries == []

    def test_malformed_regex_in_parameters_rejected(self, tmp_path):
        """An entry with an invalid regex pattern in parameters is rejected at load time."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(
                phrase="a step with {x}",
                parameters={"x": {"type": "regex", "pattern": "[unclosed"}},
            ),
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue_file(f, _schema())
        assert "invalid regex" in str(exc.value)

    def test_null_regex_pattern_falls_back_to_the_default(self, tmp_path):
        """A regex parameter with a null pattern behaves like one with no pattern, not a TypeError."""
        f = _write_catalogue(tmp_path, "cat.yaml", [
            _minimal_entry(
                phrase="a step with {x}",
                parameters={"x": {"type": "regex", "pattern": None}},
            ),
        ])
        import re
        entries = load_catalogue_file(f, _schema())
        assert len(entries) == 1
        assert re.match(phrase_to_regex(entries[0].phrase, entries[0].parameters), "a step with anything")


# ---------------------------------------------------------------------------
# TestPhraseToRegex - Cucumber Expression conversion
# ---------------------------------------------------------------------------

class TestPhraseToRegex:
    def test_literal_phrase_matches_exactly(self):
        import re
        pattern = phrase_to_regex("the step text")
        assert re.match(pattern, "the step text")
        assert not re.match(pattern, "the step texts")

    def test_integer_param(self):
        import re
        pattern = phrase_to_regex("status is {code}", {"code": "integer"})
        assert re.match(pattern, "status is 200")
        assert re.match(pattern, "status is -1")
        assert not re.match(pattern, "status is abc")

    def test_string_param(self):
        import re
        pattern = phrase_to_regex("label {name}", {"name": "string"})
        assert re.match(pattern, "label bug")
        assert re.match(pattern, "label something with spaces")

    def test_inline_alternation(self):
        import re
        pattern = phrase_to_regex("the {presence:includes|omits} concept")
        assert re.match(pattern, "the includes concept")
        assert re.match(pattern, "the omits concept")
        assert not re.match(pattern, "the other concept")

    def test_structural_matches_any_param_value(self):
        import re
        pattern = phrase_to_regex("status is {code}", {"code": "integer"}, structural=True)
        assert re.match(pattern, "status is abc")
        assert re.match(pattern, "status is 200")


# ---------------------------------------------------------------------------
# TestValidator - feature file validation
# ---------------------------------------------------------------------------

class TestValidator:
    def _make_root(self, tmp_path: Path, shared: list[dict] = (), cap_entries: list[dict] = ()) -> Path:
        """Write shared and capability catalogues and return root."""
        if shared:
            _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml(list(shared)))
        if cap_entries:
            _write(tmp_path, "cap/_steps/kind.yaml", _catalogue_yaml(list(cap_entries)))
        return tmp_path

    def test_unknown_step_rejected(self, tmp_path):
        """Scenario: Reject scenario step with no matching catalogue entry."""
        root = self._make_root(tmp_path, shared=[_minimal_entry(phrase="a known step")])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given an unknown step
              Then it passes
        """)
        # Also need a matching Then
        obs = _observation_entry("it passes")
        _write(tmp_path, "_steps/obs.yaml", _catalogue_yaml([obs]))
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("an unknown step" in e and "no matching catalogue entry" in e for e in errors), errors

    def test_ambiguous_step_rejected(self, tmp_path):
        """Scenario: Reject scenario step matching more than one catalogue entry."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a step with {x}", parameters={"x": "string"}),
            _minimal_entry(phrase="a step with {y}", parameters={"y": "string"}),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a step with something
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("matches more than one" in e for e in errors), errors

    def test_no_executor_rejected(self, tmp_path):
        """Scenario: Reject scenario step whose kind has no registered executor."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", kind="exotic_kind"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        known = frozenset(["test"])  # 'exotic_kind' not in this set
        errors, _ = validate_feature_file(feature, entries, known_executors=known)
        assert any("exotic_kind" in e and "no registered executor" in e for e in errors), errors

    def test_no_executor_rejected_in_outline(self, tmp_path):
        """The executor check also applies to the template steps of a Scenario Outline."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(
                phrase="the count is {n}",
                role="precondition",
                kind="exotic_kind",
                parameters={"n": "integer"},
            ),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario Outline: S
              Given the count is <n>
              Then it passes
              Examples:
                | row | n  |
                | ok  | 42 |
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries, known_executors=frozenset(["test"]))
        assert any("exotic_kind" in e and "no registered executor" in e for e in errors), errors

    def test_schema_oracle_compare_enum_matches_the_closed_set(self):
        """The schema's oracle.compare enum is the same closed set the validator enforces."""
        compare = _schema()["items"]["properties"]["oracle"]["properties"]["compare"]
        assert set(compare["enum"]) == set(VALID_ORACLES)

    def test_known_executor_accepted(self, tmp_path):
        """Steps whose kind is in the executor list are accepted."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", kind="records"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries, known_executors=frozenset(["records", "test"]))
        assert not errors, errors

    def test_role_from_keyword(self, tmp_path):
        """Scenario: Select role from step keyword."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a precondition step", role="precondition"),
            _minimal_entry(phrase="an action step", role="action"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a precondition step
              When an action step
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors

    def test_given_step_with_action_entry_rejected(self, tmp_path):
        """A Given step matching only an action entry is rejected."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a when step", role="action"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a when step
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        # 'a when step' has role=action, but Given expects role=precondition
        assert any("a when step" in e and "no matching" in e for e in errors), errors

    def test_then_step_with_precondition_entry_rejected(self, tmp_path):
        """A Then step matching only a precondition entry is rejected (step role does not match)."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              Then a given step
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("a given step" in e and "no matching" in e for e in errors), errors

    def test_and_as_the_first_step_is_rejected(self, tmp_path):
        """An And or But step with no preceding step has no role to inherit and is rejected."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a when step", role="action"),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              And a when step
              Then it passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("'And'/'But' has no preceding step" in e and "a when step" in e for e in errors), errors

    def test_and_but_inherit_role(self, tmp_path):
        """Scenario: And and But inherit the previous step role."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
            _minimal_entry(phrase="another given step", role="precondition"),
            _minimal_entry(phrase="a when step", role="action"),
            _observation_entry("it passes"),
            _observation_entry("also passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              And another given step
              When a when step
              Then it passes
              And also passes
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors

    def test_outline_row_type_mismatch_rejected(self, tmp_path):
        """Scenario: Reject scenario outline row whose substituted value fails type validation."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(
                phrase="the count is {n}",
                role="precondition",
                kind="test",
                parameters={"n": "integer"},
            ),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario Outline: S
              Given the count is <n>
              Then it passes
              Examples:
                | row | n   |
                | ok  | 42  |
                | bad | abc |
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("abc" in e or "bad" in e or "type" in e for e in errors), errors

    def test_outline_row_valid_type_accepted(self, tmp_path):
        """An outline row whose value matches the parameter type is accepted."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(
                phrase="the count is {n}",
                role="precondition",
                kind="test",
                parameters={"n": "integer"},
            ),
            _observation_entry("it passes"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario Outline: S
              Given the count is <n>
              Then it passes
              Examples:
                | row | n  |
                | ok  | 42 |
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors

    def test_empty_oracle_expected_rejected(self, tmp_path):
        """Scenario: Reject Then step whose oracle has an empty expected value."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
            # Oracle with empty expected (bypasses schema since we don't enforce minLength there)
            {
                "phrase": "it has outcome",
                "role": "observation",
                "kind": "test",
                "description": "Checks outcome.",
                "oracle": {"observable": "result", "compare": "equals", "expected": ""},
            },
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              Then it has outcome
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("empty" in e for e in errors), errors

    def test_no_then_step_rejected(self, tmp_path):
        """Scenario: Reject scenario with no Then step."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
        ])
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
        """)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert any("no Then" in e or "has no Then" in e for e in errors), errors

    def test_invalid_oracle_compare_rejected(self, tmp_path):
        """Scenario: Reject Then step whose oracle kind is not in the closed set.

        The check is now performed at catalogue load time so invalid entries
        are caught regardless of how (or whether) they are referenced by a
        feature file, covering the zero-row outline edge case (RV-001).
        """
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
            {
                "phrase": "it has outcome",
                "role": "observation",
                "kind": "test",
                "description": "Checks outcome.",
                "oracle": {"observable": "result", "compare": "foobar", "expected": "ok"},
            },
        ])
        with pytest.raises(CatalogueError) as exc:
            load_catalogue(root, "cap", _schema())
        assert "foobar" in str(exc.value)

    def test_valid_scenario_has_no_errors(self, tmp_path):
        """Scenario: Exit zero when every step matches exactly one catalogue entry."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a given step", role="precondition"),
            _minimal_entry(phrase="a when step", role="action"),
            _observation_entry("the result is {v}", expected="{v}", compare="equals"),
        ])
        # Patch the observation entry to have a non-empty expected template
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              When a when step
              Then the result is good
        """)
        # Load with actual oracle.expected = "{v}" (non-empty)
        # The match for "the result is good" uses string type (default)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors

    def test_shared_phrase_available_in_capability(self, tmp_path):
        """Scenario: A phrase in the shared library matches in every capability."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="a shared step", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a shared step
              Then it passes
        """)
        entries = load_catalogue(tmp_path, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors

    def test_background_steps_validated(self, tmp_path):
        """Background steps are validated against the catalogue."""
        root = self._make_root(tmp_path, shared=[
            _minimal_entry(phrase="a background step", role="precondition"),
            _minimal_entry(phrase="a given step", role="precondition"),
            _observation_entry("it passes"),
        ])
        content = textwrap.dedent("""\
            Feature: Test

              Background:
                Given a background step

              @id:s1
              Scenario: S
                Given a given step
                Then it passes
        """)
        feature = _write(tmp_path, "cap/x.feature", content)
        entries = load_catalogue(root, "cap", _schema())
        errors, _ = validate_feature_file(feature, entries)
        assert not errors, errors


# ---------------------------------------------------------------------------
# TestSingleUse - single-use phrase reporting
# ---------------------------------------------------------------------------

class TestSingleUse:
    def test_single_use_phrase_reported(self, tmp_path):
        """Scenario: Report single-use phrases without failing validation."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="a rare step", role="precondition"),
            _minimal_entry(phrase="a common step", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: One
              Given a rare step
              Then it passes

            @id:s2
            Scenario: Two
              Given a common step
              Then it passes

            @id:s3
            Scenario: Three
              Given a common step
              Then it passes
        """)
        entries = load_catalogue(tmp_path, "cap", _schema())
        errors, phrase_uses = validate_feature_file(feature, entries)
        assert not errors, errors
        # 'a rare step' used in 1 scenario; 'a common step' used in 2
        single_use = [p for p, uses in phrase_uses.items() if len(uses) == 1]
        assert "a rare step" in single_use
        assert "a common step" not in single_use

    def test_single_use_does_not_cause_failure(self, tmp_path):
        """Single-use phrases are reported but do not cause a non-zero exit."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="used once", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given used once
              Then it passes
        """)
        entries = load_catalogue(tmp_path, "cap", _schema())
        errors, phrase_uses = validate_feature_file(feature, entries)
        assert not errors
        single = [p for p, uses in phrase_uses.items() if len(uses) == 1]
        assert "used once" in single


# ---------------------------------------------------------------------------
# TestMainCli - end-to-end CLI exit status
# ---------------------------------------------------------------------------

class TestMainCli:
    _script = str(Path(__file__).parent.parent / "pipeline" / "validate_catalogue.py")

    def _run(self, *args, **kwargs) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, self._script, *args],
            capture_output=True,
            text=True,
            **kwargs,
        )

    def test_valid_feature_file_exits_zero(self, tmp_path):
        """Scenario: Exit zero when every step matches exactly one catalogue entry."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="a given step", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a given step
              Then it passes
        """)
        result = self._run("--root", str(tmp_path), str(feature))
        assert result.returncode == 0, result.stderr

    def test_invalid_feature_file_exits_nonzero(self, tmp_path):
        """Scenario: Reject scenario step with no matching catalogue entry -> exit 1."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given unknown step
              Then it passes
        """)
        result = self._run("--root", str(tmp_path), str(feature))
        assert result.returncode == 1
        assert "ERROR" in result.stderr

    def test_duplicate_phrase_exits_nonzero(self, tmp_path):
        """Duplicate phrase in capability and shared catalogue -> exit 1."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="shared step", role="precondition"),
        ]))
        _write(tmp_path, "cap/_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="shared step", role="precondition"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given shared step
              Then it passes
        """)
        result = self._run("--root", str(tmp_path), str(feature))
        assert result.returncode == 1
        assert "duplicate" in result.stderr.lower()

    def test_no_executor_check_skipped_without_flag(self, tmp_path):
        """When --executors is not given, executor check is skipped."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="a step", kind="exotic_kind", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a step
              Then it passes
        """)
        result = self._run("--root", str(tmp_path), str(feature))
        assert result.returncode == 0, result.stderr

    def test_executor_flag_rejects_missing_kind(self, tmp_path):
        """When --executors is given, steps with missing kind are rejected."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="a step", kind="exotic_kind", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given a step
              Then it passes
        """)
        result = self._run(
            "--root", str(tmp_path),
            "--executors", "records,test",
            str(feature),
        )
        assert result.returncode == 1
        assert "exotic_kind" in result.stderr

    def test_single_use_warning_on_stdout(self, tmp_path):
        """Single-use phrase is reported as a WARNING on stdout, exit 0."""
        _write(tmp_path, "_steps/kind.yaml", _catalogue_yaml([
            _minimal_entry(phrase="used once", role="precondition"),
            _observation_entry("it passes"),
        ]))
        feature = _write_feature(tmp_path, "cap/x.feature", """\
            @id:s1
            Scenario: S
              Given used once
              Then it passes
        """)
        result = self._run("--root", str(tmp_path), str(feature))
        assert result.returncode == 0, result.stderr
        assert "WARNING" in result.stdout
        assert "used once" in result.stdout
