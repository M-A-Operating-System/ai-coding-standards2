"""Tests for issue #967 -- parameter injection into agent step Runtime context prompts.

Scenarios traced from docs/features/step-level-parameters-agent-prompt-injection-
print-prompt-and-docs.md:
- R1: Agent step prompt includes parameters in Runtime context block
- R2: --print-prompt output includes step parameters (same resolution path as headless)
- R3: Headless and --interactive-result resolve identical parameters
- R_no_params: Agent steps without parameters have no AI_AGILE_PARAM_ entries
- R_reserved: Hyphenated keys are normalised to underscores
- R_docs: Generated pipeline-steps.md includes inherited parameters (RV-001 fix)
"""
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

from pipeline_orchestrator import (
    AgentDef,
    WorkItem,
    _resolve_agent_invocation,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent_def(parameters=None):
    return AgentDef(
        agent="03_execute/coder",
        phase="03_execute",
        objects=["issue"],
        trigger={},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test agent step",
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


def _resolve_prompt(parameters=None, invocation_mode=None):
    agent_def = _make_agent_def(parameters=parameters)
    work_item = _make_work_item()
    resolved = _resolve_agent_invocation(
        agent_def,
        work_item,
        "owner/repo",
        agent_text_override="---\nname: test\ndescription: test agent\n---\nAgent body.",
        invocation_mode=invocation_mode,
    )
    return resolved.prompt


# ---------------------------------------------------------------------------
# Scenario R1: Agent step prompt includes parameters in Runtime context
# ---------------------------------------------------------------------------

class TestAgentPromptIncludesParameters:
    def test_declared_parameter_appears_in_runtime_context(self):
        """Given a step declares parameter 'timeout' with value 30,
        the prompt's Runtime context block contains AI_AGILE_PARAM_TIMEOUT=30."""
        prompt = _resolve_prompt(parameters={"timeout": 30})
        assert "AI_AGILE_PARAM_TIMEOUT=30" in prompt

    def test_parameter_appears_in_runtime_context_section(self):
        """The parameter line is in the Runtime context block, not elsewhere."""
        prompt = _resolve_prompt(parameters={"mode": "fast"})
        ctx_start = prompt.index("## Runtime context")
        assert "AI_AGILE_PARAM_MODE=fast" in prompt[ctx_start:]

    def test_string_parameter_value_is_injected(self):
        """String parameter values are injected as-is."""
        prompt = _resolve_prompt(parameters={"env": "production"})
        assert "AI_AGILE_PARAM_ENV=production" in prompt

    def test_boolean_parameter_value_is_injected_as_lowercase_string(self):
        """Boolean parameter values are normalised to lowercase (true/false), not Python repr."""
        prompt = _resolve_prompt(parameters={"verbose": True})
        assert "AI_AGILE_PARAM_VERBOSE=true" in prompt
        assert "AI_AGILE_PARAM_VERBOSE=True" not in prompt

    def test_multiple_parameters_all_appear_in_prompt(self):
        """All declared parameters appear in the prompt."""
        prompt = _resolve_prompt(parameters={"alpha": "one", "beta": 2})
        assert "AI_AGILE_PARAM_ALPHA=one" in prompt
        assert "AI_AGILE_PARAM_BETA=2" in prompt

    def test_key_is_uppercased(self):
        """Parameter keys are uppercased in the injected line."""
        prompt = _resolve_prompt(parameters={"lower_key": "val"})
        assert "AI_AGILE_PARAM_LOWER_KEY=val" in prompt
        assert "AI_AGILE_PARAM_lower_key" not in prompt


# ---------------------------------------------------------------------------
# Scenario R2/R3: --print-prompt and headless resolve identical parameters
# (Both use _resolve_agent_invocation -- same code path, same output.)
# ---------------------------------------------------------------------------

class TestHeadlessAndPrintPromptIdentical:
    def test_resolution_is_deterministic_for_same_step(self):
        """Two calls to _resolve_agent_invocation for the same step produce
        identical Runtime context blocks, so headless and --interactive-result agree."""
        params = {"retries": 3, "mode": "strict"}
        prompt_a = _resolve_prompt(parameters=params)
        prompt_b = _resolve_prompt(parameters=params)
        assert prompt_a == prompt_b

    def test_invocation_mode_does_not_affect_parameter_lines(self):
        """AI_AGILE_INVOCATION_MODE does not change which parameters appear."""
        params = {"timeout": 60}
        prompt_initial = _resolve_prompt(parameters=params, invocation_mode="initial")
        prompt_review = _resolve_prompt(parameters=params, invocation_mode="review")
        assert "AI_AGILE_PARAM_TIMEOUT=60" in prompt_initial
        assert "AI_AGILE_PARAM_TIMEOUT=60" in prompt_review


# ---------------------------------------------------------------------------
# Scenario R_no_params: Agent steps without parameters are unaffected
# ---------------------------------------------------------------------------

class TestNoParametersUnaffected:
    def test_no_param_lines_when_step_declares_none(self):
        """A step with no parameters has no AI_AGILE_PARAM_ lines in its prompt."""
        prompt = _resolve_prompt(parameters={})
        assert "AI_AGILE_PARAM_" not in prompt

    def test_no_param_lines_when_parameters_key_absent(self):
        """An AgentDef with default (empty) parameters has no AI_AGILE_PARAM_ lines."""
        agent_def = AgentDef(
            agent="03_execute/coder",
            phase="03_execute",
            objects=["issue"],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="no parameters",
        )
        work_item = _make_work_item()
        resolved = _resolve_agent_invocation(
            agent_def,
            work_item,
            "owner/repo",
            agent_text_override="---\nname: test\ndescription: test\n---\nBody.",
        )
        assert "AI_AGILE_PARAM_" not in resolved.prompt


# ---------------------------------------------------------------------------
# Scenario R_reserved: Key normalisation (hyphens -> underscores)
# ---------------------------------------------------------------------------

class TestKeyNormalisation:
    def test_hyphenated_key_normalised_to_underscores(self):
        """A key with hyphens is injected with hyphens replaced by underscores.
        The pipeline schema (^[a-z][a-z0-9_]*$) already rejects hyphenated keys
        from real pipeline.json; this covers the injection loop's normalisation
        for any value constructed programmatically."""
        prompt = _resolve_prompt(parameters={"max-retries": 5})
        assert "AI_AGILE_PARAM_MAX_RETRIES=5" in prompt
        assert "AI_AGILE_PARAM_MAX-RETRIES" not in prompt


# ---------------------------------------------------------------------------
# Scenario R_docs: Generated per-step parameter table includes inherited params
# (RV-001 fix verification)
# ---------------------------------------------------------------------------

def _load_generate_docs():
    spec = importlib.util.spec_from_file_location(
        "generate_docs",
        REPO_ROOT / "pipeline" / "generators" / "generate_docs.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestGeneratedDocsParameterTable:
    def test_step_with_only_default_params_appears_in_table(self):
        """A step that declares no step-level parameters but inherits from
        defaults.parameters must appear in the generated Parameters table
        (RV-001: filter must use effective merged parameters, not raw step dict)."""
        generate_docs = _load_generate_docs()
        pipeline = {
            "entitlement_groups": {},
            "defaults": {"parameters": {"timeout": 60}},
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue"},
                    "steps": [
                        {
                            "agent": "03_execute/coder",
                            "phase": "03_execute",
                            "description": "no step-level params",
                            "trigger": {"label": "coder:wip"},
                            "dependencies": [],
                            "expected_effect": {"commits": True},
                            "human_gate_after": False,
                        }
                    ],
                }
            },
        }
        text = generate_docs.render_steps(pipeline)
        assert "### Parameters" in text
        assert "03_execute/coder" in text
        assert "timeout" in text

    def test_step_with_own_params_overriding_defaults_appears(self):
        """A step with both defaults and step-level parameters shows the merged result."""
        generate_docs = _load_generate_docs()
        pipeline = {
            "entitlement_groups": {},
            "defaults": {"parameters": {"timeout": 60, "retries": 3}},
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue"},
                    "steps": [
                        {
                            "agent": "03_execute/coder",
                            "phase": "03_execute",
                            "description": "overrides timeout",
                            "trigger": {"label": "coder:wip"},
                            "dependencies": [],
                            "expected_effect": {"commits": True},
                            "human_gate_after": False,
                            "parameters": {"timeout": 30},
                        }
                    ],
                }
            },
        }
        text = generate_docs.render_steps(pipeline)
        assert "### Parameters" in text
        assert "retries" in text

    def test_step_with_no_effective_params_absent_from_table(self):
        """A step with no effective parameters (empty defaults and no step params)
        does not appear in the Parameters table."""
        generate_docs = _load_generate_docs()
        pipeline = {
            "entitlement_groups": {},
            "defaults": {},
            "flows": {
                "test-flow": {
                    "description": "test",
                    "trigger": {"kind": "issue"},
                    "steps": [
                        {
                            "agent": "03_execute/coder",
                            "phase": "03_execute",
                            "description": "no params anywhere",
                            "trigger": {"label": "coder:wip"},
                            "dependencies": [],
                            "expected_effect": {"commits": True},
                            "human_gate_after": False,
                        }
                    ],
                }
            },
        }
        text = generate_docs.render_steps(pipeline)
        assert "### Parameters" not in text
