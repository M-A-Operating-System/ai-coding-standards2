# Feature: Release Notes

## Scenario: Release notes extraction stops at a ## section heading

**Given** a PRD issue body containing `### Release Notes`, a short paragraph, then `## Problem Statement` with additional content
**When** `extract_release_notes_section()` is called on that body
**Then** only the short paragraph under `### Release Notes` is returned, with no content from `## Problem Statement` onward

## Scenario: Release notes extraction still stops at the next ### heading

**Given** a PRD issue body containing `### Release Notes`, a short paragraph, then `### Next Section` with additional content
**When** `extract_release_notes_section()` is called on that body
**Then** only the short paragraph under `### Release Notes` is returned, with no content from `### Next Section` onward

## Scenario: Text under 600 characters is returned unchanged

**Given** a `### Release Notes` section whose text is 599 characters or fewer
**When** `extract_release_notes_section()` is called on the body
**Then** the returned text equals the original section content, unmodified

## Scenario: Text of exactly 600 characters is returned unchanged

**Given** a `### Release Notes` section whose text is exactly 600 characters
**When** `extract_release_notes_section()` is called on the body
**Then** the returned text equals the original section content, unmodified

## Scenario: Issue-body text over 600 characters is cut to 600 with a source link

**Given** a `### Release Notes` section in an issue body whose text is 601 or more characters
**When** `extract_release_notes_section()` is called with the issue's URL
**Then** the returned text is exactly 600 characters with trailing whitespace stripped, followed by `[more](<issue_url>)` where `<issue_url>` is the URL of the source issue

## Scenario: HOTFIX PR-body text over 600 characters is cut to 600 with the PR link

**Given** a PR body containing a `### Release Notes` section whose text is 601 or more characters
**When** the HOTFIX path in `collate()` processes the PR body
**Then** the returned text is exactly 600 characters with trailing whitespace stripped, followed by `[more](<pr_url>)` where `<pr_url>` is the URL of the source PR
