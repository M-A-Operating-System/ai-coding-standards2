# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_no_command_executed_from_value


@then("no command is run from the value")
def step_no_command_is_run_from_the_value(world):
    result = check_no_command_executed_from_value(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
