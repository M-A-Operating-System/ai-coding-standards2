# Feature: Releases

## Scenario: Weekly MINOR release is mirrored to target repository

**Given** the source repository has published a release tagged `v1.3.0`
**When** the mirror-release workflow runs for tag `v1.3.0`
**Then** the target repository has an annotated tag `v1.3.0` and a Release with the same title and body as the source release

## Scenario: Mirroring an already-mirrored release is a no-op

**Given** the target repository already has a release tagged `v1.3.0`
**When** the mirror-release workflow runs for tag `v1.3.0`
**Then** the workflow exits successfully and the existing target release is unchanged

## Scenario: Non-matching tag is skipped without writing to the target

**Given** the source repository has published a release tagged `v1.3.1` (PATCH) or `v2.0.0` (MAJOR)
**When** the mirror-release workflow runs for that tag
**Then** the workflow exits successfully and no tag or release is created on the target repository

## Scenario: dry_run mode logs intended actions without writing

**Given** the workflow is dispatched manually with `dry_run` set to true and tag `v1.4.0`
**When** the mirror-release workflow runs
**Then** the workflow logs the tag and release it would create but no tag or release is written to the target repository

## Scenario: Missing or invalid token causes workflow failure without credential exposure

**Given** the `TARGET_REPO_TOKEN` secret is absent or invalid
**When** the mirror-release workflow runs
**Then** the workflow run fails with a clear error message and no value from `TARGET_REPO_TOKEN` appears in the workflow logs or any argument list
