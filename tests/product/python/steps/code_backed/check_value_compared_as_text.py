# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_value_compared_as_text


@then("the value is compared as text")
def step_the_value_is_compared_as_text(world):
    result = check_value_compared_as_text(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
