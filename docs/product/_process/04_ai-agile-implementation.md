# AI-Agile Implementation Approach

**Version:** 1.0  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

This guide covers build and review for changes with an approved design. The product owner approves behaviour and accepts risk where required. Agents prepare the work and evidence. The pipeline checks the revision and required results.

## AI-First Delivery Loop

The [AI-First Delivery Loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) defines the sequence and approval points. Implementation starts after approved design publication, case compilation, and test design validation.

---

## Capability Intake

Work should enter the implementation process as capabilities, not vague tasks.

A capability entering implementation should have:

- Stable identifier
- Product source
- Feature in scope
- Affected implementation components where known
- Business description
- Linked outcome
- Acceptance expectations
- BDD specification status
- Dependencies
- Relevant architecture guidance

If a capability lacks these elements, AI should flag the gap before implementation begins.

---

## BDD as the Implementation Contract

BDD specifications translate capability intent into executable behavior.

BDD is the contract between product design and implementation.

Example:

```gherkin
Feature: Search Public Trees

Scenario: Search for a published tree
  Given published decision trees exist
  When a user searches for "mortgage"
  Then matching decision trees are displayed
```

AI can use BDD specifications to:

- Generate tests
- Generate implementation plans
- Identify missing edge cases
- Validate expected behavior
- Explain failures

BDD should remain understandable by product, engineering, QA, and AI systems.

---

## Test Case Preparation

The approved Gherkin feature file defines the test cases. Cucumber compiles the scenarios and example rows into a concrete case inventory. The `test-writer` registers the cases where required and prepares or reuses runner bindings and fixtures. Test design validation precedes coding. An ambiguity in approved behaviour returns to PDD review.

Each result is traceable to the approved case ID, feature, capability, and tested revision. See the [Testing Strategy](06_testing-strategy.md) for the pipeline and evidence contract.

---

## Implementation Planning

AI-generated implementation plans should include:

- Capability being implemented
- Linked BDD scenarios
- Files likely to change
- Architecture patterns to follow
- Technical standards to apply
- Test strategy
- Risks
- Assumptions
- Required human decisions

Implementation plans should be reviewed before major changes are made.

---

## Code Generation and Modification

AI may generate or modify code, but code should remain subordinate to product intent and technical standards.

Code should be traceable to capabilities.

Where practical, commits and pull requests should reference capability identifiers.

Implementation should follow approved technical architecture, engineering standards, security standards, and testing standards.

---

## Evidence Generation

Evidence proves what has been delivered.

Evidence may include:

- Passing BDD tests
- Unit test results
- Integration test results
- End-to-end test results
- Deployment validation
- Security scans
- Performance results
- Operational telemetry
- Manual approval records where required

Evidence should be structured and machine-readable where possible.

Each result records the case or pack, its approved specification or test version, and the tested revision. The merge gate requires evidence for the candidate integrated with current `main`. The release record links that evidence to the exact artefact or workflow version. For changes to the PDLC, evidence also identifies the active process version and the candidate revision exercised in the fixture. Release and adoption evidence identify the process version in use. Roadmap progress follows the milestone required by the outcome.

---

## Progress Reporting

Progress should be generated from evidence.

Manual status reporting should be avoided.

Reports should answer:

- Which capabilities are verified?
- Which capabilities are in progress?
- Which capabilities have failing tests?
- Which capabilities lack BDD?
- Which outcomes are blocked?
- Which roadmap phase is closest to completion?
- Which delivered capabilities carry technical debt?

Progress should be calculated, not declared.

---

## Technical Debt Handling

AI-first implementation must distinguish between undelivered capability and technical debt.

Undelivered capability means the product behavior does not yet exist or is not yet verified.

Technical debt means the behavior exists but the implementation does not meet required standards.

AI systems should identify technical debt during implementation and verification.

Technical debt should be linked to:

- Capability
- Feature and affected implementation components
- Technical standard
- Evidence or finding
- Recommended remediation

---

## Pull Request Expectations

Pull requests should be generated or structured around capabilities.

A pull request should ideally include:

- Capability identifier
- Linked BDD specifications
- Summary of behavior delivered
- Tests added or updated
- Evidence generated
- Architecture guidance followed
- Known technical debt
- Human review areas

This makes pull requests easier for humans to review and easier for AI systems to analyze.

---

## AI Review and Human Approval

AI can perform first-level review.

AI review may check:

- Traceability
- Test coverage
- Architecture compliance
- Security standards
- Documentation updates
- Roadmap impact
- Technical debt

Human approval remains required for important changes, release decisions, and risk acceptance.

---

