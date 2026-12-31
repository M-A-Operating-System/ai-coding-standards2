# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_ci_names_differing_file


@then("the CI result names the file that differs")
def step_the_ci_result_names_the_file_that_differs(world):
    result = check_ci_names_differing_file(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
