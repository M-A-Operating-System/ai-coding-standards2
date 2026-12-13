# Continuous Independent Agentic Product Assurance
**White Paper v0.1 — Draft for Review**  
**Date:** 12 December 2026  
**Status:** Proposed; not yet approved or implemented

## Executive Summary
Continuous Independent Agentic Product Assurance is an AI-enabled quality assurance capability that independently evaluates the complete working software product against its approved product definition. It provides a continuous, evidence-based second line of product verification outside the existing software development lifecycle (SDLC) and release tollgates.

Autonomous agents inspect approved product briefs, designs, feature specifications and acceptance criteria for completeness, consistency and testability. They exercise fully integrated applications end-to-end to identify potential discrepancies between specified and observed behavior, including functional and business-integrity defects, cross-feature failures, interface problems, regressions and deviations from defined performance, reliability and usability standards.

The capability operates in independent final UAT and production-equivalent live regression environments, or against production with appropriate safeguards. Its primary output is evidence-based **potential issues submitted to the existing SDLC issue pipeline**. Existing human review, approval and prioritization gates determine whether and when work proceeds. The assurance function does not design enhancements, approve development, control releases or replace existing automated testing.

The objective is continuous independent assurance that the full product is adequately specified, implemented as intended and operating within defined quality expectations.

## Established Assumptions
1. A fully integrated, working online product already exists.
2. The authoritative product definition comprises approved briefs, product designs, feature specifications, business rules and acceptance criteria.
3. An operational end-to-end SDLC already performs unit, feature, integration and regression testing for forward-path development.
4. Independent agentic QA operates separately from SDLC release management and tollgate processes.
5. Findings enter the existing SDLC issue pipeline and remain subject to existing human approval and prioritization controls.
6. Continuous independent assurance is an out-of-band operating process, not a continuously running agent or an SDLC pipeline stage. It may execute through scheduled batches, event-driven triggers and on-demand runs, while remaining independent of development and release workflows.

## Objects of Assurance
**Product definition assurance:** Assess completeness, internal consistency, traceability and testability of the approved product definition. Report ambiguities and missing criteria as specification issues; do not invent requirements.

**Working product assurance:** Test functional conformance, business rules, complete user journeys, cross-feature interactions, adverse conditions, UI behavior and regression against approved expectations.

**Operational product assurance:** Evaluate live product performance, reliability, availability and usability against owner-approved criteria. Where appropriate, combine synthetic journey evidence with service telemetry and incident history; agent observations alone cannot prove overall availability.

## Conceptual Operating Model
```mermaid
flowchart TD
    A[Approved product definition] --> B[Independent Agentic QA]
    C[Fully integrated working product] --> B
    D[Approved operational quality criteria] --> B
    B --> E[Evidence-based potential issues and quality measurements]
    E --> F[Existing SDLC issue pipeline]
    F --> G[Existing human review and approval]
    G --> H[Prioritized development and existing tests]
    H --> I[Deployed product]
    I --> C
```

The assurance capability operates as a parallel, out-of-band loop. Scheduled, event-triggered and on-demand executions instantiate testing agents when work is available; persistent knowledge, coverage history and findings are retained between runs. Continuous assurance does not imply continuous agent execution or token consumption.

The assurance capability autonomously determines test journeys and scenarios, maintains evidence and coverage history, and records observed behavior against the authoritative definition. It may consult existing SDLC tests for context but is not limited to reproducing their coverage.

## Execution Environments
Two deployment patterns are in scope: (a) independent final UAT combined with a production-equivalent live regression environment, and (b) controlled testing against the full production environment. The assurance process is not itself a release gate. Each observation records the application version, environment, configuration, test identity and relevant data context. Destructive or consequential testing requires safe isolation or explicit authorization; production execution is constrained accordingly.

## Findings and Evidence
Potential issues should record the affected feature or journey, authoritative requirement or quality criterion, expected behavior, observed behavior, reproduction steps, environment/version, evidence, confidence, impact and current disposition. Findings should be checked against existing issues to avoid duplicates. Repeated observations update evidence and regression history rather than generating unnecessary new tickets.

Findings may concern specification gaps, implementation defects, business-integrity violations, UI or accessibility nonconformance, performance or reliability deficiencies and regressions. Subjective design preferences are not defects without an approved criterion. No autonomous product redesign is in scope.

## Reporting
The capability reports coverage of product definitions and critical journeys, material outstanding findings, regression trends and operational measurements. Periodic operational assessments may state whether defined criteria were met, met with exceptions, not met or insufficiently assessed, with clear scope, timeframe and limitations. These reports inform existing management processes and create no additional approval authority.

## Responsibility Boundary
**Independent QA:** Discover, test, measure, document and submit potential issues; retain reproducible evidence; reassess deployed behavior.

**Existing SDLC and human governance:** Validate and disposition issues, authorize work, prioritize, design corrections, implement, test and deploy.

**Product authority:** Own and approve requirements, acceptance criteria and quality thresholds.

## Design Principles for Subsequent Versions
Agent execution, memory, scenario selection, coverage measurement, test data management and evidence integration remain design topics to elaborate. This v0.1 fixes the agreed intent and boundaries, not a completed implementation architecture.

## Implementation Design Guidance — Working Direction
The following guidance records current implementation preferences, not additional foundational assumptions or a finalized agent architecture.

### Persistent QA knowledge and independence
Accumulated QA knowledge should be version-controlled and traceable to the product definition and implementation version. Co-location in the product's GitHub repository, under a dedicated QA knowledge directory, is the preferred initial approach rather than a mandatory architectural constraint. The design must preserve logical independence, distinguish authoritative product requirements from observed behavior, and prevent agents from autonomously changing approved product definitions. Repository-level access controls may require physical separation if stronger independence is needed. Persist journeys, coverage, strategies, verified observations and issue references in Git; retain detailed execution evidence and transient orchestration state in an operational store.

### Test data and journey contracts
Use persistent synthetic personas with controlled roles and data ownership, together with isolated, resettable or persistent test datasets as appropriate. Prefer dual access to QA application data: the browser-facing product interface for human-experience testing and authorized deterministic APIs for preparation, independent outcome validation and cleanup. APIs must not replace browser execution of the journey being assessed. Each independently executable journey defines entry-state requirements, UI-based actions, expected outcomes and exit-state assertions. API-managed state enables independently runnable segments, parallelism and composition; retain complete end-to-end journeys to detect transition and cross-journey defects. Apply appropriate safeguards for production, external communications, payments and other consequential effects.

### Agent definition and execution
Begin with one general-purpose autonomous browser agent definition instantiated with different objectives, synthetic personas and bounded permissions, rather than many narrowly specialized agents. The orchestrator selects assurance objectives, allocates test data and resource/token budgets, and coordinates coverage and findings; the agent autonomously selects navigation actions within its boundaries. Provide browser interaction and visual/accessibility observation, product and QA knowledge retrieval, authorized application API access, diagnostic observation, and evidence/finding capture. The agent follows an observe–reason–act–evaluate–adapt loop, using user-visible controls for the experience under test.

Use two complementary execution modes with the same core agent definition: **journey verification** for established functional outcomes and **open exploration** for unfamiliar paths, interruptions, unexpected states and usability observations. Both produce reproducible evidence and potential issues for the same independent evaluation and existing SDLC issue process. These modes are design guidance, not an approved final decomposition of agent roles.

### Scheduled execution and consumption measurement
Execute assurance work through scheduled batches, event triggers or on-demand runs. Maintain persistent knowledge outside transient agent context. Record per-run and per-model-call input/output/cached tokens, model, duration, estimated cost, browser actions and infrastructure use. Measure cost per completed journey, cost per validated new defect and coverage achieved per unit cost. Apply execution budgets without introducing SDLC release gates.

### Independent chaos and UX evaluation profiles
The distinctive purpose of autonomous user-behavior chaos testing is to uncover unexpected user actions, interrupted journeys, adverse application states and cross-feature weaknesses that conventional tests may miss. This is distinct from infrastructure fault-injection chaos engineering. Journey verification remains a supporting capability, not the defining objective.

Start with one general-purpose autonomous browser-agent implementation and two independently executed evaluation profiles, rather than separate specialist agent implementations. The **QA chaos profile** prioritizes unexpected actions, unusual state transitions, recovery, functional integrity and cross-feature anomalies. The **UX/UI evaluation profile** prioritizes discoverability, comprehension, navigation friction, consistency, accessibility and recovery from confusing interactions. Both profiles share tools, authoritative product knowledge, evidence standards and accumulated QA knowledge; both may report either type of finding. Profiles guide exploration rather than restrict what can be discovered.

Each profile investigates independently rather than relying on the other's navigation. Whether executions run concurrently or sequentially is an operational scheduling decision, not a material architectural distinction. Agents should pursue purposeful novelty and investigate anomalies rather than simply replay scripts or click randomly. Judge effectiveness through new validated findings, previously unexplored states and interactions, reproducibility and false-positive rates, relative to execution cost; where controlled benchmarks permit, also measure missed defects. Keep user-goal completion separate from assurance success: a successful transaction can still reveal errors or severe usability friction. Treat subjective UX concerns as observations for human assessment unless grounded in approved criteria.
