# Feature: test-writer agent and pipeline.json registration (req 3.2)

## Scenario: test-writer agent file and pipeline registration have correct parameters

Given the repository contains `pipeline.json` with the `test-writer` step registered under `03_execute`
When a developer reads the `parameters` block for the `test-writer` step
Then both `target` and `generator` keys are present with valid values

## Scenario: slash commands invoke the test-writer agent

Given `pipeline.json` registers the `test-writer` step with its command configuration
When the `/maos-test-writer` or `/maos-test-writer-i` slash command is generated
Then the generated command invokes the `test-writer` agent step in the pipeline

## Scenario: agent runs generator and commits fixtures to build branch

Given a qualifying issue is active on the build branch and the step's `parameters` include a valid `generator`
When the test-writer agent runs on that issue
Then the agent invokes the configured generator, adds the resulting fixture and executor files, and commits them to the build branch with a clean working tree

## Scenario: agent blocks when a required product decision is missing

Given a qualifying issue exists where a required product decision for the test-writer step is absent
When the test-writer agent runs on that issue
Then the agent returns `outcome: "blocked"` with a message naming the specific missing decision
