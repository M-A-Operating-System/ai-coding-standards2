"""Tests for issue #966 -- AI_AGILE_PARAM_ environment variable injection for script steps.

Scenarios traced from docs/features/step-level-parameters-script-step-environment-variable-injection.md:
- R1: Script step receives declared parameters as environment variables
- R2: No undeclared AI_AGILE_PARAM_ variables are present for a script step
- R_reserved (replace): Declared parameter value replaces an inherited AI_AGILE_PARAM_ variable
- R_reserved (strip): Undeclared inherited AI_AGILE_PARAM_ variable is not present in the script step environment
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

from pipeline_orchestrator import AgentDef, WorkItem, invoke_script


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent_def(parameters=None, script_path=None):
    return AgentDef(
        agent="03_execute/create-pr",
        phase="03_execute",
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test script step",
        step_type="script",
        script_path=script_path,
        parameters=parameters or {},
    )


def _make_work_item(number=42, kind="issue"):
    wi = MagicMock(spec=WorkItem)
    wi.number = number
    wi.kind = kind
    wi.title = "Test issue"
    wi.url = f"https://github.com/test/repo/issues/{number}"
    wi.labels = set()
    return wi


# ---------------------------------------------------------------------------
# Scenario R1: Script step receives declared parameters as environment variables
# ---------------------------------------------------------------------------

class TestScriptStepReceivesDeclaredParameters:
    def test_declared_parameter_is_set_as_env_var(self, tmp_path):
        """Given a script step declares parameter 'timeout' with value 30,
        the script's environment contains AI_AGILE_PARAM_TIMEOUT=30."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"echo \"TIMEOUT=${{AI_AGILE_PARAM_TIMEOUT}}\" > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"timeout": 30},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        content = out_file.read_text()
        assert "TIMEOUT=30" in content

    def test_declared_parameter_value_is_string(self, tmp_path):
        """Parameter values are injected as strings regardless of their type in pipeline.json."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"echo \"${{AI_AGILE_PARAM_MAX_RETRIES}}\" > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"max_retries": 5},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        assert out_file.read_text().strip() == "5"

    def test_hyphenated_key_is_normalised_to_underscores(self, tmp_path):
        """A parameter key containing hyphens is injected with hyphens replaced by
        underscores so the result is a valid POSIX identifier fragment.

        The pipeline schema (^[a-z][a-z0-9_]*$) already rejects hyphenated keys from
        real pipeline.json; this test covers the injection loop's normalisation for any
        value constructed programmatically, e.g. in tests or future callers.
        """
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"echo \"${{AI_AGILE_PARAM_MAX_RETRIES}}\" > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"max-retries": 3},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        assert out_file.read_text().strip() == "3"

    def test_multiple_declared_parameters_are_all_injected(self, tmp_path):
        """All declared parameters are injected, one env var per parameter."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"echo \"A=${{AI_AGILE_PARAM_ALPHA}} B=${{AI_AGILE_PARAM_BETA}}\" > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"alpha": "one", "beta": "two"},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        content = out_file.read_text()
        assert "A=one" in content
        assert "B=two" in content


# ---------------------------------------------------------------------------
# Scenario R2: No undeclared AI_AGILE_PARAM_ variables are present
# ---------------------------------------------------------------------------

class TestNoUndeclaredParamVarsPresent:
    def test_no_extra_param_vars_when_only_one_declared(self, tmp_path):
        """Given a script step declares only 'timeout', no other AI_AGILE_PARAM_ vars appear."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"env | grep '^AI_AGILE_PARAM_' > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"timeout": 30},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        lines = [l.strip() for l in out_file.read_text().splitlines() if l.strip()]
        assert lines == ["AI_AGILE_PARAM_TIMEOUT=30"]

    def test_no_param_vars_when_step_declares_none(self, tmp_path):
        """A step with no parameters has no AI_AGILE_PARAM_ vars."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"env | grep '^AI_AGILE_PARAM_' > {out_file} || true\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo"
            )

        assert result.success
        content = out_file.read_text().strip()
        assert content == ""


# ---------------------------------------------------------------------------
# Scenario R_reserved: Prefix isolation -- inherited vars are stripped
# ---------------------------------------------------------------------------

class TestParamPrefixReservation:
    def test_declared_parameter_replaces_inherited_param_var(self, tmp_path):
        """Given AI_AGILE_PARAM_TIMEOUT=99 arrives via flow_env and the step declares
        timeout=30, the script sees AI_AGILE_PARAM_TIMEOUT=30 (not 99).

        invoke_script builds agent_env from an explicit allowlist; AI_AGILE_PARAM_*
        keys can only enter via flow_env. The stripping loop removes the flow_env
        value and re-injects the declared parameter at the correct value.
        """
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"echo \"${{AI_AGILE_PARAM_TIMEOUT}}\" > {out_file}\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"timeout": 30},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo",
                flow_env={"AI_AGILE_PARAM_TIMEOUT": "99"},
            )

        assert result.success
        assert out_file.read_text().strip() == "30"

    def test_undeclared_inherited_param_var_is_stripped(self, tmp_path):
        """Given AI_AGILE_PARAM_EXTRA=1 arrives via flow_env and the step declares no
        parameter named 'extra', the script does not see AI_AGILE_PARAM_EXTRA.

        invoke_script builds agent_env from an explicit allowlist; AI_AGILE_PARAM_*
        keys can only enter via flow_env. The stripping loop removes them when the
        step does not declare the corresponding parameter.
        """
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"env | grep '^AI_AGILE_PARAM_' > {out_file} || true\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={},
            script_path=str(script),
        )

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo",
                flow_env={"AI_AGILE_PARAM_EXTRA": "1"},
            )

        assert result.success
        content = out_file.read_text().strip()
        assert content == ""

    def test_inherited_param_var_stripped_even_when_not_in_allowlist(self, tmp_path):
        """AI_AGILE_PARAM_ vars that arrive via flow_env are also stripped
        unless the step explicitly declares them."""
        script = tmp_path / "capture_env.sh"
        out_file = tmp_path / "env_out.txt"
        script.write_text(
            f"#!/usr/bin/env bash\n"
            f"env | grep '^AI_AGILE_PARAM_' > {out_file} || true\n"
            f"exit 0\n"
        )
        script.chmod(0o755)

        agent_def = _make_agent_def(
            parameters={"keep": "yes"},
            script_path=str(script),
        )

        # Inject an AI_AGILE_PARAM_ key via flow_env to simulate a future path
        # that might carry them in; it must be stripped.
        flow_env = {"AI_AGILE_PARAM_INJECTED_VIA_FLOW": "leak"}

        with patch("pipeline_orchestrator.SUBMODULE_ROOT", tmp_path), \
             patch.dict(os.environ, {}, clear=False):
            result = invoke_script(
                agent_def, _make_work_item(), dry_run=False, repo="owner/repo",
                flow_env=flow_env,
            )

        assert result.success
        lines = [l.strip() for l in out_file.read_text().splitlines() if l.strip()]
        assert lines == ["AI_AGILE_PARAM_KEEP=yes"]


# ---------------------------------------------------------------------------
# Unit tests for AgentDef.parameters field and load_pipeline merging
# ---------------------------------------------------------------------------

class TestAgentDefParametersField:
    def test_parameters_defaults_to_empty_dict(self):
        agent_def = AgentDef(
            agent="test/agent",
            phase="test",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="test",
        )
        assert agent_def.parameters == {}

    def test_load_pipeline_merges_defaults_and_step_parameters(self):
        """load_pipeline populates AgentDef.parameters as defaults overridden by step values."""
        import json
        import pipeline_orchestrator as po

        raw = {
            "budgets": {"max_turns": 10, "max_wall_seconds": 300},
            "defaults": {
                "parameters": {"timeout": 60, "retries": 3},
            },
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue", "labels": ["test:wip"]},
                    "steps": [
                        {
                            "agent": "test/step-with-override",
                            "phase": "test",
                            "description": "overrides timeout",
                            "type": "script",
                            "script": "scripts/create-pr.sh",
                            "trigger": {"labels": ["test:ready"]},
                            "dependencies": [],
                            "value_add": "NEVER",
                            "parameters": {"timeout": 30},
                        },
                        {
                            "agent": "test/step-inherits",
                            "phase": "test",
                            "description": "inherits all defaults",
                            "type": "script",
                            "script": "scripts/create-pr.sh",
                            "trigger": {"labels": ["test:ready2"]},
                            "dependencies": [],
                            "value_add": "NEVER",
                        },
                    ],
                },
            },
        }

        agents = po._steps_from_flows(raw)
        by_name = {a.agent: a for a in agents}

        override = by_name["test/step-with-override"]
        assert override.parameters == {"timeout": 30, "retries": 3}

        inherits = by_name["test/step-inherits"]
        assert inherits.parameters == {"timeout": 60, "retries": 3}

    def test_load_pipeline_no_defaults_parameters(self):
        """When defaults.parameters is absent, step parameters stand alone."""
        import pipeline_orchestrator as po

        raw = {
            "budgets": {"max_turns": 10, "max_wall_seconds": 300},
            "defaults": {},
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue", "labels": ["test:wip"]},
                    "steps": [
                        {
                            "agent": "test/step",
                            "phase": "test",
                            "description": "step with own parameters",
                            "type": "script",
                            "script": "scripts/create-pr.sh",
                            "trigger": {"labels": ["test:ready"]},
                            "dependencies": [],
                            "value_add": "NEVER",
                            "parameters": {"mode": "fast"},
                        },
                    ],
                },
            },
        }

        agents = po._steps_from_flows(raw)
        assert agents[0].parameters == {"mode": "fast"}

    def test_load_pipeline_no_parameters_at_all(self):
        """When neither defaults nor step declares parameters, the field is empty."""
        import pipeline_orchestrator as po

        raw = {
            "budgets": {"max_turns": 10, "max_wall_seconds": 300},
            "defaults": {},
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue", "labels": ["test:wip"]},
                    "steps": [
                        {
                            "agent": "test/step",
                            "phase": "test",
                            "description": "no parameters",
                            "type": "script",
                            "script": "scripts/create-pr.sh",
                            "trigger": {"labels": ["test:ready"]},
                            "dependencies": [],
                            "value_add": "NEVER",
                        },
                    ],
                },
            },
        }

        agents = po._steps_from_flows(raw)
        assert agents[0].parameters == {}
