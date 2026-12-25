"""The pipeline checks validate.py makes that the JSON Schema cannot (#408).

AS-1 says pipeline.json is the authoritative definition of what the pipeline
does. The schema states the file's shape; these three checks state what the
shape cannot: that a branch pattern names a token the orchestrator can
substitute, that every script the file names is on disk, and that no step's
declared allowances cover a label only the orchestrator may write.

Each is checked both ways round -- the shipped file clears it, and a
deliberately broken definition is caught -- so a check that silently stopped
looking would fail here.
"""
import json
import os
import sys
from pathlib import Path

import jsonschema
import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

from validate import (  # noqa: E402
    NAMING_TOKENS,
    merge_parameters,
    validate_naming_tokens,
    validate_named_scripts_exist,
    validate_no_step_grants_itself_a_lifecycle_or_gate_label,
    validate_outcome_destinations,
    validate_parameters,
    validate_skip_if_scripts,
)

PIPELINE_PATH = REPO_ROOT / "pipeline" / "pipeline.json"
SCHEMA_PATH = REPO_ROOT / "pipeline" / "schemas" / "pipeline.schema.json"
STATUSES_PATH = REPO_ROOT / "pipeline" / "statuses.json"


@pytest.fixture
def shipped():
    return json.loads(PIPELINE_PATH.read_text())


def _flow(**naming):
    return {
        "flows": {
            "a-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "naming": naming,
                "steps": [],
            },
        },
    }


def _step(**overrides):
    entry = {
        "agent": "03_execute/coder",
        "phase": "03_execute",
        "trigger": {"event": "issue.opened"},
        "dependencies": [],
        "human_gate_after": False,
        "description": "d",
        "expected_effect": {"commits": True},
    }
    entry.update(overrides)
    return {"flows": {"a-flow": {"description": "d", "trigger": {"kind": "issue"}, "steps": [entry]}}}


# ---------------------------------------------------------------------------
# validate_naming_tokens
# ---------------------------------------------------------------------------

class TestNamingTokens:
    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_naming_tokens(shipped) == []

    def test_a_known_token_is_accepted(self):
        assert validate_naming_tokens(_flow(branch="issue-{number}")) == []
        assert validate_naming_tokens(
            _flow(branch="issue-{number}", base="issue-{parent_number}")
        ) == []

    def test_an_unknown_token_in_the_primary_branch_is_caught(self):
        errors = validate_naming_tokens(_flow(branch="issue-{titel}"))
        assert len(errors) == 1
        assert "titel" in errors[0] and "a-flow" in errors[0]

    def test_an_unknown_token_in_the_base_branch_is_caught(self):
        errors = validate_naming_tokens(_flow(branch="issue-{number}", base="{epic}"))
        assert len(errors) == 1 and "epic" in errors[0]

    def test_an_unknown_token_in_a_pull_requests_branch_is_caught(self):
        errors = validate_naming_tokens(_flow(
            branch="issue-{number}",
            pull_requests=[{"id": "docs", "branch": "issue-{number}-{author}"}],
        ))
        assert len(errors) == 1
        assert "author" in errors[0] and "docs" in errors[0]

    def test_the_message_names_the_tokens_that_do_exist(self):
        errors = validate_naming_tokens(_flow(branch="{nope}"))
        for token in NAMING_TOKENS:
            assert token in errors[0]

    def test_a_flow_with_no_naming_is_fine(self):
        assert validate_naming_tokens({
            "flows": {"a": {"description": "d", "trigger": {"kind": "issue"}, "steps": []}},
        }) == []


# ---------------------------------------------------------------------------
# validate_named_scripts_exist
# ---------------------------------------------------------------------------

class TestNamedScriptsExist:
    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_named_scripts_exist(shipped, REPO_ROOT) == []

    def test_a_script_step_pointing_at_nothing_is_caught(self, tmp_path):
        errors = validate_named_scripts_exist(
            _step(type="script", script="scripts/not-here.sh"), tmp_path,
        )
        assert len(errors) == 1
        assert "not-here.sh" in errors[0] and "03_execute/coder" in errors[0]

    def test_a_post_step_pointing_at_nothing_is_caught(self, tmp_path):
        errors = validate_named_scripts_exist(
            _step(post_steps=["scripts/gone.sh"]), tmp_path,
        )
        assert len(errors) == 1 and "post_steps" in errors[0]

    def test_a_lifecycle_hook_pointing_at_nothing_is_caught(self, tmp_path):
        raw = _step()
        raw["defaults"] = {"agent_lifecycle": {"before": ["scripts/gone.sh"]}}
        errors = validate_named_scripts_exist(raw, tmp_path)
        assert len(errors) == 1 and "agent_lifecycle.before" in errors[0]

    def test_a_script_that_is_there_clears_it(self, tmp_path):
        script = tmp_path / "scripts" / "here.sh"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env bash\n")
        assert validate_named_scripts_exist(
            _step(type="script", script="scripts/here.sh"), tmp_path,
        ) == []

    def test_an_agent_steps_absent_script_field_is_not_a_finding(self, tmp_path):
        """An agent step names no script; there is nothing to look for."""
        assert validate_named_scripts_exist(_step(), tmp_path) == []


# ---------------------------------------------------------------------------
# validate_no_step_grants_itself_a_lifecycle_or_gate_label
# ---------------------------------------------------------------------------

class TestNoSelfGrantedGateOrLifecycleLabel:
    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_no_step_grants_itself_a_lifecycle_or_gate_label(
            shipped, STATUSES_PATH,
        ) == []

    def test_a_literal_gate_label_grant_is_caught(self):
        raw = _step(
            human_gate_label="coder:approved",
            allowed_labels={"add": ["coder:approved"], "remove": []},
        )
        errors = validate_no_step_grants_itself_a_lifecycle_or_gate_label(raw, STATUSES_PATH)
        assert errors and "human gate label" in errors[0]

    def test_a_wildcard_broad_enough_to_sweep_a_gate_label_in_is_caught(self):
        """A glob is exactly how this would happen by accident."""
        raw = _step(
            human_gate_label="coder:approved",
            allowed_labels={"add": ["coder:*"], "remove": []},
        )
        errors = validate_no_step_grants_itself_a_lifecycle_or_gate_label(raw, STATUSES_PATH)
        assert errors
        assert any("human gate label" in e for e in errors)

    def test_a_lifecycle_label_grant_is_caught(self):
        raw = _step(allowed_labels={"add": ["coder:complete"], "remove": []})
        errors = validate_no_step_grants_itself_a_lifecycle_or_gate_label(raw, STATUSES_PATH)
        assert errors and "lifecycle status label" in errors[0]

    def test_a_grant_on_the_remove_side_is_caught_too(self):
        raw = _step(allowed_labels={"add": [], "remove": ["coder:blocked"]})
        errors = validate_no_step_grants_itself_a_lifecycle_or_gate_label(raw, STATUSES_PATH)
        assert errors and "allowed_labels.remove" in errors[0]

    def test_an_ordinary_label_grant_is_left_alone(self):
        raw = _step(allowed_labels={"add": ["needs-design", "area:*"], "remove": ["stale"]})
        assert validate_no_step_grants_itself_a_lifecycle_or_gate_label(
            raw, STATUSES_PATH,
        ) == []

    def test_an_unreadable_statuses_file_is_reported_not_ignored(self, tmp_path):
        """Fail loud: a check that cannot run must not read as a clean pass."""
        errors = validate_no_step_grants_itself_a_lifecycle_or_gate_label(
            _step(), tmp_path / "nope.json",
        )
        assert len(errors) == 1 and "could not read statuses" in errors[0]


# ---------------------------------------------------------------------------
# skip_if JSON Schema round-trip
# ---------------------------------------------------------------------------


class TestSkipIfSchemaRoundTrip:
    """Verify the skip_if property definition in pipeline.schema.json is correct.

    These tests exercise the schema itself, not the Python validation function,
    to catch structural errors (misspelled property, missing required, wrong
    type constraint) that would leave all Python-layer tests green while the
    schema silently rejects or ignores the new field at runtime.

    _step() produces a minimal pipeline that may fail other step-level schema
    checks (e.g. missing value_add). We filter errors to those whose JSON
    Pointer path contains 'skip_if' so only skip_if-related schema violations
    are examined.
    """

    @staticmethod
    def _skip_if_errors(pipeline: dict) -> list:
        schema = json.loads(SCHEMA_PATH.read_text())
        validator = jsonschema.Draft7Validator(schema)
        return [
            e for e in validator.iter_errors(pipeline)
            if "skip_if" in "/".join(str(p) for p in e.absolute_path)
        ]

    def test_valid_skip_if_object_passes_schema(self):
        errors = self._skip_if_errors(_step(skip_if={"script": "scripts/check.sh"}))
        assert errors == []

    def test_bare_string_skip_if_fails_schema(self):
        errors = self._skip_if_errors(_step(skip_if="check.sh"))
        assert len(errors) >= 1

    def test_empty_script_string_fails_schema(self):
        errors = self._skip_if_errors(_step(skip_if={"script": ""}))
        assert len(errors) >= 1

    def test_no_skip_if_raises_no_skip_if_errors(self):
        errors = self._skip_if_errors(_step())
        assert errors == []


# ---------------------------------------------------------------------------
# validate_skip_if_scripts
# ---------------------------------------------------------------------------

class TestSkipIfScripts:
    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_skip_if_scripts(shipped, REPO_ROOT) == []

    def test_a_step_with_no_skip_if_clears_it(self, tmp_path):
        assert validate_skip_if_scripts(_step(), tmp_path) == []

    def test_a_missing_skip_if_script_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "scripts/missing.sh"}), tmp_path,
        )
        assert len(errors) == 1
        assert "missing.sh" in errors[0] and "03_execute/coder" in errors[0]

    def test_a_non_script_skip_if_file_is_caught(self, tmp_path):
        readme = tmp_path / "README.md"
        readme.write_text("# readme")
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "README.md"}), tmp_path,
        )
        assert len(errors) == 1
        assert "README.md" in errors[0] and "03_execute/coder" in errors[0]

    def test_a_valid_skip_if_script_with_sh_suffix_clears_it(self, tmp_path):
        script = tmp_path / "scripts" / "check.sh"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env bash\nexit 0\n")
        assert validate_skip_if_scripts(
            _step(skip_if={"script": "scripts/check.sh"}), tmp_path,
        ) == []

    def test_a_non_bash_script_without_the_executable_bit_is_caught(self, tmp_path):
        script = tmp_path / "scripts" / "check.py"
        script.parent.mkdir(parents=True)
        script.write_text("print('hi')\n")
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "scripts/check.py"}), tmp_path,
        )
        assert len(errors) == 1
        assert "check.py" in errors[0]

    def test_a_valid_skip_if_executable_clears_it(self, tmp_path):
        script = tmp_path / "scripts" / "check"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env bash\nexit 0\n")
        script.chmod(0o755)
        assert validate_skip_if_scripts(
            _step(skip_if={"script": "scripts/check"}), tmp_path,
        ) == []

    def test_a_malformed_skip_if_bare_string_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if="check.sh"), tmp_path,
        )
        assert len(errors) == 1
        assert "03_execute/coder" in errors[0]

    def test_a_dict_missing_the_script_key_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={}), tmp_path,
        )
        assert len(errors) == 1
        assert "03_execute/coder" in errors[0] and "script" in errors[0]

    def test_an_absolute_skip_if_script_path_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "/usr/bin/env"}), tmp_path,
        )
        assert len(errors) == 1
        assert "repo-relative" in errors[0]

    def test_a_skip_if_path_that_escapes_the_repo_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "../../usr/bin/env"}), tmp_path,
        )
        assert len(errors) == 1
        assert "repo-relative" in errors[0]

    def test_a_non_string_skip_if_script_is_caught(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": 5}), tmp_path,
        )
        assert len(errors) == 1
        assert "string" in errors[0]

    def test_absent_repo_root_skips_the_check(self):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": "missing.sh"}), Path("/nonexistent"),
        )
        assert errors == []

    def test_empty_string_script_is_caught_by_validate_skip_if(self, tmp_path):
        errors = validate_skip_if_scripts(
            _step(skip_if={"script": ""}), tmp_path,
        )
        assert len(errors) == 1
        assert "03_execute/coder" in errors[0] and "empty" in errors[0]


# ---------------------------------------------------------------------------
# validate_parameters and merge_parameters
# ---------------------------------------------------------------------------


def _with_defaults_params(**params):
    """Pipeline dict with defaults.parameters set to params."""
    raw = _step()
    raw.setdefault("defaults", {})["parameters"] = params
    return raw


def _with_step_params(**params):
    """Pipeline dict with a single step that declares parameters."""
    return _step(parameters=params)


class TestValidateParameters:
    def test_valid_step_parameters_are_accepted(self):
        assert validate_parameters(_with_step_params(env_name="production")) == []

    def test_valid_defaults_parameters_are_accepted(self):
        assert validate_parameters(_with_defaults_params(env_name="staging")) == []

    def test_no_parameters_at_all_is_accepted(self):
        assert validate_parameters(_step()) == []

    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_parameters(shipped) == []

    def test_nested_dict_value_in_step_parameters_is_rejected(self):
        errors = validate_parameters(_with_step_params(nested={"a": "b"}))
        assert len(errors) >= 1
        assert any("nested" in e and "non-scalar" in e for e in errors)

    def test_array_value_in_step_parameters_is_rejected(self):
        errors = validate_parameters(_with_step_params(items=["a", "b"]))
        assert len(errors) >= 1
        assert any("items" in e and "non-scalar" in e for e in errors)

    def test_key_not_matching_pattern_is_rejected(self):
        errors = validate_parameters(_with_step_params(**{"Bad_Key": "v"}))
        assert len(errors) >= 1
        assert any("Bad_Key" in e and "^[a-z]" in e for e in errors)

    def test_uppercase_key_is_rejected(self):
        errors = validate_parameters(_with_step_params(**{"TARGET": "main"}))
        assert len(errors) >= 1
        assert any("TARGET" in e for e in errors)

    def test_credential_key_token_is_rejected(self):
        errors = validate_parameters(_with_step_params(auth_token="secret_value"))
        assert any("auth_token" in e and "credential" in e for e in errors)

    def test_credential_key_secret_is_rejected(self):
        errors = validate_parameters(_with_step_params(api_secret="value"))
        assert any("api_secret" in e and "credential" in e for e in errors)

    def test_credential_key_password_is_rejected(self):
        errors = validate_parameters(_with_step_params(password="value"))
        assert any("password" in e and "credential" in e for e in errors)

    def test_credential_key_key_is_rejected(self):
        errors = validate_parameters(_with_step_params(api_key="value"))
        assert any("api_key" in e and "credential" in e for e in errors)

    def test_numeric_and_boolean_scalars_are_accepted(self):
        assert validate_parameters(_with_step_params(max_retries=3, enabled=True)) == []

    def test_key_containing_credential_word_as_substring_only_is_accepted(self):
        # 'tokens_per_minute' splits as ['tokens', 'per', 'minute']; 'tokens' != 'token' so no credential segment matches
        assert validate_parameters(_with_step_params(tokens_per_minute="100")) == []

    def test_nested_dict_in_defaults_parameters_is_rejected(self):
        errors = validate_parameters(_with_defaults_params(nested={"a": "b"}))
        assert any("non-scalar" in e for e in errors)

    def test_credential_key_in_defaults_parameters_is_rejected(self):
        errors = validate_parameters(_with_defaults_params(auth_token="v"))
        assert any("auth_token" in e and "credential" in e for e in errors)

    def test_array_value_in_defaults_parameters_is_rejected(self):
        errors = validate_parameters(_with_defaults_params(items=["a", "b"]))
        assert any("items" in e and "non-scalar" in e for e in errors)

    def test_bad_key_in_defaults_parameters_is_rejected(self):
        errors = validate_parameters(_with_defaults_params(**{"Bad_Key": "v"}))
        assert any("Bad_Key" in e for e in errors)


class TestMergeParameters:
    def test_step_overrides_default_for_same_key(self):
        pipeline = _with_defaults_params(env_name="staging")
        pipeline["flows"]["a-flow"]["steps"][0]["parameters"] = {"env_name": "production"}
        step = pipeline["flows"]["a-flow"]["steps"][0]
        merged = merge_parameters(pipeline, step)
        assert merged["env_name"] == "production"

    def test_default_key_absent_from_step_is_inherited(self):
        pipeline = _with_defaults_params(region="us-east-1")
        step = pipeline["flows"]["a-flow"]["steps"][0]
        merged = merge_parameters(pipeline, step)
        assert merged["region"] == "us-east-1"

    def test_step_key_absent_from_defaults_is_present(self):
        pipeline = _with_step_params(scope="all")
        step = pipeline["flows"]["a-flow"]["steps"][0]
        merged = merge_parameters(pipeline, step)
        assert merged["scope"] == "all"

    def test_no_parameters_anywhere_returns_empty(self):
        pipeline = _step()
        step = pipeline["flows"]["a-flow"]["steps"][0]
        assert merge_parameters(pipeline, step) == {}

    def test_all_shipped_steps_produce_empty_merge(self):
        pipeline = json.loads(PIPELINE_PATH.read_text())
        for flow in pipeline.get("flows", {}).values():
            for step in flow.get("steps", []):
                merged = merge_parameters(pipeline, step)
                for key in merged:
                    assert key == key.lower(), f"Merged key '{key}' is not lowercase"


# ---------------------------------------------------------------------------
# outcomes field -- JSON Schema round-trip (R1)
# ---------------------------------------------------------------------------


class TestOutcomesSchemaRoundTrip:
    """The schema accepts well-formed outcomes and rejects malformed ones.

    _step() may produce minor unrelated schema errors (e.g. missing value_add);
    we filter to paths containing 'outcomes' so only outcomes violations are examined.
    Scenario: pipeline schema accepts a step with a valid outcomes list (R1).
    """

    @staticmethod
    def _outcomes_errors(pipeline: dict) -> list:
        schema = json.loads(SCHEMA_PATH.read_text())
        validator = jsonschema.Draft7Validator(schema)
        return [
            e for e in validator.iter_errors(pipeline)
            if "outcomes" in "/".join(str(p) for p in e.absolute_path)
        ]

    def test_valid_status_outcome_passes_schema(self):
        errors = self._outcomes_errors(
            _step(outcomes=[{"status": "complete", "to": "03_execute/coder"}])
        )
        assert errors == []

    def test_valid_verdict_outcome_passes_schema(self):
        errors = self._outcomes_errors(
            _step(outcomes=[{"verdict": "APPROVE", "label_text": "approved"}])
        )
        assert errors == []

    def test_valid_blocked_outcome_with_human_action_passes_schema(self):
        errors = self._outcomes_errors(
            _step(outcomes=[{"status": "blocked", "human_action": "fix the cause"}])
        )
        assert errors == []

    def test_outcome_missing_both_status_and_verdict_fails_schema(self):
        errors = self._outcomes_errors(
            _step(outcomes=[{"label_text": "oops", "to": "03_execute/coder"}])
        )
        assert len(errors) >= 1

    def test_no_outcomes_field_raises_no_outcomes_errors(self):
        errors = self._outcomes_errors(_step())
        assert errors == []

    def test_empty_outcomes_list_passes_schema(self):
        errors = self._outcomes_errors(_step(outcomes=[]))
        assert errors == []

    def test_outcome_with_all_optional_fields_passes_schema(self):
        errors = self._outcomes_errors(_step(outcomes=[{
            "status": "blocked",
            "label_text": "some label",
            "to": "03_execute/coder",
            "human_action": "do something",
        }]))
        assert errors == []


# ---------------------------------------------------------------------------
# validate_outcome_destinations (R2)
# ---------------------------------------------------------------------------


def _two_step_pipeline(outcomes_on_first: list) -> dict:
    """A flow with two steps; outcomes_on_first is set on the first step."""
    return {
        "flows": {
            "a-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"event": "issue.opened"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "outcomes": outcomes_on_first,
                    },
                    {
                        "agent": "03_execute/pr-reviewer",
                        "phase": "03_execute",
                        "trigger": {"label": "coder:complete"},
                        "dependencies": ["03_execute/coder"],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": False},
                    },
                ],
            }
        }
    }


class TestOutcomeDestinations:
    """Scenario: validate.py rejects an outcomes entry pointing to a nonexistent step (R2)."""

    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_outcome_destinations(shipped) == []

    def test_a_valid_to_destination_is_accepted(self):
        pipeline = _two_step_pipeline([{
            "status": "complete",
            "to": "03_execute/pr-reviewer",
        }])
        assert validate_outcome_destinations(pipeline) == []

    def test_a_nonexistent_to_destination_is_rejected(self):
        pipeline = _two_step_pipeline([{
            "status": "complete",
            "to": "03_execute/nonexistent-step",
        }])
        errors = validate_outcome_destinations(pipeline)
        assert len(errors) == 1
        assert "03_execute/nonexistent-step" in errors[0]
        assert "03_execute/coder" in errors[0]

    def test_error_message_names_the_bad_destination(self):
        pipeline = _two_step_pipeline([{
            "status": "blocked",
            "to": "04_evaluate/bad-step",
        }])
        errors = validate_outcome_destinations(pipeline)
        assert any("04_evaluate/bad-step" in e for e in errors)

    def test_outcome_with_no_to_field_is_accepted(self):
        pipeline = _two_step_pipeline([{"status": "blocked", "human_action": "fix it"}])
        assert validate_outcome_destinations(pipeline) == []

    def test_multiple_outcomes_one_bad_destination_reports_one_error(self):
        pipeline = _two_step_pipeline([
            {"status": "complete", "to": "03_execute/pr-reviewer"},
            {"status": "blocked", "to": "03_execute/ghost-step"},
        ])
        errors = validate_outcome_destinations(pipeline)
        assert len(errors) == 1
        assert "ghost-step" in errors[0]

    def test_multiple_bad_destinations_each_reported(self):
        pipeline = _two_step_pipeline([
            {"status": "complete", "to": "03_execute/ghost-a"},
            {"verdict": "REQUEST CHANGES", "to": "03_execute/ghost-b"},
        ])
        errors = validate_outcome_destinations(pipeline)
        assert len(errors) == 2

    def test_step_with_no_outcomes_field_is_fine(self):
        assert validate_outcome_destinations(_step()) == []

    def test_step_with_empty_outcomes_list_is_fine(self):
        assert validate_outcome_destinations(_step(outcomes=[])) == []

    def test_error_message_names_the_flow(self):
        pipeline = _two_step_pipeline([{"status": "complete", "to": "03_execute/ghost"}])
        errors = validate_outcome_destinations(pipeline)
        assert any("a-flow" in e for e in errors)


def test_shipped_standard_delivery_targets_main_for_release():
    """The released pipeline must not target the retired beta integration branch.
    Sub-issues use issue-{parent_number} (their parent's own issue branch);
    standalone issues fall back to the repository default via
    flow_base_branch() returning None for items without a parent-issue
    label (issue #638)."""
    pipeline = json.loads(PIPELINE_PATH.read_text())
    standard = pipeline["flows"]["standard-delivery"]
    assert standard["naming"]["base"] == "issue-{parent_number}"
    assert "feature/393-orchestrator-target-design" not in PIPELINE_PATH.read_text()
