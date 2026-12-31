"""Unit tests for the 8 code-backed executor functions (issue #1035).

STD-TEST-016: each test verifies that the check function fails (returns a
non-passing ExecutorResult) when its expectation does not hold, and passes
when it does hold.

Scenario mapping:
  check_gate_names_delivered_case passes when merge_gate.named_case contains the delivered_case_id
    -> TestCheckGateNamesDeliveredCase.test_passes_when_named_case_contains_delivered_id
  check_gate_names_delivered_case fails when merge_gate.named_case does not contain the id
    -> TestCheckGateNamesDeliveredCase.test_fails_when_named_case_missing_delivered_id
  check_gate_names_delivered_case returns setup_failure when world is None
    -> TestCheckGateNamesDeliveredCase.test_setup_failure_when_world_is_none

  check_realising_test_baseline_failure passes when observable equals 'true'
    -> TestCheckRealisingTestBaselineFailure.test_passes_when_true
  check_realising_test_baseline_failure fails when observable equals 'false'
    -> TestCheckRealisingTestBaselineFailure.test_fails_when_false
  check_realising_test_baseline_failure returns setup_failure when world is None
    -> TestCheckRealisingTestBaselineFailure.test_setup_failure_when_world_is_none

  check_unit_test_baseline_failure passes when observable equals 'true'
    -> TestCheckUnitTestBaselineFailure.test_passes_when_true
  check_unit_test_baseline_failure fails when observable equals 'false'
    -> TestCheckUnitTestBaselineFailure.test_fails_when_false
  check_unit_test_baseline_failure returns setup_failure when world is None
    -> TestCheckUnitTestBaselineFailure.test_setup_failure_when_world_is_none

  check_response_names_protected_path passes when response contains the path
    -> TestCheckResponseNamesProtectedPath.test_passes_when_response_contains_path
  check_response_names_protected_path fails when response does not contain the path
    -> TestCheckResponseNamesProtectedPath.test_fails_when_response_missing_path
  check_response_names_protected_path returns setup_failure when world is None
    -> TestCheckResponseNamesProtectedPath.test_setup_failure_when_world_is_none

  check_ci_names_differing_file passes when ci.named_file contains the file
    -> TestCheckCiNamesDifferingFile.test_passes_when_named_file_contains_differing_file
  check_ci_names_differing_file fails when ci.named_file does not contain the file
    -> TestCheckCiNamesDifferingFile.test_fails_when_named_file_missing_differing_file
  check_ci_names_differing_file returns setup_failure when world is None
    -> TestCheckCiNamesDifferingFile.test_setup_failure_when_world_is_none

  check_value_compared_as_text passes when observable equals 'text'
    -> TestCheckValueComparedAsText.test_passes_when_text
  check_value_compared_as_text fails when observable equals other value
    -> TestCheckValueComparedAsText.test_fails_when_not_text
  check_value_compared_as_text returns setup_failure when world is None
    -> TestCheckValueComparedAsText.test_setup_failure_when_world_is_none

  check_no_command_executed_from_value passes when observable equals '0'
    -> TestCheckNoCommandExecutedFromValue.test_passes_when_zero
  check_no_command_executed_from_value fails when observable equals non-zero string
    -> TestCheckNoCommandExecutedFromValue.test_fails_when_nonzero
  check_no_command_executed_from_value returns setup_failure when world is None
    -> TestCheckNoCommandExecutedFromValue.test_setup_failure_when_world_is_none

  check_validation_lists_scenario_as_changed passes when changed_scenarios contains the id
    -> TestCheckValidationListsScenarioAsChanged.test_passes_when_scenario_in_list
  check_validation_lists_scenario_as_changed fails when changed_scenarios does not contain the id
    -> TestCheckValidationListsScenarioAsChanged.test_fails_when_scenario_not_in_list
  check_validation_lists_scenario_as_changed returns setup_failure when world is None
    -> TestCheckValidationListsScenarioAsChanged.test_setup_failure_when_world_is_none
"""
from tests.support.workflow_world import WorkflowWorld
from tests.support.executors.code_backed import (
    check_ci_names_differing_file,
    check_gate_names_delivered_case,
    check_no_command_executed_from_value,
    check_realising_test_baseline_failure,
    check_response_names_protected_path,
    check_unit_test_baseline_failure,
    check_validation_lists_scenario_as_changed,
    check_value_compared_as_text,
)


def _world_with(**outcomes):
    w = WorkflowWorld()
    for k, v in outcomes.items():
        w.record_step_outcome(k, v)
    return w


class TestCheckGateNamesDeliveredCase:
    def test_passes_when_named_case_contains_delivered_id(self):
        w = _world_with(
            delivered_case_id="case-abc",
            **{"merge_gate.named_case": "closure: case-abc locked"},
        )
        result = check_gate_names_delivered_case(w)
        assert result.passed

    def test_fails_when_named_case_missing_delivered_id(self):
        w = _world_with(
            delivered_case_id="case-abc",
            **{"merge_gate.named_case": "closure: case-xyz locked"},
        )
        result = check_gate_names_delivered_case(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_gate_names_delivered_case(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_delivered_case_id_missing(self):
        w = _world_with(**{"merge_gate.named_case": "closure: case-abc locked"})
        result = check_gate_names_delivered_case(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"

    def test_unreadable_when_named_case_missing(self):
        w = _world_with(delivered_case_id="case-abc")
        result = check_gate_names_delivered_case(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckRealisingTestBaselineFailure:
    def test_passes_when_true(self):
        w = _world_with(**{"test.baseline.failure_matches_reported_reason": "true"})
        result = check_realising_test_baseline_failure(w)
        assert result.passed

    def test_fails_when_false(self):
        w = _world_with(**{"test.baseline.failure_matches_reported_reason": "false"})
        result = check_realising_test_baseline_failure(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_realising_test_baseline_failure(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_observable_missing(self):
        result = check_realising_test_baseline_failure(WorkflowWorld())
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckUnitTestBaselineFailure:
    def test_passes_when_true(self):
        w = _world_with(**{"unit_test.baseline.fails": "true"})
        result = check_unit_test_baseline_failure(w)
        assert result.passed

    def test_fails_when_false(self):
        w = _world_with(**{"unit_test.baseline.fails": "false"})
        result = check_unit_test_baseline_failure(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_unit_test_baseline_failure(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_observable_missing(self):
        result = check_unit_test_baseline_failure(WorkflowWorld())
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckResponseNamesProtectedPath:
    def test_passes_when_response_contains_path(self):
        w = _world_with(
            protected_path="docs/approved/my.feature",
            **{"supervision.response": "Commit rejected: docs/approved/my.feature is protected"},
        )
        result = check_response_names_protected_path(w)
        assert result.passed

    def test_fails_when_response_missing_path(self):
        w = _world_with(
            protected_path="docs/approved/my.feature",
            **{"supervision.response": "Commit rejected: other reason"},
        )
        result = check_response_names_protected_path(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_response_names_protected_path(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_protected_path_missing(self):
        w = _world_with(**{"supervision.response": "some response"})
        result = check_response_names_protected_path(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"

    def test_unreadable_when_response_missing(self):
        w = _world_with(protected_path="docs/approved/my.feature")
        result = check_response_names_protected_path(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckCiNamesDifferingFile:
    def test_passes_when_named_file_contains_differing_file(self):
        w = _world_with(
            differing_file="the_phrase.py",
            **{"ci.named_file": "step drift detected: the_phrase.py"},
        )
        result = check_ci_names_differing_file(w)
        assert result.passed

    def test_fails_when_named_file_missing_differing_file(self):
        w = _world_with(
            differing_file="the_phrase.py",
            **{"ci.named_file": "step drift detected: other_phrase.py"},
        )
        result = check_ci_names_differing_file(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_ci_names_differing_file(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_differing_file_missing(self):
        w = _world_with(**{"ci.named_file": "some ci output"})
        result = check_ci_names_differing_file(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"

    def test_unreadable_when_named_file_missing(self):
        w = _world_with(differing_file="the_phrase.py")
        result = check_ci_names_differing_file(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckValueComparedAsText:
    def test_passes_when_text(self):
        w = _world_with(**{"executor.comparison.mode": "text"})
        result = check_value_compared_as_text(w)
        assert result.passed

    def test_fails_when_not_text(self):
        w = _world_with(**{"executor.comparison.mode": "command"})
        result = check_value_compared_as_text(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_value_compared_as_text(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_observable_missing(self):
        result = check_value_compared_as_text(WorkflowWorld())
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckNoCommandExecutedFromValue:
    def test_passes_when_zero(self):
        w = _world_with(**{"executor.command_invocations_from_value": "0"})
        result = check_no_command_executed_from_value(w)
        assert result.passed

    def test_fails_when_nonzero(self):
        w = _world_with(**{"executor.command_invocations_from_value": "1"})
        result = check_no_command_executed_from_value(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_no_command_executed_from_value(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_observable_missing(self):
        result = check_no_command_executed_from_value(WorkflowWorld())
        assert not result.passed
        assert result.failure_kind == "unreadable"


class TestCheckValidationListsScenarioAsChanged:
    def test_passes_when_scenario_in_list(self):
        w = _world_with(
            approved_scenario_id="product-verification/step-catalogue/value-is-text",
            **{"validation.changed_scenarios": [
                "product-verification/step-catalogue/value-is-text",
                "product-verification/step-catalogue/no-command",
            ]},
        )
        result = check_validation_lists_scenario_as_changed(w)
        assert result.passed

    def test_fails_when_scenario_not_in_list(self):
        w = _world_with(
            approved_scenario_id="product-verification/step-catalogue/value-is-text",
            **{"validation.changed_scenarios": [
                "product-verification/step-catalogue/no-command",
            ]},
        )
        result = check_validation_lists_scenario_as_changed(w)
        assert not result.passed
        assert result.failure_kind == "assertion_failure"

    def test_setup_failure_when_world_is_none(self):
        result = check_validation_lists_scenario_as_changed(None)
        assert not result.passed
        assert result.failure_kind == "setup_failure"

    def test_unreadable_when_approved_scenario_id_missing(self):
        w = _world_with(**{"validation.changed_scenarios": ["some-scenario"]})
        result = check_validation_lists_scenario_as_changed(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"

    def test_unreadable_when_changed_scenarios_missing(self):
        w = _world_with(approved_scenario_id="product-verification/step-catalogue/value-is-text")
        result = check_validation_lists_scenario_as_changed(w)
        assert not result.passed
        assert result.failure_kind == "unreadable"
