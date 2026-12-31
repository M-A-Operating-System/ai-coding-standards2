"""Unit tests for scripts/generate_steps.py (issue #893, plan step 2.4).

Scenario mapping (docs/features/testing.md):
  Generator writes one step file per catalogue phrase
    -> TestGenerate.test_one_file_per_phrase
  Each generated step file carries the generated-file marker on its first line
    -> TestGenerate.test_marker_on_first_line
  Generator produces identical output on successive runs
    -> TestGenerate.test_deterministic
  Generator removes step files for phrases no longer in the catalogue
    -> TestGenerate.test_stale_removal
  A code-backed catalogue entry produces no generated file; sibling entries still generate
    -> TestGenerate.test_code_backed_entry_produces_no_file
  Generator does not touch code-backed steps
    -> TestGenerate.test_does_not_touch_code_backed
  Freshness check exits non-zero when a committed file differs
    -> TestFreshnessCheck.test_exits_nonzero_on_stale_file
  Freshness check exits zero when every committed file matches
    -> TestFreshnessCheck.test_exits_zero_when_fresh
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "scripts"))

from generate_steps import (  # noqa: E402
    GENERATED_MARKER,
    check_freshness,
    generate,
)


def _write_catalogue(steps_dir: Path, entries: list) -> None:
    import yaml
    steps_dir.mkdir(parents=True, exist_ok=True)
    (steps_dir / "http.yaml").write_text(
        yaml.dump(entries, default_flow_style=False), encoding="utf-8"
    )


def _make_phrase_entry(phrase: str, role: str = "observation") -> dict:
    base: dict = {
        "phrase": phrase,
        "role": role,
        "kind": "http",
        "description": "Test phrase.",
    }
    if role == "observation":
        base["oracle"] = {
            "observable": "response.body",
            "compare": "equals",
            "expected": "{value}",
        }
        base["parameters"] = {"value": "string"}
    return base


# ---------------------------------------------------------------------------
# generate() tests
# ---------------------------------------------------------------------------

class TestGenerate:
    def test_one_file_per_phrase(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [
                _make_phrase_entry("the response body equals {value}"),
                _make_phrase_entry("the status is active", role="precondition"),
            ],
        )
        generate(features, out)
        py_files = list(out.glob("*.py"))
        assert len(py_files) == 2

    def test_string_parameter_is_unquoted_before_the_oracle_runs(self, tmp_path):
        """A quoted scenario value is compared without its quotes."""
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        generate(features, out)
        text = next(out.glob("*.py")).read_text()
        assert "from tests.support.executors import http, unquote" in text
        assert "value = unquote(value)" in text

    def test_phrase_without_string_parameter_has_no_unquote(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the status is active", role="precondition")],
        )
        generate(features, out)
        assert "unquote" not in next(out.glob("*.py")).read_text()

    def test_marker_on_first_line(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body is {value}")],
        )
        generate(features, out)
        for f in out.glob("*.py"):
            first_line = f.read_text(encoding="utf-8").splitlines()[0]
            assert first_line == GENERATED_MARKER

    def test_deterministic(self, tmp_path):
        features = tmp_path / "features"
        out1 = tmp_path / "run1"
        out2 = tmp_path / "run2"
        _write_catalogue(
            features / "_steps",
            [
                _make_phrase_entry("the response equals {value}"),
                _make_phrase_entry("the status is {value}"),
            ],
        )
        generate(features, out1)
        generate(features, out2)
        files1 = {f.name: f.read_text() for f in out1.glob("*.py")}
        files2 = {f.name: f.read_text() for f in out2.glob("*.py")}
        assert files1 == files2

    def test_stale_removal(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [
                _make_phrase_entry("the response body equals {value}"),
                _make_phrase_entry("the status is active", role="precondition"),
            ],
        )
        generate(features, out)
        stale_names = [f.name for f in out.glob("*.py")]
        assert len(stale_names) == 2

        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        generate(features, out)
        remaining = [f.name for f in out.glob("*.py")]
        assert len(remaining) == 1

    def test_stale_removal_preserves_non_generated_files(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        out.mkdir(parents=True)
        hand_file = out / "hand_placed.py"
        hand_file.write_text("# a regular comment\ndef my_step(): pass\n")
        _write_catalogue(features / "_steps", [])
        generate(features, out)
        assert hand_file.exists(), "file without exact generated marker must not be removed"

    def test_code_backed_entry_produces_no_file(self, tmp_path):
        """A code_backed catalogue entry is skipped; a sibling ordinary entry still generates."""
        import yaml
        features = tmp_path / "features"
        out = tmp_path / "generated"
        steps_dir = features / "_steps"
        steps_dir.mkdir(parents=True)
        ordinary = _make_phrase_entry("the response body equals {value}")
        cb_entry = {
            "phrase": "the fixture repository is set up",
            "role": "precondition",
            "code_backed": True,
            "reason": "requires filesystem manipulation",
        }
        (steps_dir / "mixed.yaml").write_text(
            yaml.dump([ordinary, cb_entry], default_flow_style=False), encoding="utf-8"
        )
        generate(features, out)
        generated = list(out.glob("*.py"))
        assert len(generated) == 1
        assert "the_response_body_equals" in generated[0].name

    def test_does_not_touch_code_backed(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        code_backed = tmp_path / "code_backed"
        code_backed.mkdir(parents=True)
        cb_file = code_backed / "my_step.py"
        cb_file.write_text("# hand-written step\ndef my_step(): pass\n")

        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        generate(features, out)

        assert cb_file.read_text() == "# hand-written step\ndef my_step(): pass\n"

    def test_empty_catalogue_produces_no_files(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        (features / "_steps").mkdir(parents=True)
        generate(features, out)
        assert list(out.glob("*.py")) == []

    def test_capability_specific_entries_included(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "my-capability" / "_steps",
            [_make_phrase_entry("the specific response equals {value}")],
        )
        generate(features, out)
        assert len(list(out.glob("*.py"))) == 1

    @pytest.mark.parametrize(
        "kind, key, default",
        [
            ("http", "http_url", '""'),
            ("file", "file_path", '""'),
            ("process", "process_command", "[]"),
        ],
    )
    def test_each_kind_reads_its_own_target_from_the_world(self, tmp_path, kind, key, default):
        """A process step is given an argument list, never a string; the others a url or path."""
        features = tmp_path / "features"
        out = tmp_path / "generated"
        entry = _make_phrase_entry("the target equals {value}")
        entry["kind"] = kind
        _write_catalogue(features / "_steps", [entry])
        generate(features, out)
        text = next(out.glob("*.py")).read_text()
        assert f'world.get("{key}", {default})' in text
        assert f"from tests.support.executors import {kind}" in text
        compile(text, "generated_step.py", "exec")

    def test_entry_without_a_kind_is_an_error_not_invalid_python(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        entry = _make_phrase_entry("the target equals {value}")
        del entry["kind"]
        _write_catalogue(features / "_steps", [entry])
        with pytest.raises(SystemExit) as exc_info:
            generate(features, out)
        assert "has no kind" in str(exc_info.value)
        assert "the target equals {value}" in str(exc_info.value)

    def test_entry_with_an_unknown_kind_is_an_error(self, tmp_path):
        """A typo such as 'htttp' fails at generation time, not as an import error at test time."""
        features = tmp_path / "features"
        out = tmp_path / "generated"
        entry = _make_phrase_entry("the target equals {value}")
        entry["kind"] = "htttp"
        _write_catalogue(features / "_steps", [entry])
        with pytest.raises(SystemExit) as exc_info:
            generate(features, out)
        assert "unknown kind 'htttp'" in str(exc_info.value)
        assert "http" in str(exc_info.value)

    def test_expected_value_naming_an_unknown_parameter_is_an_error(self, tmp_path):
        features = tmp_path / "features"
        out = tmp_path / "generated"
        entry = _make_phrase_entry("the target equals {value}")
        entry["oracle"]["expected"] = "{vlaue}"
        _write_catalogue(features / "_steps", [entry])
        with pytest.raises(SystemExit) as exc_info:
            generate(features, out)
        assert "unknown parameter 'vlaue'" in str(exc_info.value)
        assert "value" in str(exc_info.value)

    def test_two_phrases_that_slug_to_the_same_file_are_an_error(self, tmp_path):
        """One file per phrase: a collision is reported, never silently dropped."""
        features = tmp_path / "features"
        out = tmp_path / "generated"
        _write_catalogue(
            features / "_steps",
            [
                _make_phrase_entry("the body equals {value}"),
                _make_phrase_entry("the body, equals {value}!"),
            ],
        )
        with pytest.raises(SystemExit) as exc_info:
            generate(features, out)
        assert "already written for phrase" in str(exc_info.value)
        assert "the body equals {value}" in str(exc_info.value)


# ---------------------------------------------------------------------------
# check_freshness() tests
# ---------------------------------------------------------------------------

class TestFreshnessCheck:
    def test_exits_zero_when_all_files_match(self, tmp_path):
        features = tmp_path / "features"
        committed = tmp_path / "committed"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        generate(features, committed)
        mismatches = check_freshness(features, committed)
        assert mismatches == []

    def test_exits_nonzero_on_stale_file(self, tmp_path):
        features = tmp_path / "features"
        committed = tmp_path / "committed"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        generate(features, committed)
        for f in committed.glob("*.py"):
            f.write_text(f.read_text() + "# stale\n")
        mismatches = check_freshness(features, committed)
        assert len(mismatches) > 0

    def test_detects_missing_committed_file(self, tmp_path):
        features = tmp_path / "features"
        committed = tmp_path / "committed"
        _write_catalogue(
            features / "_steps",
            [_make_phrase_entry("the response body equals {value}")],
        )
        mismatches = check_freshness(features, committed)
        assert len(mismatches) > 0

    def test_detects_extra_committed_file(self, tmp_path):
        features = tmp_path / "features"
        features.mkdir(parents=True)
        committed = tmp_path / "committed"
        committed.mkdir(parents=True)
        stale = committed / "stale_step.py"
        stale.write_text(GENERATED_MARKER + "\n# stale\n")
        mismatches = check_freshness(features, committed)
        assert "stale_step.py" in mismatches

    def test_empty_catalogue_and_no_committed_files(self, tmp_path):
        features = tmp_path / "features"
        committed = tmp_path / "committed"
        (features / "_steps").mkdir(parents=True)
        mismatches = check_freshness(features, committed)
        assert mismatches == []
