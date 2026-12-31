# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_validation_lists_scenario_as_changed


@then("the validation lists the approved scenario as changed")
def step_the_validation_lists_the_approved_scenario_as_changed(world):
    result = check_validation_lists_scenario_as_changed(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
