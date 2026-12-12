# Step Catalogue

**Version:** 0.1  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

This document defines how the steps of a feature scenario get their meaning, and how a scenario becomes an executable product test without anyone hand-writing step definitions. It extends `06_testing-strategy.md`, which defines the product test as generated from exactly one scenario.

A step is a phrase in the product's own language. What that phrase means, what it does to the system or observes about it, and what makes a `Then` pass or fail, is a product-design decision. It is held as data owned by design, matched to scenario text by a script, and executed by a small set of generic executors. Code is written once per kind of observable, not once per sentence.

Like the testing strategy, this is part of the end-to-end process design and not the orchestration tooling design. A client repository that implements a different process, or a different runner, is not bound by it.

---

## 1. Core design principles

The design meets all of these. Each is a requirement on the design, and the section named is where it is met.

| # | Principle | Met in |
| --- | --- | --- |
| 1 | **Step meaning is a design artefact.** What a step does and what makes it pass is written down by design, in data, and not left to whoever implements it. | 2 |
| 2 | **Every outcome declares its oracle.** A `Then` step cannot exist without a stated, checkable comparison. A step that asserts nothing cannot be expressed. | 2.3 |
| 3 | **Matching is deterministic.** A step matches exactly one catalogue entry, or the scenario is rejected. A script decides, not a reader. | 4 |
| 4 | **Invalid scenarios are caught at authoring time.** A scenario that uses an unknown phrase, has no outcome, or does not parse is rejected when it is written, before any code exists. | 5 |
| 5 | **Few kinds of code, reviewed hard.** Generic executors, one per kind of observable, carry all assertion logic. Their number is small, so each can be reviewed and tested with the care a per-sentence step cannot get. | 3 |
| 6 | **The escape hatch is visible and priced.** A step the catalogue cannot express is written as code deliberately, with a stated reason, and the share of such steps is measured. | 6 |
| 7 | **Red until built.** A generated test fails while the behaviour does not exist, and the failure names the unmet outcome. | 7 |
| 8 | **The vocabulary stays small.** A new phrase is a reviewed design change, and the catalogue is measured for sprawl. | 8, 9 |

---

## 2. The step catalogue

### 2.1 What it is

The catalogue is the product's step vocabulary: a set of entries, each defining one phrase. It is data in files under `docs/features/_steps/`, one file per kind of observable, shared by every capability. It is read by scripts and by people, and it is reviewed as product documentation.

### 2.2 An entry

An entry has:

| Field | Meaning |
| --- | --- |
| `phrase` | The step text with typed parameters, for example `the issue has label {label}`. The keyword (Given, When, Then) is not part of the phrase. |
| `role` | `precondition` (arranges state), `action` (does something), or `observation` (checks an outcome). A Given matches a precondition, a When an action, a Then an observation. |
| `kind` | The kind of observable the phrase concerns, and so the executor that runs it (section 3). |
| `parameters` | The name and type of each parameter: string, integer, enumeration, regular expression, or a named table. |
| `oracle` | For an observation only: how the observed value is compared, and what it is compared with. |
| `description` | One sentence, in the product's own words, for the reader of a scenario. |

The vocabulary is the same one the product documentation uses. A phrase states intent in domain terms (`the issue is closed`), not the mechanism that produces it (`the API response field state equals closed`).

### 2.3 The oracle

Every observation declares one oracle. The oracle is one of a closed set:

| Oracle | Passes when |
| --- | --- |
| `equals` | the observed value is exactly the expected value |
| `contains` | the observed text or collection includes the expected value |
| `matches` | the observed text matches the expected regular expression |
| `absent` | the expected value is not present |
| `count` | the number of observed items is exactly, at least, or at most the expected number |
| `exists` | the expected object (a file, a label, a branch) exists |

The mode is stated in the phrase's wording, so a reader sees it. `the output contains X` and `the output equals X` are different phrases, as are `the label is present` and `the label is absent`.

A phrase whose oracle is only that something ran, or only that nothing failed, is not a valid observation. An observation of an expected value that is empty is rejected when the catalogue is validated.

### 2.4 Kinds of observable

A kind names a category of product state that executors can set up or read. The kinds the product's behaviour exercises are:

| Kind | State it concerns |
| --- | --- |
| `records` | metrics and ledger records, with their fields |
| `exit` | process exit status and error output |
| `repository` | branches, commits, pull requests and their state |
| `content` | the content of a file, document or generated prompt |
| `labels` | labels on an issue or pull request |
| `comments` | comments on an issue or pull request |

Adding a kind is a design change to this document and the catalogue, and a code change to the executors (section 8).

---

## 3. Executors

An executor is the code behind one kind. It is a Python function or small class in the repository's test support, taking the entry's typed parameters and the declared oracle, and returning pass, or fail with the observed and expected values.

- **One per kind, not one per phrase.** All phrases of a kind share one executor. Several hundred phrases need only about six executors.
- **Observe, never assume.** An observation executor reads the real state produced by the system under test, through the same interface a user or the orchestrator uses. When it cannot read the state, it fails with a named reason. It never returns pass on a missing observation.
- **The world is a fixture.** Preconditions and actions act on a test world: a throwaway repository and a fake of the external hosting service with in-memory state for issues, labels, comments, branches and pull requests, with a stub standing in for the agent runtime. Observations read the same world. The same world is the smoke test's world (`06_testing-strategy.md`, section 5.5), so the two are one piece of work.
- **Each executor is tested against its oracles.** For every oracle an executor supports, a unit test shows it passes when the expectation holds and fails when it does not, including a case where the observed value is empty or missing. A deliberate change to an executor's comparison (a mutation) is caught by those tests.
- **Executors are code reviewed as such.** They are the only place where an assertion can be written wrongly, so they are in scope for the strongest review the process has.

---

## 4. Matching

A script matches each step in a feature file to the catalogue.

- The step's keyword selects the role. The rest of the line is matched against the phrases of that role.
- A phrase's parameters are typed, so `{label}` matches a quoted string and `{count}` an integer. A value that does not fit its type is a non-match.
- A step matches **exactly one** entry. Zero matches means an unknown phrase; more than one means an ambiguous catalogue. Either rejects the scenario and names the file, the line and the phrases involved. The script never picks one.
- In a `Scenario Outline`, matching is checked on the step as written, with its placeholders, and again on each `Examples` row after substitution. A row whose value does not fit the parameter type is reported against that row.
- `And` and `But` take the role of the step before them.
- The script does not rely on a runner's dry-run exit code. It returns its own: zero only when every step of every scenario matches exactly one entry.

---

## 5. Authoring-time validation

The validator is the same script as the matcher, run when a scenario is written.

A scenario is rejected when:

- the feature file does not parse as Gherkin;
- a step matches no entry or more than one;
- a scenario has no `Then`, or a `Then` matches a role other than `observation`;
- a step uses a parameter value that does not fit its declared type.

`prd-writer` runs the validator on the acceptance criteria it writes and does not hand a PRD to a person for approval while it fails. `prd-docs-updater` runs it again before the feature file is committed. A repository's continuous integration runs it over every feature file, so a catalogue change that breaks an existing scenario fails there.

The validator also reports, without failing, the phrases used by a scenario that no other scenario uses. These are candidates for reuse or for the escape hatch, and the reader sees them at authoring time.

---

## 6. The escape hatch

Some behaviour cannot be expressed in the catalogue's kinds and oracles. A step for that behaviour is code-backed.

- A code-backed entry names a Python function in the repository's test support. The function receives the same typed parameters and returns pass or fail with observed and expected values.
- An entry is code-backed only with a stated `reason`, reviewed with the catalogue change.
- A code-backed observation still declares its oracle. The oracle states what the function compares, so a reader and a reviewer can see what it is supposed to prove.
- Code-backed entries are listed by the validator and counted (section 9).
- A code-backed function is a unit under test like any other, and is covered by a unit test that shows it fails when its expectation does not hold.

---

## 7. Generated tests

`feature-to-tests` (`06_testing-strategy.md`, section 5.4) turns each matched scenario into a test. With the catalogue it does so without hand-written step definitions:

- The generated test calls the executor for each step in order, with the typed parameters taken from the scenario, against the test world.
- The generated test is a fact about the scenario: it contains no logic that is not in the catalogue entries and the executors.
- A step with no catalogue match never reaches generation, because the validator has already rejected the scenario.
- A scenario that depends on a kind with no executor yet generates a test that fails with `no executor for kind: <kind>`. It is red and visible, and it fails only that scenario.
- Regeneration after a catalogue change updates every generated test that uses the changed phrase, so a change to a phrase's meaning cannot leave an old test behind.

Because every observation executes a real comparison against real world state, a generated test is red while the behaviour does not exist. The revert-the-fix check (`06_testing-strategy.md`, section 7) then shows that a test fails without the change and passes with it.

---

## 8. Adding to the vocabulary

| Need | What happens |
| --- | --- |
| The phrase exists | Nothing to add. The scenario matches and the test is generated. |
| A new phrase of an existing kind | `prd-writer` proposes a catalogue entry in the same change as the scenario. A person approves it at the PRD gate, with the scenario. No code is written. |
| A new kind of observable | The kind is added to section 2.4 and the catalogue. A separate issue adds the executor. Scenarios that use it fail with `no executor for kind` until it lands. |
| A behaviour the catalogue cannot express | A code-backed entry (section 6), with a reason. |

Before proposing a phrase, `prd-writer` searches the catalogue for an existing phrase that means the same thing, and reuses it.

---

## 9. Measuring the vocabulary

| Measure | What it shows |
| --- | --- |
| Steps matched: the share of steps in all feature files that match exactly one entry | whether the catalogue covers the specification |
| Phrases per kind and the share used by only one scenario | whether the vocabulary is growing without reuse |
| Code-backed share: code-backed entries as a share of all entries | how much of the behaviour needs hand-written code |
| Observations without a stated oracle | zero by construction; a non-zero count means the validator is not running |
| Executor mutation score: the share of deliberate changes to an executor that its unit tests catch | whether an executor can silently pass |

Each has a recorded baseline, and a target is set against the baseline, never before it.

---

## 10. Boundaries

This document does not define:

- The orchestrator's own design, which is in `docs/product/orchestrator/`.
- How a client repository organises its catalogue, or whether it uses one. A repository that does not use a catalogue binds steps to step definitions of its own and still follows `06_testing-strategy.md`.
- The test world's fake of the external hosting service beyond the state the kinds read. Its fidelity to the real service is the concern of the smoke test.
- How product code is generated. Product code is written by the coder to make the generated tests pass.

---

## References

- Standards: STD-PROC-005, STD-PROC-008, STD-PROC-012, STD-PROC-032 (`standards/process.json`); STD-TEST-007, STD-TEST-011, STD-TEST-012 (`standards/testing.json`).
- Process documents: `06_testing-strategy.md`, `02_product-led-design.md`.
- Prior art for the approach: Cucumber Expressions and typed parameters (cucumber.io); Aruba, the Cucumber step library for command-line applications; Robot Framework user keywords and embedded arguments; Concordion and FitNesse, where the expected value is in the specification; Gauge, where an unimplemented step is generated as a failing stub; fail-before/pass-after validation as used by SWT-Bench.
