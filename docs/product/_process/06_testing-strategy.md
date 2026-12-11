# Testing Strategy

**Version:** 0.1  
**Status:** Draft for review  
**Folder:** `docs/product/_process`

---

## Purpose

This document defines how the repository tests what it builds, and how that closes the loop from product specification to executed tests and back from escaped defects to the specification.

The process standards in this folder already describe the chain: product intent, capability, user story, Gherkin scenario, test, evidence (`01_ai-first-product-engineering.md`, `04_ai-agile-implementation.md`). The standards require it (STD-PROC-008, STD-PROC-012, STD-PROC-032, STD-TEST-007). What is missing is the mechanism that makes it true. This document sets the approach so that the work already proposed in issues #303, #849, #868, #873, #874 and #875 is one design, not six.

It is a design for review. It changes no code, pipeline, standard or issue. Section 14 lists what is decided and what is still open.

---

## 1. How this strategy is judged

The criteria come first so the strategy can be checked against them, not against the author's intent.

| ID | Criterion |
| --- | --- |
| C-1 | **Closes the loop.** Every behaviour traces from specification to an executed test and its result, and every escaped defect traces back to a scenario or test that now covers it. |
| C-2 | **Mechanical, not conventional.** Whether the loop is closed is decided by a script that fails, not by a reviewer noticing. |
| C-3 | **Aimed at the failures we have.** It would have caught the bug classes in section 2.1. |
| C-4 | **Same result in every mode and place.** Headless, interactive, restricted sessions and client repositories give the same answer. |
| C-5 | **Fast feedback without a weaker gate.** Cheap scoped runs inform the work; the merge gate is never scoped. |
| C-6 | **Deterministic where possible.** A model is used only for what a script cannot do: writing assertion logic, and judging whether a failure is for the right reason. |
| C-7 | **Tool-agnostic.** A client repository can use its own language and runner behind one interface. |
| C-8 | **Incremental.** No mass rewrite of existing tests or feature files. |

---

## 2. Evidence

### 2.1 The failures we are seeing

The count of `[BUG]` issues raised per ISO week in this repository, weeks 42 to 50 of 2026, was 2, 5, 0, 1, 4, 4, 7, 5, 4 (from issue titles, counted on 8 December so week 50 was incomplete; method in Appendix A). That is not conclusive on its own: part of any rise is better detection, since the reviewer now reports more and the interactive paths are exercised harder. Client repositories were reported to be raising bugs too; they are not visible from this repository and are not counted here.

The bugs fixed in the last weeks fall into five classes:

| Class | Examples | Why existing tests missed it |
| --- | --- | --- |
| Two modes, tested in one | #865 interactive `commit_after` had no worktree to push from; #871 the `-i` path gets no invocation mode; #861 slash-command names collided; #821 restricted sessions cannot use GraphQL | The headless or CI path was tested; its sibling had no test |
| Failures at the seams between steps | #822 checkout left on the issue branch; #823 epic branch and labels not created; #815 epic-completion guard blocked; #824 stale `:wip` labels stalled other items | Unit tests with mocked `gh` and `git` pass while the real sequence breaks |
| Agent behaviour | #871: a review-cycle coder took the prompt for a re-run of its build and committed nothing | No test observes what an agent does; the cause was found by reading a session transcript by hand |
| Silent defaults and noisy warnings | An absent invocation mode defaults to Mode A; completing steps recorded an empty summary; every run logs the same three warnings | Nothing fails, so nothing is noticed |
| Tests that do not test the fix | #868, and finding RV-002 on PR #872: a helper is unit-tested and the call site that wires it in is checked only by reading source | A test can pass whether or not the bug exists |

### 2.2 The current state

Measured on `main` on 2026-12-11 (method and limits in Appendix A):

| Measure | Value |
| --- | --- |
| Feature files in `docs/features/` | 69 |
| Gherkin scenarios in them | 581 |
| Scenario titles that appear verbatim anywhere under `tests/` | 180 (31%), a lower bound |
| Test functions | about 2,700 in 75 Python and 15 shell test files, plus 2 integration files |
| Cases the suite reports passing, including parametrised ones | 2,819 at the last full run |
| Test markers in use | 27 uses of `pytest.mark`; no scope or level concept |
| What CI runs on a pull request | the whole suite, every time (`.github/workflows/test.yml`) |

The 31% figure is a lower bound because a test may name its scenario in different words. It is still evidence that the chain is not what the standards say it is: STD-PROC-032 would fail the cycle for each scenario without a realising test.

### 2.3 What already exists on paper

- **Standards.** STD-PROC-008 (the feature file is the testable spec), STD-PROC-012 (every artefact is generated from its upstream source and traceable back), STD-PROC-032 (regenerate behaviour-test bindings from the Gherkin spec each cycle; drift fails the cycle; pure unit tests are excluded from drift), STD-TEST-007 (behaviour tests realise the Gherkin spec), STD-TEST-011 (new public behaviour needs a test), STD-TEST-012 (unit tests make no real network or filesystem calls).
- **Process documents.** `01_ai-first-product-engineering.md` has the build phase "generates tests that realize the scenarios"; `04_ai-agile-implementation.md` says test specifications should be generated from BDD scenarios.
- **The pipeline.** `.claude/AGENTS.md` and `PRODUCT.md` document a `test-scenarios` task list populated by "the step that writes the scenarios" and ticked by "the step that runs them". `.claude/AGENTS.md` marks both steps as not built, and no such step is in `pipeline.json`.
- **Issue #303**, "formalise deterministic, tech-stack-aware test generation from Gherkin feature files", open since 14 August. It states this problem and the goal precisely. It was never started: its classifier run failed with a credit-balance error and the `issue-classifier:failed` label has stayed on it.

### 2.4 How the feature-file format came to differ from Gherkin

The feature files are not native Gherkin, and that was a deliberate choice, not an accident:

- The original process documents use real feature files (`bdd/public-repository/search-public-trees.feature` in `03_roadmap-specification.md`), and issue #236 records that the standards "describe the chain in terms of a real Cucumber-style `.feature` file".
- The `prd-writer` agent authors scenarios in the Markdown body of a GitHub issue, as `#### Scenario:` headings with bold `**Given**`, `**When**` and `**Then**` lines. That is what a person reads and approves at the `prd-writer:approved` gate.
- On 21 July 2026, #236 aligned the standards to a flow in which the approved scenarios are mechanically copied into `docs/features/{feature}.md`, and proposed replacing "Gherkin `.feature` file" language with that path. The first feature files were committed from 2 November 2026 (#657, #658), after `prd-docs-updater` gained the copy step.
- The choice has a cost that was not weighed in #236 or #303, as far as the records show: a native Gherkin runner reads `.feature` files with a keyword at the start of each line, so it sees our headings as comments and our bold steps as unrecognised text. Nothing in `docs/features/` can be executed by a standard runner.
- The format is also held together by convention: #771 was a script whose heading-level regex did not match what `prd-writer` writes.

This strategy reverses that choice (section 5).

### 2.5 The gap

The standards describe the loop. The pipeline does not implement it, and the feature files cannot be run by a standard tool: the coder writes tests by hand and links them with a comment; the reviewer checks the link by reading; nothing runs a scenario from its Gherkin text; nothing tells a unit test from a product test; nothing distinguishes a scoped run from the gate; nothing observes agent behaviour.

---

## 3. Principles

1. **The feature file is the source of truth for product behaviour.** Tests of product behaviour are derived from it by script, never the reverse.
2. **A result is a fact before it is a judgement.** A script reports what ran and what failed; a reviewer, human or agent, judges whether that is enough.
3. **One interface, many runners.** The pipeline calls one standard command; a repository decides what is behind it.
4. **The gate is always the whole suite.** Anything faster is feedback.
5. **Fail loudly.** A missing input blocks with a named reason; it does not fall back to a default that hides the problem.
6. **Escaped defects close the loop.** A bug is not fixed until the specification or test that should have caught it exists and is shown to fail without the fix.

---

## 4. Kinds of test

Five kinds of test are in play. They differ in who writes them, what they are derived from, and what they are for.

| Kind | Tests | Derived from | Written by | Fails before the work | Runs |
| --- | --- | --- | --- | --- | --- |
| **Unit test** | a unit of code (function, class, module) in isolation, with external boundaries faked | the code and the issue's requirements | the coder, by hand | not required | every cycle |
| **Product test** | observable product behaviour through the real entry point | exactly one feature scenario (or one Outline row) | generated by script; only its step definitions are hand-written | always: red until the behaviour exists | every cycle |
| **Smoke test** | the orchestrator end to end on a fixture repository, in each execution mode | the flows in `pipeline.json` | the coder, by hand | not required | every cycle |
| **Agent behaviour test** | what a real agent does on a fixed situation, asserted on its tool-call trace | recorded real failures and the agent's contract | the coder, by hand | not required | on prompt change and nightly |
| **Conformance test** | that a prompt, schema or document contains what a rule requires | the rule | the coder, by hand | not required | every cycle |

### 4.1 Unit tests and product tests are a hybrid

A product test is generated from a scenario, but its Given, When and Then steps run hand-written step definitions. The scenario and its structure are generated; the realisation is written. Unit tests stay hand-written and need no scenario.

Boundary rules:

- Behaviour that appears in a feature scenario is covered by a product test. A unit test is never the only evidence for a scenario.
- A product test asserts what a user or caller can observe, not internals. Internals are covered by unit tests.
- The coder never edits a generated product test. It changes only when its scenario changes.
- A bug fix changes or adds a scenario when the faulty behaviour is product behaviour, and a unit test when it is internal. Either way the revert-the-fix check (section 9) applies.
- Generated product tests carry a `product` marker. Unit tests need none.

STD-PROC-032 already excludes pure unit tests from drift, which matches this split.

### 4.2 What each kind is for

Unit tests make a change safe to make. Product tests prove that what was specified was built. Smoke tests prove the parts work together in every mode. Agent behaviour tests prove an agent does what its prompt claims. Conformance tests keep text the system depends on from being edited away.

---

## 5. Feature files: format, layout and migration

### 5.1 Conform to Gherkin

Feature files are native Gherkin: plain-text `.feature` files with `Feature:`, `Background:`, `Scenario:`, `Scenario Outline:` and `Examples:`, a keyword at the start of every step line, and `@tags`. Any standard runner can read them without a conversion step. The Markdown form is retired.

This follows C-7 and the repository's own standards, and it removes the conversion that the generator would otherwise need (section 2.4).

### 5.2 Layout: capability folders

Feature files are organised under capability folders:

```text
docs/features/
    {capability}/
        {feature}.feature
```

- A capability is the canonical unit of product, roadmap and delivery (STD-PROC-013), so a capability folder holds the behaviour that capability specifies.
- One `Feature:` per file. Text written under the `Feature:` line is its description.
- Tags carry what a repository wants to select by, such as a component or a `lite` marker; what a tag means is the repository's own decision.
- The files stay under `docs/features/`, so the many existing references to that folder need only the path below it updated (section 5.5).

### 5.3 Authoring flow after the change

- `prd-writer` writes the acceptance criteria in the issue body as a fenced `gherkin` block in standard syntax, so a person still reads and approves it in Markdown and there is no ongoing conversion.
- `prd-docs-updater` extracts the block verbatim into the capability folder as a `.feature` file. The copy stays mechanical: extraction, not conversion.
- The scenario counter and the PDD measurement script (#759, #771) read the fenced block.

### 5.4 The one-off migration script

A script, `scripts/migrate_features_to_gherkin.py`, converts the existing Markdown feature files. It is run once, by a person, and is never run by the pipeline.

1. **Propose.** A dry run reads every file in `docs/features/` and writes a proposed mapping from file to capability folder, for a person to review and edit. The script does not guess silently.
2. **Convert.** It applies the reviewed mapping and rewrites each file: `# Feature: X` becomes `Feature: X`; the prose under it becomes the feature description; `## Scenario:` becomes an indented `Scenario:`; bold keywords become plain `Given`, `When`, `Then`, `And` and `But` lines; `<!-- R1 -->` comments become `# R1` comments so the requirement trace is kept.
3. **Validate.** It parses every output with the standard Gherkin parser and checks the counts against the input. A mismatch stops it.
4. **Report.** It lists every reference to an old path (section 5.5) and does not rewrite them.
5. **Refuse to repeat.** It refuses to run if a destination exists, because it is a one-off.

Rename and conversion go in separate commits so history follows the files.

The conversion is mechanical because the files are uniform. Measured on `main` on 2026-12-11 (Appendix A): 69 feature files, each with one `# Feature:` title; 581 scenarios; 1,819 step lines, all in the `**Keyword**` form; no Scenario Outlines and no tables; 5 HTML comments; 17 lines of free prose, all under a feature title. The counts are the validation target: 69, 581 and 1,819.

### 5.5 What the change touches

About 100 references to `docs/features` outside the feature files themselves: 23 test files, the standards (`STD-PROC-005`, `STD-PROC-008`, `STD-PROC-012`, `STD-PROC-032`, `STD-TEST-007`, `STD-TEST-010`), the process documents, `scripts/`, `pipeline/`, and the `prd-writer`, `prd-docs-updater`, `coder` and `pr-reviewer` prompts, plus the measurement script. These are updated as a separate change, after the migration, not by the script.

### 5.6 Consequence for generating tests

With native `.feature` files a standard runner executes the scenarios directly, so the generator no longer needs to parse Markdown. What it generates changes: the binding module that attaches a runner to each feature file, and stubs for the steps that have no definition. Section 14.2 (P-1) records the effect on the choice of runner.

---

## 6. Closing the loop

### 6.1 Forward: specification to executed test

```text
Product intent
    -> capability
    -> user story with Gherkin acceptance criteria        (prd-writer, approved at its gate)
    -> docs/features/{capability}/{feature}.feature        (prd-docs-updater, merged before build)
    -> generated product tests, red                        (feature-to-tests, script)
    -> step definitions and code, tests go green           (coder)
    -> unit tests written alongside                        (coder)
    -> gates: ci-gate, testing, review                     (script, script, agent)
    -> evidence recorded on the issue and the PR
```

The new link is "generated product tests, red". Today the coder writes tests after reading the feature file, so a scenario can be left without one unnoticed. After this strategy the tests exist before the coder starts, and an unrealised scenario is a visible red test.

### 6.2 Backward: escaped defects to specification

```text
Defect reported (client or development)
    -> issue, classified bug, with where it was found and a root-cause class
    -> a scenario is added or changed if the fault is product behaviour; a unit test if internal
    -> the new or changed test must fail on the base and pass on the fix   (revert-the-fix)
    -> the generated product test is regenerated from the scenario
```

Each bug issue records where it was found (client repository, development, review) and its root-cause class (mode parity, step seam, prompt or agent behaviour, silent default, test gap). That is what makes section 2.1 measurable instead of impressionistic.

### 6.3 What makes it mechanical

| Check | Fails when | Where |
| --- | --- | --- |
| Freshness | a committed generated test differs from the generator's output | CI, like the generated-artifacts check |
| Drift, scenario side | a scenario in a feature file in scope has no realising test | `feature-to-tests` artefact; CI |
| Drift, test side | a product test realises no scenario | CI |
| Red or undefined | a generated test fails or has an undefined step | `testing` step; CI |
| Revert-the-fix | on a `bug` issue, the changed tests pass without the fix | `testing` step |

STD-PROC-032 states the drift rule already; these are its enforcement.

---

## 7. How it fits the pipeline

### 7.1 The flow

The relevant part of `standard-delivery`, with the new steps marked:

```text
prd-writer -> create-docs-pr -> prd-docs-updater -> merge-docs-pr -> create-pr
    -> feature-to-tests (new, script, commits)
    -> coder (agent)
    -> ci-gate (script)
    -> testing (new, script)
    -> merge-conflict (agent)
    -> pr-reviewer (agent)
```

| Step | Kind | What it does | Outcomes |
| --- | --- | --- | --- |
| `feature-to-tests` | script, commits to the issue branch | Generates product tests from the feature files changed by the issue's merged docs PR; skips scenarios already realised by a hand-written test; lists undefined steps | `complete`; `blocked` if a feature file does not parse |
| `coder` | agent | Writes step definitions, code and unit tests until the generated tests pass; never edits generated files | as today |
| `ci-gate` | script | Reads the GitHub checks, which run the whole suite | `complete`; `review` loops to the coder |
| `testing` | script | Runs the standard command in a worktree of the PR head with the issue's scope and level; for a `bug`, also runs the changed tests against the base source | `complete`; `review` loops to the coder; `blocked` if it cannot run |
| `pr-reviewer` | agent | Reads the `testing` artefact and judges whether a base failure is for the right reason; applies the call-site rule | as today |

The `testing` and `feature-to-tests` steps follow the existing conventions: a trigger label, dependencies, the `:skipped` label as the way out, and an artefact comment as the audit trail.

### 7.2 The merge gate

Pull-request CI and every push to `main` run the whole suite: scope `all`, level `full`. A scoped or lite result is feedback and is never the sole evidence for merging. The reason is in section 2.1: the bugs were at seams between components and modes, and a scoped run misses those.

### 7.3 Where it does not apply

- A hotfix has no docs PR, so `feature-to-tests` completes with a note. It still runs `testing`.
- Epic and `blocked` issues and the `spike` classification are excluded, as `ci-gate` excludes them.
- A client repository that has its own `pipeline/pipeline.json` replaces the shipped one in full, so it adds the steps and sets its own parameters there. How a client repository determines its own scopes, coverage per scope and `lite` set is its own decision and is outside this strategy. Adopting this in existing client repositories is tracked in those repositories.

---

## 8. The two test parameters

Every repository exposes one command, `scripts/test.sh`, with two parameters and optional test paths.

| Parameter | Meaning | Values | Default for the command | Default for the `testing` step |
| --- | --- | --- | --- | --- |
| `test_scope` | which part of the system is under test | a component name (same vocabulary as the `component:` label) or `all` | `all` | the issue's `component:` labels (several run the union; none means `all`) |
| `test_level` | how deep the run goes | `lite` (a subset of `full`, with a time bound the repository states) or `full` | `full` | `lite` |

Rules:

- With no arguments the command runs everything (`all`, `full`) and exits non-zero on any failure, so a plain call keeps today's behaviour.
- An invalid level is an error. An unknown scope runs `all` and says so, so a mistagged or untagged issue is slower and never under-tested.
- Test paths, when given, run only those and take precedence over scope and level; a runner that cannot select by path falls back to the whole scope.
- The command is non-interactive, needs no secrets beyond what the step provides, and prints a failure summary a reviewer can read.
- CI and the pipeline both call it, so they cannot disagree about what passes.
- Today there is no `scripts/test.sh`: `test.yml` runs `pytest` and the shell tests inline. This repository adopts the command first.

The step defaults to `lite` because it exists for quick feedback and the gate is separate. The command defaults to `full` so existing callers are unchanged.

---

## 9. Revert-the-fix

For an issue classified `bug`, the `testing` step runs the PR's new or changed tests twice: against the PR head, where they must pass, and against the base source with the fix removed, where at least one must fail.

- It builds a second worktree with the base version of every non-test file, using the test-file glob, and passes the changed test files as test paths.
- A failure at the base counts only if it reproduces on a second run at the base, so a flaky test cannot satisfy it.
- If no changed test fails at the base, the outcome is `review` with the reason "tests pass without the fix", which loops back to the coder, and `:skipped` releases it.
- The step records the failing output. It does not judge whether the test failed for the right reason (a test can fail on base only because it imports a symbol that did not exist); the pr-reviewer reads the artefact and reports a `tests` finding where the failure is not evidence of the bug.

This covers both kinds of test. For product behaviour it is stronger: a generated product test is red before the work by construction, so a scenario added for a bug is its own regression proof.

---

## 10. Mode and environment parity

Each behaviour that branches on execution mode (`interactive_result`, `performed_by`, spawned versus resolve-only) or on environment (GraphQL available or refused) is specified as a Scenario Outline in a `docs/features/` file for mode and environment behaviour, with every mode or environment as an Examples row:

```gherkin
Scenario Outline: A committing step pushes its work
  Given a step that declares commit_after and has committed work
  When it completes in a <mode> run
  Then its commits are on the issue branch

  Examples:
    | mode                |
    | headless            |
    | interactive-result  |
```

The scenarios become product tests through `feature-to-tests`. A small test scans the orchestrator for conditions on `interactive_result`, `performed_by` and the GraphQL fallbacks, and fails when one is not named by a scenario. That is what would have caught #865: the headless row existed in practice and the interactive row did not.

---

## 11. Agent behaviour

Some failures cannot be found by deterministic tests because they are the agent's behaviour. #871 is the case: a coder re-invoked after REQUEST CHANGES received a prompt identical to its first, never read its environment, took each cycle for a re-run, and committed nothing. Every test passed.

The approach, specified in #874 and consistent with #849:

- A harness runs a real agent on a fixed fixture, using the orchestrator's own prompt assembly, and records the session transcript, the result file and any commits.
- Assertions are on the tool-call trace, not the prose: for example that a review-mode coder reads the review artefact before it writes its result, or that a pr-reviewer reads the PR-head files and not the local checkout.
- Each case runs several times and passes at a stated rate; a model is not deterministic. The harness reports pass rate, result validity, turns and cost.
- The suite does not run on every pull request. It runs when an agent prompt, the prompt assembly or a case changes, and nightly, under a stated cost ceiling.
- A case is made from a recorded failed run and a short description; the #871 case is built that way and must fail on the prompt as it was before the fix.

The agent-behaviour harness is the only place a model sits in the test loop. Everything else in this strategy is deterministic (C-6).

---

## 12. Failing loudly

These silent behaviours each hid a defect and are changed to fail:

| Today | Becomes |
| --- | --- |
| A missing `AI_AGILE_INVOCATION_MODE` for a re-invoke target defaults to Mode A | the step blocks with a named reason |
| A `result.json` with an empty `summary` is accepted | it is rejected as malformed |
| A review cycle in which the coder commits nothing counts as a normal cycle (partly addressed in #871) | it is surfaced, and the closing announcement carries the step's own summary |
| `sweep-repo-root` exiting 1, the MI-6 `creates_issues` warning for steps that never create issues, and the 403 kind probe warn on every run | each is fixed or removed, then the smoke test fails on any warning not on a reviewed allowlist |

---

## 13. Measuring progress

Three measures, each computable by script:

| Measure | What it shows | Baseline |
| --- | --- | --- |
| Scenarios realised: the share of scenarios in scope with a realising test | whether the loop is closed | 31% by verbatim title, a lower bound (section 2.2) |
| Bugs per week by where found and by root-cause class | whether quality is moving, and where it leaks | counts by week in 2.1; the two new fields start the classification |
| Drift count: scenarios with no test plus product tests with no scenario | the cost of the gap | not yet measured |

No targets are set here. They are set once the baselines are measured, so that a target is not a guess.

---

## 14. Decisions and open points

### 14.1 Decided

| ID | Decision | Source |
| --- | --- | --- |
| D-1 | A hybrid model is allowed: generated product tests with hand-written step definitions, and hand-written unit tests | stated in review |
| D-2 | Product tests are generated by script, as a pipeline step (`feature-to-tests`), not written by an agent | stated in review |
| D-3 | Unit tests are written by the coder; product tests are an output of the design process generated from features | stated in review |
| D-4 | There are at least two test parameters: `test_scope` and `test_level` | stated in review |
| D-5 | How a client repository determines its scopes, coverage and `lite` set is its own decision, not designed here | stated in review |
| D-6 | The orchestrator is a configurable CI: checks are configured steps in `pipeline.json`, not separate workflows | stated in review |
| D-7 | A standard default test command exists, so no per-repository setting is needed in the common case | stated in review |
| D-8 | The merge gate runs scope `all`, level `full` | proposed in this document, not yet confirmed |
| D-9 | The `testing` step defaults to `lite`; the command defaults to `full` | proposed in this document, not yet confirmed |
| D-10 | Generation is per technology stack behind one interface, with pytest first | #303, and the repository's stack |
| D-11 | Feature files conform to the Gherkin standard: native `.feature` files, not Markdown | stated in review |
| D-12 | The existing feature files are converted by a one-off migration script, run manually | stated in review |
| D-13 | Feature files are organised under capability folders | stated in review |

### 14.2 Points needing a decision

| ID | Point | Recommendation |
| --- | --- | --- |
| P-1 | For the pytest default, should the generator emit plain test functions that call step definitions, or use a BDD runner such as pytest-bdd, where the scenarios themselves run? | Use the runner. This reverses the recommendation in the first draft of this document, which rested on the feature files being Markdown. That premise is gone (section 5), and the case for plain functions weakens: a generator that emits plain functions still has to parse Gherkin, which means a parser dependency or one written and maintained here, so the dependency is not avoided. With native `.feature` files a runner reads them directly, supports Scenario Outlines, and names the scenario in its output. The generator then produces a binding module per feature file and stubs for undefined steps in a separate module that the coder owns. Before it is adopted, confirm with the chosen runner and version that an undefined step fails only its own scenario, since the strategy depends on tests being red one at a time. A client repository may still choose another runner behind its own generator. |
| P-2 | 69% of the 581 existing scenarios have no verbatim test reference. Backfill, or grandfather? | Grandfather. Apply the drift check to feature files changed after adoption, report the existing gap as a baseline, and backfill opportunistically when a feature file is next touched. This follows #303's "forward-looking" scope and C-8. After the migration the baseline is measured by bound scenarios instead of by verbatim title. |
| P-3 | The `testing` step and `ci-gate` can both run the suite. Is the duplicated cost acceptable? | Yes, for now. `ci-gate` reads the full CI result; `testing` runs a lite, scoped run and the revert-the-fix run, which CI does not. Revisit if the cost shows in the metrics. |
| P-4 | Should the test type (unit, product) become a third parameter of the command? | No. Markers already allow selecting by type, and a third parameter adds a contract to every client repository. Add it only when a case needs it. |
| P-5 | The test-file glob that revert-the-fix uses to separate tests from source differs by language. Default or per-repository? | A default of `tests/` and `test_*`, overridable in a repository's own `pipeline.json`. |
| P-6 | How is a capability assigned to each of the 69 existing feature files? I found no list of capabilities in the repository. | The migration script proposes a mapping from file to capability for a person to review and edit, and the reviewed mapping becomes the first capability list. It starts from the vocabulary the repository already has, such as the `component:` labels and the orchestrator's own areas. |
| P-7 | How does a new issue name its capability? | `prd-docs-updater` reads it from a `capability:` label, the same way #236 proposed an explicit `feature:` label, and blocks with a named reason when it is absent, not guessing. |
| P-8 | Do the feature files stay under `docs/features/` or move to a new root such as `bdd/`? | Stay. About 100 references already point at `docs/features/`, so only the path below it changes. The process documents' `bdd/` paths are examples. |

---

## 15. Roadmap

The work maps onto the existing issues. Waves are ordered by dependency, not by effort.

| Wave | Content | Issues | Depends on |
| --- | --- | --- | --- |
| 0 | Agree this strategy; consolidate #303 and #875 into one design; update #873 and #874 to match | this document | none |
| 1 | The standard test command and test-type definitions; this repository adopts `scripts/test.sh`; the `testing` step with revert-the-fix | #873 (R1, R2, R2a, R3, R9); the test-type rule from #875 (R7) | wave 0 |
| 2 | Migrate the feature files: the one-off migration script, the capability folders, then the follow-up change to `prd-writer`, `prd-docs-updater`, the measurement script, the standards and the references | a new issue, to be raised | wave 0 |
| 3 | `feature-to-tests`: the generator, the step, the freshness check, the coder and reviewer instructions | #303 as the parent design, with #875's decisions | waves 0, 1 and 2 |
| 4 | The smoke test, parity scenarios, fail-loud changes, the call-site rule, the bug-template fields | #873 (R4 to R8) | wave 3 for parity scenarios; the rest independent |
| 5 | The agent-behaviour harness, the coder cases, then the pr-reviewer cases | #874, then #849 | wave 1 |
| Standing | The wiring test for the interactive push | #868 | none |

Waves 4 and 5 can run in parallel with waves 2 and 3 where noted.

---

## 16. Out of scope

- Generating step bodies or application code from scenarios.
- Migrating existing tests. Feature files are migrated as described in section 5.4.
- How a client repository determines its scopes, coverage per scope and `lite` set, and adopting this in existing client repositories.
- Merge or extend semantics for a repository's own `pipeline/pipeline.json`; today it replaces the shipped one in full.
- Inferring scope from the diff. Scope here is the declared component.
- Targets for the measures in section 13.

---

## Appendix A. How the evidence was measured

All measurements are of `main` on 2026-12-11 and can be repeated.

- **Bug counts per week.** All issues were listed through the GitHub REST API; the leading bracketed tag of each title (`[BUG]`, `[ENHANCEMENT]`, and so on) gave its kind; issues were grouped by ISO week of creation. Titles without a tag, and sub-issues titled `[#N - x/y]`, are not counted as bugs. The count reflects what was filed, not what was found: an unfiled bug is not in it, and the repository's own issue-raising practice changed over the period.
- **Feature files and scenarios.** Files matching `docs/features/*.md` were scanned for headings of the form `Scenario:` or `Scenario Outline:` at any heading level.
- **Scenarios with a test reference.** For each scenario title, a case-insensitive search for the exact title in the concatenated text of every Python and shell file under `tests/`. A title that a test paraphrases is not counted, so 31% is a lower bound. It does not show whether a matching test is a good one.
- **Feature file structure.** Every line of every file in `docs/features/*.md` was classified as a feature title, scenario heading, step, table row, other heading, HTML comment, rule line or prose: 69 titles, 581 scenarios, 1,819 steps in the `**Keyword**` form, no table rows, no other headings, 5 HTML comments and 17 prose lines. The 100 references are the lines outside `docs/features/` that contain the string `docs/features`, in 12 directories. The migration script's validation counts come from this measurement.
- **Test functions.** Lines matching `def test_` in `tests/*.py`, summed; parametrised cases are not expanded. The suite's own report of passing cases (2,819) includes them.
- **What the measurements cannot show.** Client repository bug rates, whether a referenced test actually asserts the scenario, and the cost of the whole suite in client repositories.

## Appendix B. References

- Standards: STD-PROC-005, STD-PROC-008, STD-PROC-012, STD-PROC-013, STD-PROC-032 (`standards/process.json`); STD-TEST-001, STD-TEST-007, STD-TEST-011, STD-TEST-012 (`standards/testing.json`).
- Process documents: `01_ai-first-product-engineering.md`, `04_ai-agile-implementation.md`.
- Issues: #236 (the July 2026 change to `docs/features/{feature}.md`), #759 (Gherkin parser), #771 (heading-level mismatch), #303 (test generation from Gherkin), #849 (pr-reviewer evaluation), #868 (wiring test), #873 (deterministic testing), #874 (agentic behaviour tests), #875 (`feature-to-tests`); fixes cited in section 2.1.
