# Feature: test-reviewer agent (req 3.3)

## Scenario: test file missing observable is flagged as blocking

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer reads the test file and finds no observable present in a test case
Then test-reviewer produces a blocking finding citing the missing observable for that test case

## Scenario: hardcoded expected value is flagged as blocking

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer reads the test file and finds an expected value that is not sourced from the scenario
Then test-reviewer produces a blocking finding citing the unsourced expected value for that test case

## Scenario: comparison not using declared oracle is flagged as blocking

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer reads the test file and finds a comparison that does not use the declared oracle
Then test-reviewer produces a blocking finding citing the incorrect comparison for that test case

## Scenario: oracle that passes when expectation fails is flagged as blocking

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer evaluates an oracle against an input where the expectation does not hold
Then test-reviewer produces a blocking finding noting the oracle passes when it should fail

## Scenario: oracle that fails when expectation holds is flagged as blocking

Given test-writer has committed a test file containing an executor test
When test-reviewer evaluates a declared oracle against an input where the expectation holds
Then test-reviewer produces a blocking finding noting the oracle fails when it should pass

## Scenario: parameters containing logic are flagged as blocking

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer reads the test file and finds a parameter that contains logic rather than pure data
Then test-reviewer produces a blocking finding citing the non-data parameter

## Scenario: blocking findings cause review outcome routing back to test-writer

Given test-reviewer has produced at least one blocking finding after checking a test file
When test-reviewer writes its result
Then test-reviewer returns `outcome: "review"` and the pipeline routes the work item back to `test-writer`

## Scenario: all checks pass and test-reviewer returns complete

Given test-writer has committed a test file for a changed code-backed step
When test-reviewer checks observable, expected value, oracle comparison, oracle failure behaviour, and parameters and finds no issues
Then test-reviewer returns `outcome: "complete"` and the pipeline does not route back to `test-writer`

## Scenario: test-reviewer is positioned after test-writer and before validate-test-design

Given `pipeline.json` is updated as part of this sub-issue
When the pipeline dependency chain is inspected
Then `test-reviewer` depends on `test-writer` and `validate-test-design` depends on `test-reviewer`, not directly on `test-writer`

## Scenario: test-reviewer produces no commits and edits no files

Given test-reviewer has run against test files committed by test-writer for a changed code-backed step
When the repository state is inspected after test-reviewer exits
Then no new commit has been added, no tracked file has been modified, and test-reviewer output is confined to its result file

## Scenario: test-reviewer completes cleanly when no code-backed step or executor is in scope

Given the current issue contains no code-backed step and no executor
When test-reviewer runs for that issue
Then test-reviewer returns `outcome: "complete"` with a note that no applicable targets were found, and produces no findings
