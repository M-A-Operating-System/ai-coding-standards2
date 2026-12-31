# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_unit_test_baseline_failure


@then("the fix is proven by a unit test that fails on the baseline")
def step_the_fix_is_proven_by_a_unit_test_that_fails_on_the_baseline(world):
    result = check_unit_test_baseline_failure(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
