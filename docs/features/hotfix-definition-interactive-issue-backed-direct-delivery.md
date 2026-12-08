# Feature: A hotfix is an interactive, issue-backed direct delivery

## Scenario: A hotfix needs an open issue before any branch

**Given** no open GitHub issue exists for the change
**When** a person runs `/maos-new-branch-pr` for that issue number
**Then** `new-branch-pr.sh` refuses, names the missing or closed issue, and opens no branch or PR

## Scenario: A hotfix opens the same branch and PR as the pipeline

**Given** an open issue N describing the change
**When** a person runs `/maos-new-branch-pr N`
**Then** the branch and a draft PR linked with `Closes #N` and labelled `source-issue:N` are opened, exactly as the pipeline's create-pr step would open them

## Scenario: A hotfix runs the coder and the reviewer interactively

**Given** a hotfix branch that has not been through `prd-writer`
**When** a person runs `/maos-coder-i N` and then `/maos-pr-reviewer-i N` with `--skip-dependency-check`
**Then** each step runs for that one issue, the bypass is logged, and the result is recorded as performed by a person

## Scenario: A hotfix merges only on explicit instruction

**Given** a hotfix PR whose review found no blocking findings, or whose blocking findings the person has explicitly accepted
**When** the person explicitly instructs the merge
**Then** `/maos-merge` merges the PR and closes the issue, and no earlier step merges it

## Scenario: Release notes still classify by issue link

**Given** a merged PR that follows the hotfix definition and so carries an issue-closing reference
**When** the release notes are generated
**Then** the PR appears under an issue-driven category and not under `HOTFIX`, which remains the category for a merged PR with no issue-closing reference
