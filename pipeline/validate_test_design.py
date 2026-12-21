#!/usr/bin/env python3
"""
validate_test_design.py -- validate test design and run baseline cases.

Implements the validate-test-design pipeline step (06 s5.4, issue #896).

Responsibilities:
  1. Verify every delivered case is present in the feature files.
  2. Verify every step in each case resolves to exactly one catalogue entry.
  3. Run the cases on the baseline in an isolated worktree by case ID.
  4. Type each result: assertion_failure, setup_failure, unreadable_response,
     error.
  5. For new-behaviour cases: require assertion_failure on the baseline.
     A setup_failure, unreadable_response, error, or a pass returns to
     test-writer.
  6. Remove @pending from exactly the delivered cases on success.
  7. Verify the diff to feature files touches only @pending tag lines before
     committing; refuse and block if any other line changed.

Usage:
    python pipeline/validate_test_design.py --help

The script is designed to be called from scripts/validate-test-design.sh and
produces structured output on stdout. Exit status:
  0  success (proceed, @pending removed)
  1  blocked (a delivered case is missing, or a step is unresolvable)
  2  review (return to test-writer with a named reason)
  3  diff-safety violation (pending removal would touch non-pending lines)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from feature_files import FeatureFileError, parse_feature_file
from validate_catalogue import CatalogueError, load_catalogue, validate_feature_file


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

class DesignError(Exception):
    """A blocking validation error (missing case, unresolvable step)."""


class ReviewError(Exception):
    """A review-required error (baseline run result type requires test-writer)."""


# ---------------------------------------------------------------------------
# Case discovery
# ---------------------------------------------------------------------------

def find_feature_files(features_root: Path) -> list[Path]:
    """Return all .feature files under features_root (excluding _steps dirs)."""
    return sorted(
        p for p in features_root.rglob("*.feature")
        if "_steps" not in p.parts
    )


def load_all_cases(feature_files: list[Path], features_root: Path) -> dict[str, Path]:
    """Return a mapping of case_id -> feature_file_path for all cases.

    Raises FeatureFileError on parse errors.
    """
    case_map: dict[str, Path] = {}
    for path in feature_files:
        cases = parse_feature_file(str(path), root=str(features_root))
        for case in cases:
            case_map[case["id"]] = path
    return case_map


def verify_delivered_cases_present(
    delivered_ids: list[str], case_map: dict[str, Path]
) -> None:
    """Raise DesignError when a delivered case ID is not in the feature files."""
    for case_id in delivered_ids:
        if case_id not in case_map:
            raise DesignError(
                f"delivered case '{case_id}' is not present in the feature files"
            )


# ---------------------------------------------------------------------------
# Step resolution verification
# ---------------------------------------------------------------------------

def verify_step_resolution(
    feature_files: list[Path], features_root: Path
) -> None:
    """Raise DesignError when any step resolves to 0 or >1 catalogue entries.

    Loads the step catalogue for each feature file's capability and validates
    every step in each file.
    """
    schema_path = HERE / "schemas" / "step-catalogue.schema.json"
    if not schema_path.exists():
        # The schema ships with pipeline/ (#892). Without it the repository has no
        # catalogue contract to resolve steps against, so the check cannot run.
        print(
            "WARNING: step-catalogue schema absent; step resolution not checked",
            file=sys.stderr,
        )
        return

    import json as _json
    with open(schema_path, encoding="utf-8") as f:
        schema = _json.load(f)

    all_errors: list[str] = []
    for feature_path in feature_files:
        try:
            rel = feature_path.relative_to(features_root)
        except ValueError:
            rel = feature_path
        parts = rel.parts
        capability = parts[0] if len(parts) > 1 and parts[0] != "_steps" else ""

        try:
            entries = load_catalogue(features_root, capability, schema)
        except CatalogueError as exc:
            all_errors.append(str(exc))
            continue

        errors, _ = validate_feature_file(feature_path, entries)
        all_errors.extend(errors)

    if all_errors:
        raise DesignError("step resolution errors:\n" + "\n".join(all_errors))


# ---------------------------------------------------------------------------
# Baseline run
# ---------------------------------------------------------------------------

class BaselineResult:
    """Outcome of running one case on the baseline."""

    ASSERTION_FAILURE = "assertion_failure"
    SETUP_FAILURE = "setup_failure"
    UNREADABLE_RESPONSE = "unreadable_response"
    ERROR = "error"
    PASS = "pass"

    def __init__(
        self,
        case_id: str,
        result_type: str,
        observed: Optional[str] = None,
        expected: Optional[str] = None,
        raw_output: str = "",
    ) -> None:
        self.case_id = case_id
        self.result_type = result_type
        self.observed = observed
        self.expected = expected
        self.raw_output = raw_output

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "result_type": self.result_type,
            "observed": self.observed,
            "expected": self.expected,
        }


def run_cases_on_baseline(
    case_ids: list[str],
    repo_root: Path,
    test_command: str = "scripts/test.sh",
) -> list[BaselineResult]:
    """Run the given cases by ID on the baseline, return typed results.

    Each case is run via `scripts/test.sh --case-id <id>`, which selects
    the case by ID and overrides the @pending exclusion.
    """
    results: list[BaselineResult] = []
    with _baseline_worktree(repo_root) as run_root:
        for case_id in case_ids:
            result = _run_single_case(case_id, run_root, test_command)
            results.append(result)
    return results


@contextlib.contextmanager
def _baseline_worktree(repo_root: Path):
    """Yield an isolated detached worktree at HEAD to run the baseline in.

    The cases never run in the main working tree, so files the test command
    writes cannot leak into later git operations. A directory that is not a git
    repository is used as it is, since there is nothing to isolate from.
    """
    probe = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=str(repo_root), capture_output=True, text=True,
    )
    if probe.returncode != 0:
        yield repo_root
        return
    tmp = Path(tempfile.mkdtemp(prefix="vtd-baseline-"))
    added = subprocess.run(
        ["git", "worktree", "add", "--detach", str(tmp / "tree"), "HEAD"],
        cwd=str(repo_root), capture_output=True, text=True,
    )
    if added.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"cannot create baseline worktree: {added.stderr.strip()}")
    try:
        yield tmp / "tree"
    finally:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(tmp / "tree")],
            cwd=str(repo_root), capture_output=True, text=True,
        )
        shutil.rmtree(tmp, ignore_errors=True)


def _run_single_case(
    case_id: str, repo_root: Path, test_command: str
) -> BaselineResult:
    """Run one case and classify the result."""
    cmd = [str(repo_root / test_command), "--case-id", case_id]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return BaselineResult(case_id, BaselineResult.ERROR, raw_output="timeout")
    except (OSError, FileNotFoundError) as exc:
        return BaselineResult(case_id, BaselineResult.ERROR, raw_output=str(exc))

    output = proc.stdout + proc.stderr

    if proc.returncode == 0:
        return BaselineResult(case_id, BaselineResult.PASS, raw_output=output)

    return _classify_failure(case_id, output)


def _classify_failure(case_id: str, output: str) -> BaselineResult:
    """Classify a test failure as assertion_failure, setup_failure, etc."""
    lower = output.lower()

    # An explicit AssertionError is an assertion failure even when the output also
    # mentions setup or an error elsewhere (a test name, a log line).
    if "AssertionError" in output:
        observed, expected = _extract_assertion_values(output)
        return BaselineResult(
            case_id,
            BaselineResult.ASSERTION_FAILURE,
            observed=observed,
            expected=expected,
            raw_output=output,
        )

    # Setup / fixture failures appear as ERROR in pytest output.
    if re.search(r"\bERROR\b.*setup|setup.*\bERROR\b", output) or \
            re.search(r"fixture.*error|error.*fixture", lower):
        return BaselineResult(case_id, BaselineResult.SETUP_FAILURE, raw_output=output)

    # Unreadable response or environment unavailable.
    if re.search(r"connection.?refused|unavailable|unreachable|unreadable.?response", lower):
        return BaselineResult(
            case_id, BaselineResult.UNREADABLE_RESPONSE, raw_output=output
        )

    # pytest-style assertion output without the AssertionError keyword
    # ('E   assert 1 == 2'); an explicit AssertionError returned above.
    observed, expected = _extract_assertion_values(output)
    if re.search(r"assert.*==", output):
        return BaselineResult(
            case_id,
            BaselineResult.ASSERTION_FAILURE,
            observed=observed,
            expected=expected,
            raw_output=output,
        )

    return BaselineResult(case_id, BaselineResult.ERROR, raw_output=output)


def _extract_assertion_values(output: str) -> tuple[Optional[str], Optional[str]]:
    """Try to extract observed and expected values from pytest assertion output."""
    observed = None
    expected = None

    # pytest AssertionError with 'assert X == Y' or '+ where X = ...'
    m = re.search(r"AssertionError.*assert\s+(.+?)\s*==\s*(.+)", output)
    if m:
        observed = m.group(1).strip()
        expected = m.group(2).strip()
        return observed, expected

    # pytest's rewritten assertion line: 'E   assert 1 == 2'
    m = re.search(r"^E\s+assert\s+(.+?)\s*==\s*(.+)$", output, re.MULTILINE)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    # 'E   AssertionError: ...' style
    for line in output.splitlines():
        if line.strip().startswith("E   AssertionError:"):
            observed = line.split("AssertionError:")[-1].strip()
            break

    return observed, expected


# ---------------------------------------------------------------------------
# Validate baseline results
# ---------------------------------------------------------------------------

def validate_baseline_results(
    results: list[BaselineResult],
) -> None:
    """Raise ReviewError when any result requires returning to test-writer.

    For new-behaviour cases the baseline MUST fail with an assertion_failure.
    A pass, setup_failure, unreadable_response, or error on any case requires
    returning to test-writer.
    """
    for r in results:
        if r.result_type == BaselineResult.PASS:
            raise ReviewError(
                f"case '{r.case_id}' passed on the baseline; "
                "new-behaviour cases must fail with an assertion failure"
            )
        if r.result_type in (
            BaselineResult.SETUP_FAILURE,
            BaselineResult.UNREADABLE_RESPONSE,
            BaselineResult.ERROR,
        ):
            raise ReviewError(
                f"case '{r.case_id}' baseline run: {r.result_type}; "
                "returning to test-writer"
            )
        # ASSERTION_FAILURE is the expected outcome -- continue.


# ---------------------------------------------------------------------------
# Remove @pending from delivered cases
# ---------------------------------------------------------------------------

_PENDING_TAG_LINE_RE = re.compile(r"^(\s*)@pending(\s*)$", re.MULTILINE)
_ID_TAG_RE = re.compile(r"@id:([a-z0-9][a-z0-9-]*)")


def _scenario_id_in_file(text: str) -> list[str]:
    """Extract @id: tag values from Gherkin text."""
    return _ID_TAG_RE.findall(text)


def remove_pending_from_cases(
    delivered_ids: list[str],
    case_to_file: dict[str, Path],
) -> dict[Path, str]:
    """Remove @pending from exactly the delivered cases in their feature files.

    Returns a mapping of feature_file_path -> new_file_content for each
    file that was modified.  Does NOT write to disk; the caller decides.

    Only modifies the @pending line immediately preceding a @id: tag that
    matches a delivered case.  Leaves all other content untouched.
    """
    files_to_update: dict[Path, str] = {}

    for case_id in delivered_ids:
        path = case_to_file.get(case_id)
        if path is None:
            continue

        # Work with the latest content (may have been modified by a sibling case).
        if path in files_to_update:
            current_text = files_to_update[path]
        else:
            current_text = path.read_text(encoding="utf-8")

        new_text = _remove_pending_for_scenario(current_text, case_id)
        if new_text != current_text:
            files_to_update[path] = new_text

    return files_to_update


def _remove_pending_for_scenario(text: str, case_id: str) -> str:
    """Remove @pending from the scenario whose @id: matches the case_id leaf.

    The case_id may be capability/feature/scenario or capability/feature/scenario/row.
    The scenario @id: tag is the third segment (capability/feature/{scenario}).
    """
    # Extract the scenario-level id (the @id: tag value, which is the last
    # non-row segment).
    parts = case_id.split("/")
    # Scenario id is the third segment; row (if any) is the fourth.
    if len(parts) < 3:
        return text
    scenario_id = parts[2]

    lines = text.splitlines(keepends=True)
    result = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # Detect @pending lines.
        if _PENDING_TAG_LINE_RE.match(line.rstrip("\n").rstrip("\r")):
            # Look ahead: does the next non-empty, non-tag line or the next tag
            # contain @id:{scenario_id}?
            if _next_tags_contain_id(lines, i + 1, scenario_id):
                # Skip this @pending line.
                i += 1
                continue
        result.append(line)
        i += 1

    return "".join(result)


def _next_tags_contain_id(lines: list[str], start: int, scenario_id: str) -> bool:
    """Return True when the tag block starting at start contains @id:{scenario_id}."""
    for j in range(start, len(lines)):
        stripped = lines[j].strip()
        if not stripped or not stripped.startswith("@"):
            break
        if re.search(rf"@id:{re.escape(scenario_id)}(?![a-z0-9-])", stripped):
            return True
    return False


# ---------------------------------------------------------------------------
# Diff safety check
# ---------------------------------------------------------------------------

def check_diff_only_pending_lines(
    repo_root: Path, feature_file_paths: list[Path]
) -> Optional[str]:
    """Return an error message when the pending diff touches non-@pending lines.

    Returns None when the diff is clean (only @pending tag lines changed).
    """
    if not feature_file_paths:
        return None

    rel_paths = []
    for p in feature_file_paths:
        try:
            rel_paths.append(str(p.relative_to(repo_root)))
        except ValueError:
            rel_paths.append(str(p))

    try:
        result = subprocess.run(
            ["git", "diff", "--unified=0", "--"] + rel_paths,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "could not run git diff to verify pending-only change"

    diff_output = result.stdout
    for line in diff_output.splitlines():
        if not line.startswith(("-", "+")):
            continue
        if line.startswith("---") or line.startswith("+++"):
            continue
        content = line[1:]
        stripped = content.strip()
        # Allow @pending tag lines and blank lines.
        if stripped == "@pending" or stripped == "":
            continue
        return (
            f"pending removal would change non-@pending line: {line!r}; "
            "refusing to commit"
        )
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    repo_root_default = str(HERE.parent)

    parser = argparse.ArgumentParser(
        description="Validate test design and run baseline cases."
    )
    parser.add_argument(
        "--repo-root",
        default=repo_root_default,
        help="Repository root (default: inferred from this script's location).",
    )
    parser.add_argument(
        "--case-id",
        action="append",
        dest="case_ids",
        default=None,
        metavar="CASE_ID",
        help="Delivered case ID to validate (repeatable). "
             "When omitted, all @pending cases in docs/features/ are used.",
    )
    parser.add_argument(
        "--skip-baseline",
        action="store_true",
        help="Skip the baseline run (for validation-only checks).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and run baseline but do not write changes to disk.",
    )
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    features_root = repo_root / "docs" / "features"

    if not (repo_root / "scripts" / "test.sh").is_file():
        print(
            json.dumps(
                {
                    "outcome": "complete",
                    "summary": "scripts/test.sh absent -- testing process not adopted",
                }
            )
        )
        return 0

    if not features_root.is_dir():
        print(
            json.dumps(
                {
                    "outcome": "complete",
                    "summary": "no docs/features/ directory -- no cases to validate",
                }
            )
        )
        return 0

    if not (features_root / "_steps").is_dir():
        print(
            json.dumps(
                {
                    "outcome": "complete",
                    "summary": "docs/features/_steps/ absent -- testing process not adopted",
                }
            )
        )
        return 0

    # 1. Discover all cases in the feature files.
    feature_files = find_feature_files(features_root)
    if not feature_files:
        print(
            json.dumps(
                {
                    "outcome": "complete",
                    "summary": "no feature files found -- no cases to validate",
                }
            )
        )
        return 0

    try:
        all_cases = load_all_cases(feature_files, features_root)
    except FeatureFileError as exc:
        print(
            json.dumps({"outcome": "blocked", "summary": f"feature file error: {exc}"}),
            file=sys.stderr,
        )
        return 1

    # Determine which cases to validate.
    if args.case_ids:
        delivered_ids = args.case_ids
    else:
        # Default: all pending cases.
        delivered_ids = [
            cid for cid, path in all_cases.items()
            if _case_is_pending(cid, path, features_root)
        ]

    if not delivered_ids:
        print(
            json.dumps(
                {
                    "outcome": "complete",
                    "summary": "no pending cases to validate",
                }
            )
        )
        return 0

    # 2. Verify every delivered case is present.
    try:
        verify_delivered_cases_present(delivered_ids, all_cases)
    except DesignError as exc:
        print(
            json.dumps({"outcome": "blocked", "summary": str(exc)}),
            file=sys.stderr,
        )
        return 1

    # 3. Verify step resolution.
    delivered_files = list({all_cases[cid] for cid in delivered_ids})
    try:
        verify_step_resolution(delivered_files, features_root)
    except DesignError as exc:
        print(
            json.dumps({"outcome": "blocked", "summary": str(exc)}),
            file=sys.stderr,
        )
        return 1

    # 4. Run cases on the baseline.
    baseline_results: list[BaselineResult] = []
    if not args.skip_baseline:
        try:
            baseline_results = run_cases_on_baseline(delivered_ids, repo_root)
        except Exception as exc:
            print(
                json.dumps(
                    {"outcome": "blocked", "summary": f"baseline run error: {exc}"}
                ),
                file=sys.stderr,
            )
            return 1

        # 5. Validate baseline results.
        try:
            validate_baseline_results(baseline_results)
        except ReviewError as exc:
            print(
                json.dumps({"outcome": "review", "summary": str(exc)}),
                file=sys.stderr,
            )
            return 2

    # 6. Remove @pending from delivered cases.
    case_to_file = {cid: all_cases[cid] for cid in delivered_ids if cid in all_cases}
    updates = remove_pending_from_cases(delivered_ids, case_to_file)

    if not args.dry_run:
        # Write updated files.
        for path, new_content in updates.items():
            path.write_text(new_content, encoding="utf-8")

        # 7. Diff safety check.
        modified_files = list(updates.keys())
        diff_error = check_diff_only_pending_lines(repo_root, modified_files)
        if diff_error:
            print(
                json.dumps({"outcome": "blocked", "summary": diff_error}),
                file=sys.stderr,
            )
            # Revert the changes (restore originals) so the worktree stays clean.
            for path in modified_files:
                try:
                    subprocess.run(
                        ["git", "checkout", "--", str(path.relative_to(repo_root))],
                        cwd=str(repo_root),
                        check=True,
                        capture_output=True,
                    )
                except (OSError, subprocess.CalledProcessError) as exc:
                    print(
                        f"WARNING: could not revert {path}: {exc}; "
                        "the working tree may need manual cleanup",
                        file=sys.stderr,
                    )
            return 3

    result = {
        "outcome": "complete",
        "summary": (
            f"validated {len(delivered_ids)} case(s); "
            f"removed @pending from {len(updates)} file(s)"
        ),
        "baseline_results": [r.to_dict() for r in baseline_results],
        "files_updated": [str(p) for p in updates],
    }
    print(json.dumps(result, indent=2))
    return 0


def _case_is_pending(case_id: str, path: Path, features_root: Path) -> bool:
    """Return True when the case in its feature file has the @pending tag."""
    try:
        cases = parse_feature_file(str(path), root=str(features_root))
        for case in cases:
            if case["id"] == case_id and case.get("pending"):
                return True
    except FeatureFileError:
        pass
    return False


if __name__ == "__main__":
    sys.exit(main())
