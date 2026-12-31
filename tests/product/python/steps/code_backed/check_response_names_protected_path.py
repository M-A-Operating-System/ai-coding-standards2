# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_response_names_protected_path


@then("the response names the protected path")
def step_the_response_names_the_protected_path(world):
    result = check_response_names_protected_path(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
