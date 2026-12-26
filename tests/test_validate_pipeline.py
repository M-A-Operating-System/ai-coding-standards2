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
    validate_parameters,
    validate_routing_config,
    validate_path_rules,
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


# ---------------------------------------------------------------------------
# validate_routing_config
# Covers scenarios from docs/features/orchestrator-schema-and-validation-for-outcome-routing.md
# ---------------------------------------------------------------------------


def _two_step_pipeline(step_a_overrides=None, step_b_overrides=None, flow_overrides=None):
    """Pipeline with two steps: 03_execute/builder (earlier) and 03_execute/reviewer (later)."""
    step_a = {
        "agent": "03_execute/builder",
        "phase": "03_execute",
        "trigger": {"label": "start"},
        "dependencies": [],
        "human_gate_after": False,
        "description": "d",
        "expected_effect": {"commits": True},
        "value_add": "FIRST",
    }
    step_b = {
        "agent": "03_execute/reviewer",
        "phase": "03_execute",
        "trigger": {"label": "builder:complete"},
        "dependencies": ["03_execute/builder"],
        "human_gate_after": False,
        "description": "d",
        "expected_effect": {"commits": False},
        "value_add": "NEVER",
    }
    if step_a_overrides:
        step_a.update(step_a_overrides)
    if step_b_overrides:
        step_b.update(step_b_overrides)
    flow = {
        "description": "d",
        "trigger": {"kind": "issue"},
        "steps": [step_a, step_b],
    }
    if flow_overrides:
        flow.update(flow_overrides)
    return {"flows": {"a-flow": flow}}


class TestRoutingConfig:
    # Scenario: existing pipelines without routing configuration pass validation unchanged (BC2)
    def test_the_shipped_pipeline_clears_it(self, shipped):
        assert validate_routing_config(shipped) == []

    def test_no_outcomes_at_all_clears_it(self):
        assert validate_routing_config(_two_step_pipeline()) == []

    # Scenario: pipeline schema accepts key, route, and route_budget fields (R1, R1a, BC1)
    def test_valid_outcome_key_and_route_accepted(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {
                            "re_invoke": "03_execute/builder",
                            "max_cycles": 3,
                        },
                    }
                ]
            }
        )
        assert validate_routing_config(pipeline) == []

    def test_valid_route_budget_accepted(self):
        pipeline = _two_step_pipeline(flow_overrides={"route_budget": 15})
        assert validate_routing_config(pipeline) == []

    def test_valid_route_budget_at_lower_boundary_accepted(self):
        assert validate_routing_config(_two_step_pipeline(flow_overrides={"route_budget": 1})) == []

    def test_valid_route_budget_at_upper_boundary_accepted(self):
        assert validate_routing_config(_two_step_pipeline(flow_overrides={"route_budget": 30})) == []

    # Scenario: validate.py rejects route_budget outside the allowed range (R5)
    def test_route_budget_zero_is_rejected(self):
        errors = validate_routing_config(_two_step_pipeline(flow_overrides={"route_budget": 0}))
        assert len(errors) == 1
        assert "a-flow" in errors[0] and "0" in errors[0] and "route_budget" in errors[0]

    def test_route_budget_31_is_rejected(self):
        errors = validate_routing_config(_two_step_pipeline(flow_overrides={"route_budget": 31}))
        assert len(errors) == 1
        assert "a-flow" in errors[0] and "31" in errors[0]

    # Scenario: validate.py rejects a route with an invalid re_invoke target (R2)
    def test_route_re_invoke_not_in_flow_is_rejected(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/nonexistent", "max_cycles": 2},
                    }
                ]
            }
        )
        errors = validate_routing_config(pipeline)
        assert len(errors) == 1
        assert "03_execute/nonexistent" in errors[0] and "re_invoke" in errors[0]

    def test_route_re_invoke_a_later_step_is_rejected(self):
        # reviewer (index 1) trying to re_invoke itself (not earlier)
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/reviewer", "max_cycles": 2},
                    }
                ]
            }
        )
        errors = validate_routing_config(pipeline)
        assert len(errors) == 1
        assert "03_execute/reviewer" in errors[0]

    def test_route_re_invoke_an_earlier_step_is_accepted(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 2},
                    }
                ]
            }
        )
        assert validate_routing_config(pipeline) == []

    # Scenario: validate.py rejects also_clear naming a step not in the flow (R2b)
    def test_route_also_clear_unknown_step_is_rejected(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {
                            "re_invoke": "03_execute/builder",
                            "max_cycles": 2,
                            "also_clear": ["03_execute/no-such-step"],
                        },
                    }
                ]
            }
        )
        errors = validate_routing_config(pipeline)
        assert len(errors) == 1
        assert "03_execute/no-such-step" in errors[0] and "also_clear" in errors[0]

    def test_route_also_clear_known_step_is_accepted(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {
                            "re_invoke": "03_execute/builder",
                            "max_cycles": 2,
                            "also_clear": ["03_execute/builder"],
                        },
                    }
                ]
            }
        )
        assert validate_routing_config(pipeline) == []

    # Scenario: validate.py rejects duplicate outcome keys within a step (R3)
    def test_duplicate_outcome_key_within_step_is_rejected(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {"key": "needs-rework"},
                    {"key": "needs-rework"},
                ]
            }
        )
        errors = validate_routing_config(pipeline)
        assert len(errors) == 1
        assert "needs-rework" in errors[0] and "duplicate" in errors[0]

    def test_distinct_outcome_keys_within_step_are_accepted(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {"key": "approved"},
                    {"key": "needs-rework"},
                ]
            }
        )
        assert validate_routing_config(pipeline) == []

    # Scenario: validate.py rejects a route declared without a key (R6)
    def test_route_without_key_is_rejected(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 2},
                    }
                ]
            }
        )
        errors = validate_routing_config(pipeline)
        assert any("route" in e and "key" in e for e in errors)
        assert any("03_execute/reviewer" in e for e in errors)

    def test_key_without_route_is_accepted(self):
        pipeline = _two_step_pipeline(
            step_b_overrides={"outcomes": [{"key": "approved"}]}
        )
        assert validate_routing_config(pipeline) == []

    # Scenario: validate.py rejects max_cycles outside the allowed range (R3b) -- schema check
    def test_max_cycles_upper_bound_violation_is_rejected_by_schema(self):
        schema = json.loads(SCHEMA_PATH.read_text())
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 11},
                    }
                ]
            }
        )
        validator = jsonschema.Draft7Validator(schema)
        outcomes_errors = [
            e for e in validator.iter_errors(pipeline)
            if "outcomes" in "/".join(str(p) for p in e.absolute_path)
        ]
        assert len(outcomes_errors) >= 1

    def test_max_cycles_lower_bound_violation_is_rejected_by_schema(self):
        schema = json.loads(SCHEMA_PATH.read_text())
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 0},
                    }
                ]
            }
        )
        validator = jsonschema.Draft7Validator(schema)
        outcomes_errors = [
            e for e in validator.iter_errors(pipeline)
            if "outcomes" in "/".join(str(p) for p in e.absolute_path)
        ]
        assert len(outcomes_errors) >= 1

    # Scenario: step declaring outcomes with routes AND review_loop is rejected (RV-002)
    def test_outcomes_with_route_and_review_loop_is_rejected(self):
        """A step must not declare both an outcomes route and review_loop."""
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 2},
                    }
                ],
                "review_loop": {
                    "re_invoke": "03_execute/builder",
                    "max_cycles": 3,
                },
            }
        )
        errors = validate_routing_config(pipeline)
        assert len(errors) == 1
        assert "mutually exclusive" in errors[0]
        assert "03_execute/reviewer" in errors[0]

    def test_outcomes_route_without_review_loop_is_accepted(self):
        """A step with outcomes routes but no review_loop passes validation."""
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [
                    {
                        "key": "needs-rework",
                        "route": {"re_invoke": "03_execute/builder", "max_cycles": 2},
                    }
                ],
            }
        )
        assert validate_routing_config(pipeline) == []

    def test_outcomes_key_only_with_review_loop_is_accepted(self):
        """A step with outcome keys (no routes) may also declare review_loop."""
        pipeline = _two_step_pipeline(
            step_b_overrides={
                "outcomes": [{"key": "approved"}],
                "review_loop": {
                    "re_invoke": "03_execute/builder",
                    "max_cycles": 3,
                },
            }
        )
        assert validate_routing_config(pipeline) == []


# ---------------------------------------------------------------------------
# path_rules JSON Schema
# ---------------------------------------------------------------------------

class TestPathRulesSchema:
    """Verify path_rules is recognised under defaults and individual steps."""

    @staticmethod
    def _path_rules_errors(pipeline):
        schema = json.loads(SCHEMA_PATH.read_text())
        validator = jsonschema.Draft7Validator(schema)
        return [
            error for error in validator.iter_errors(pipeline)
            if "path_rules" in "/".join(str(part) for part in error.absolute_path)
        ]

    @staticmethod
    def _rules():
        return [
            {"access": "read", "globs": ["tests/**", "docs/**"]},
            {"access": "write", "globs": ["src/**"]},
            {"access": "none", "globs": ["secrets/**"]},
        ]

    def test_valid_path_rules_on_a_step_pass_schema(self):
        assert self._path_rules_errors(
            _step(path_rules=self._rules())
        ) == []

    def test_valid_path_rules_in_defaults_pass_schema(self):
        pipeline = _step()
        pipeline["defaults"] = {"path_rules": self._rules()}
        assert self._path_rules_errors(pipeline) == []

    def test_unknown_access_level_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[{"access": "admin", "globs": ["src/**"]}])
        )
        assert errors

    def test_missing_access_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[{"globs": ["src/**"]}])
        )
        assert errors

    def test_missing_globs_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[{"access": "read"}])
        )
        assert errors

    def test_empty_globs_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[{"access": "read", "globs": []}])
        )
        assert errors

    def test_non_string_glob_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[{"access": "read", "globs": [123]}])
        )
        assert errors

    def test_unknown_rule_property_fails_schema(self):
        errors = self._path_rules_errors(
            _step(path_rules=[
                {"access": "read", "globs": ["src/**"], "extra": True}
            ])
        )
        assert errors

    def test_path_rules_are_optional_for_backward_compatibility(self):
        assert self._path_rules_errors(_step()) == []


# ---------------------------------------------------------------------------
# validate_path_rules
# ---------------------------------------------------------------------------

class TestValidatePathRules:
    """Validate path glob patterns in defaults and individual steps."""

    @pytest.mark.parametrize("pattern", [
        "src/**",
        "tests/*.py",
        "docs/file?.md",
        "src/[a-z]*.py",
    ])
    def test_valid_globs_are_accepted(self, pattern):
        pipeline = _step(
            path_rules=[{"access": "read", "globs": [pattern]}]
        )
        assert validate_path_rules(pipeline) == []

    @pytest.mark.parametrize("pattern", [
        "/etc/passwd",
        "../secrets/**",
        "src/../secrets/**",
        "src\\\\private/**",
        "src/[abc",
        "src/[]",
    ])
    def test_invalid_globs_are_rejected(self, pattern):
        pipeline = _step(
            path_rules=[{"access": "read", "globs": [pattern]}]
        )
        errors = validate_path_rules(pipeline)
        assert len(errors) == 1
        assert pattern in errors[0]

    def test_invalid_glob_in_defaults_is_rejected(self):
        pipeline = _step()
        pipeline["defaults"] = {
            "path_rules": [
                {"access": "none", "globs": ["../private/**"]}
            ]
        }
        errors = validate_path_rules(pipeline)
        assert len(errors) == 1
        assert "defaults.path_rules" in errors[0]

    def test_invalid_glob_on_step_is_rejected(self):
        pipeline = _step(
            path_rules=[{"access": "write", "globs": ["../private/**"]}]
        )
        errors = validate_path_rules(pipeline)
        assert len(errors) == 1
        assert "03_execute/coder" in errors[0]

    def test_valid_globs_in_defaults_and_steps_are_accepted(self):
        pipeline = _step(
            path_rules=[{"access": "write", "globs": ["src/**"]}]
        )
        pipeline["defaults"] = {
            "path_rules": [
                {"access": "read", "globs": ["docs/**"]}
            ]
        }
        assert validate_path_rules(pipeline) == []

    def test_missing_path_rules_remains_valid(self):
        assert validate_path_rules(_step()) == []
