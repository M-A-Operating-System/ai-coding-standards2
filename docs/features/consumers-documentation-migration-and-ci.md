# Feature: Consumers, documentation, migration, and CI

## Scenario: the coder treats every blocking finding as required

**Given** a pr-reviewer review marks a simple-effort Low finding as blocking
**When** the coder runs in review mode
**Then** the coder addresses it as required work and does not wait for another blocking defect to justify the pass

## Scenario: the coder does not promote non-blocking findings

**Given** a review contains a medium-effort Low finding the orchestrator marks as not blocking
**When** the coder runs in review mode
**Then** the coder does not treat it as required work

## Scenario: the documentation describes the grid

**Given** the standards doc and the pr-reviewer feature scenarios
**When** they are read
**Then** they state the severity-by-effort outcomes and do not describe an "improvement" category that never blocks

## Scenario: a legacy finding without effort blocks and does not error

**Given** a finding with a `severity` and no `effort`
**When** `finding_blocks` evaluates it
**Then** it returns true without raising an error

## Scenario: a legacy finding without severity does not error

**Given** a finding with an `effort` and no `severity`
**When** `finding_blocks` and `derive_review_verdict` evaluate it
**Then** no error is raised

## Scenario: an unrecognised effort fails closed

**Given** a Low finding whose `effort` is not one of simple, medium or complex
**When** `finding_blocks` evaluates it
**Then** it returns true
