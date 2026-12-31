"""Code-backed executor functions for product-verification step phrases.

These functions implement the 8 step phrases whose expected values are
determined by runtime fixture state rather than scenario text.  Each function
takes a WorkflowWorld (or None) and returns an ExecutorResult.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import ExecutorResult, apply_oracle

if TYPE_CHECKING:
    from tests.support.workflow_world import WorkflowWorld


def _fail_setup(expected: Any, reason: str) -> ExecutorResult:
    return ExecutorResult(False, None, expected, "setup_failure", reason)


def _fail_unreadable(expected: Any, reason: str) -> ExecutorResult:
    return ExecutorResult(False, None, expected, "unreadable", reason)


def _apply(oracle: str, observed: Any, expected: Any) -> ExecutorResult:
    if apply_oracle(oracle, observed, expected):
        return ExecutorResult(True, observed, expected)
    return ExecutorResult(False, observed, expected, "assertion_failure")


def check_gate_names_delivered_case(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that merge_gate.named_case contains the fixture-state delivered_case_id."""
    if world is None:
        return _fail_setup("delivered_case_id", "world is not initialised")
    delivered_case_id = world.step_outcomes.get("delivered_case_id")
    if delivered_case_id is None:
        return _fail_unreadable(
            "delivered_case_id",
            "no outcome recorded for 'delivered_case_id' in world",
        )
    named_case = world.step_outcomes.get("merge_gate.named_case")
    if named_case is None:
        return _fail_unreadable(
            delivered_case_id,
            "no outcome recorded for 'merge_gate.named_case' in world",
        )
    return _apply("contains", named_case, delivered_case_id)


def check_realising_test_baseline_failure(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that test.baseline.failure_matches_reported_reason equals 'true'."""
    if world is None:
        return _fail_setup("true", "world is not initialised")
    value = world.step_outcomes.get("test.baseline.failure_matches_reported_reason")
    if value is None:
        return _fail_unreadable(
            "true",
            "no outcome recorded for 'test.baseline.failure_matches_reported_reason' in world",
        )
    return _apply("equals", value, "true")


def check_unit_test_baseline_failure(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that unit_test.baseline.fails equals 'true'."""
    if world is None:
        return _fail_setup("true", "world is not initialised")
    value = world.step_outcomes.get("unit_test.baseline.fails")
    if value is None:
        return _fail_unreadable(
            "true",
            "no outcome recorded for 'unit_test.baseline.fails' in world",
        )
    return _apply("equals", value, "true")


def check_response_names_protected_path(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that supervision.response contains the fixture-state protected_path."""
    if world is None:
        return _fail_setup("protected_path", "world is not initialised")
    protected_path = world.step_outcomes.get("protected_path")
    if protected_path is None:
        return _fail_unreadable(
            "protected_path",
            "no outcome recorded for 'protected_path' in world",
        )
    response = world.step_outcomes.get("supervision.response")
    if response is None:
        return _fail_unreadable(
            protected_path,
            "no outcome recorded for 'supervision.response' in world",
        )
    return _apply("contains", response, protected_path)


def check_ci_names_differing_file(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that ci.named_file contains the fixture-state differing_file."""
    if world is None:
        return _fail_setup("differing_file", "world is not initialised")
    differing_file = world.step_outcomes.get("differing_file")
    if differing_file is None:
        return _fail_unreadable(
            "differing_file",
            "no outcome recorded for 'differing_file' in world",
        )
    named_file = world.step_outcomes.get("ci.named_file")
    if named_file is None:
        return _fail_unreadable(
            differing_file,
            "no outcome recorded for 'ci.named_file' in world",
        )
    return _apply("contains", named_file, differing_file)


def check_value_compared_as_text(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that executor.comparison.mode equals 'text'."""
    if world is None:
        return _fail_setup("text", "world is not initialised")
    value = world.step_outcomes.get("executor.comparison.mode")
    if value is None:
        return _fail_unreadable(
            "text",
            "no outcome recorded for 'executor.comparison.mode' in world",
        )
    return _apply("equals", value, "text")


def check_no_command_executed_from_value(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that executor.command_invocations_from_value equals '0'."""
    if world is None:
        return _fail_setup("0", "world is not initialised")
    value = world.step_outcomes.get("executor.command_invocations_from_value")
    if value is None:
        return _fail_unreadable(
            "0",
            "no outcome recorded for 'executor.command_invocations_from_value' in world",
        )
    return _apply("equals", value, "0")


def check_validation_lists_scenario_as_changed(world: "WorkflowWorld | None") -> ExecutorResult:
    """Check that validation.changed_scenarios contains the fixture-state approved_scenario_id."""
    if world is None:
        return _fail_setup("approved_scenario_id", "world is not initialised")
    approved_scenario_id = world.step_outcomes.get("approved_scenario_id")
    if approved_scenario_id is None:
        return _fail_unreadable(
            "approved_scenario_id",
            "no outcome recorded for 'approved_scenario_id' in world",
        )
    changed_scenarios = world.step_outcomes.get("validation.changed_scenarios")
    if changed_scenarios is None:
        return _fail_unreadable(
            approved_scenario_id,
            "no outcome recorded for 'validation.changed_scenarios' in world",
        )
    return _apply("contains", changed_scenarios, approved_scenario_id)
