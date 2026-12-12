# Product-Led Design Standard

**Version:** 1.0  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

Product-led design defines the desired behaviour and the outcomes it serves. Describe what users should be able to do and how success will be observed. The [architecture standard](05_product-architecture-and-technical-architecture.md) describes how this behaviour connects to implementation.

## Product Design Hierarchy

The product design model groups features under capabilities.

```text
Product
    ↓
Capability
    ↓
Feature
```

This hierarchy defines what the product should contain.

---

## Product

A Product is a complete business solution or product experience.

A repository may contain documentation for one product or multiple products.

Each product should have a clear product overview that describes:

- Product purpose
- Target users
- Business context
- Core outcomes
- Primary capabilities
- Major user journeys
- Design principles

The product overview should be written for both humans and AI systems.

---

## Feature

A feature defines a specific behaviour within a capability. It has a stable identity, a link to its parent capability, and approved scenarios where applicable. For example, the PDLC capability **Product Verification** contains the feature **Test Design Before Build**. Its scenarios define when implementation may start and what evidence the gate requires.

A feature can reference several implementation components. Components group implementation responsibilities and are described in the [architecture standard](05_product-architecture-and-technical-architecture.md).

## Capability

A Capability is a discrete business function delivered by the product.

Capabilities are the primary unit of AI-first implementation.

Examples:

- Search Public Trees
- View Public Tree
- Download Tree DSL
- Publish Decision Tree
- Configure SSO Provider

Capabilities should be named in business language.

Good capability names:

```text
Search Public Trees
Download Tree DSL
Publish Decision Tree
Approve User Registration
```

Poor capability names:

```text
Build Search API
Create React Component
Add Database Table
Implement Lambda Function
```

Capabilities should describe what the product enables, not how the implementation works.

---

## Capabilities as the Bridge to Implementation

Capabilities are where product design becomes executable.

Each capability should be traceable to:

- Product document
- Product features
- Implementation interfaces or components where relevant
- Business outcome
- Approved issue (Gherkin scenarios)
- Feature file
- Tests
- Evidence

The capability is the central link between product intent and implementation work.

```text
Product Design
    ↓
Capability
    ↓
Approved Issue (Gherkin scenarios) -- single approval gate
    ↓
Feature File (docs/features/{capability}/{feature}.feature)
    ↓
Test
    ↓
Implementation
    ↓
Evidence
```

---

## Writing the design

Use stable headings and IDs, explicit expectations, and examples that readers can verify. Link each feature to its capability and outcome. Record relevant implementation interfaces as references to technical architecture. Include a technology choice in the product design when it is part of the behaviour a user depends on.

## Capability Derivation

Capabilities should be derived from product documentation.

A capability should exist because a product document describes a business behavior, user outcome, or product function that requires it.

The derivation should be traceable.

Example:

```text
Product Document (docs/product/{capability}.md):
Users can search public decision trees by keyword.

Derived Capability:
Search Public Trees

Approved Issue (Gherkin scenario, authored for human review):
Scenario: Search returns matching public trees by keyword

Copied on approval to Feature File (docs/features/search-public-trees/keyword-search.feature):
Feature: Search Public Trees
  @case-public-tree-keyword-search
  Scenario: Search returns matching public trees by keyword
```

This makes the capability catalog an explicit representation of the product design.

---

## Recommended Repository Pattern

For a repository containing multiple product definitions, product documentation may be organized as:

```text
docs/
    product/
        product-a/
            overview.md
            capabilities/
        product-b/
            overview.md
            capabilities/
    features/
        {capability}/
            {feature}.feature
```

The process standards remain shared under:

```text
docs/product/_process/
```

The process folder defines how product documentation should work.

The product folder contains the actual product definitions.

The features folder holds the durable, versioned Gherkin scenarios copied from approved issues --
one file per feature under its owning capability. A multi-product repository uses capability IDs that identify their product unambiguously.

---

## Product-Led Design Workflow

Recommended workflow:

```text
1. Human defines or updates product intent.
2. AI analyzes the product document.
3. AI proposes capabilities and features.
4. Human reviews and approves the structure.
5. AI drafts an issue with capability-derived Gherkin scenarios.
6. Human reviews and approves the issue -- capability scope and scenarios approved together.
7. AI copies the approved scenarios into docs/features/{capability}/{feature}.feature.
8. The approved feature file feeds case compilation and test design before implementation.
```

See the [AI-First Delivery Loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) for the handoff from approved design through release.

---

## Product Design Completion

Product design completion is not the same as implementation completion.

Product design completion means:

- Product documentation exists.
- Features are defined under their owning capabilities.
- Capabilities are identified.
- Capabilities are linked to product intent.
- Capabilities are ready for specification.

Implementation completion is measured separately through evidence.

---

