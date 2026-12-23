#!/usr/bin/env python3
"""Gherkin section parser and PDD metrics recorder (issue #759 / #760 / #761, parts 1-3 of #507).

Reads an issue body, locates the '### Acceptance criteria (Gherkin)' section,
extracts scenarios and step lines, counts keywords by type, produces a
validated raw measurement JSON object, and appends one pdd_measurements record
to the ai-agile/metrics ledger via scripts/append-metrics-record.sh.

Usage:
    python pipeline/calculate_pdd_measurements.py --issue <N>
    python pipeline/calculate_pdd_measurements.py --backfill

The issue must carry 'prd-writer:approved'. On success, prints JSON to stdout
and 'AI_AGILE_STATUS: complete'. On failure, prints a message to stderr and
'AI_AGILE_STATUS: blocked'. When 'prd-writer:approved' is absent the script
exits cleanly without appending any record.

--backfill iterates all issues carrying 'prd-writer:approved' (open and closed),
skips any that already have a pdd_measurements record in the ledger, and writes
measurements for the rest using the prd-writer artefact comment's created_at as
both timestamps. The operation is idempotent and safe to run alongside live runs.

--dry-run reports which rows would be replaced or written without committing any
change to the ledger. Works with --issue N --overwrite and with
--backfill --from ... --to ... (or plain --backfill). The planned operations are
printed to stdout; omitting --dry-run preserves full write behavior.

Idempotency semantics:
  pdd_measurements records are replaceable derived data: re-running the script
  with --overwrite on an already-measured issue rewrites the row in place,
  preserving the original cycle_id and timestamps. This is safe to repeat.

  Step records (written by pipeline agents via append-metrics-record.sh) are
  strictly append-only observed events: each run appends a new row; no row is
  ever updated or deleted. Deduplication is the caller's responsibility via
  cycle_id.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from typing import NoReturn

METRIC_VERSION = "pdd-measures-v1"
AGENT_ID = "01_product_docs/pdd-measurements"
METRICS_BRANCH = "ai-agile/metrics"
METRICS_RECORDS_FILE = "records.jsonl"
CYCLE_ID_NAMESPACE = uuid.UUID("f96a0519-a2fa-4d2e-a5ce-dfc64c3440ae")

PRD_WRITER_ARTEFACT_MARKER = "<!-- ai-agile/artefact/v1 by 01_product_docs/prd-writer -->"

GHERKIN_SECTION_HEADING = "### Acceptance criteria (Gherkin)"
USER_STORIES_HEADING_RE = re.compile(r"^#{1,6}\s+User stories\s*$", re.IGNORECASE)

# Sizer's sub-issue template (.claude/agents/00_ondemand/sizer.md) always
# writes this at two hashes, as the last of its own sections -- immediately
# followed by prd-writer's own "###" Gherkin addition, with no "---" between
# them. Only sizer-decomposed sub-issues carry this section at all.
DEPENDENCIES_HEADING = "## Dependencies"
DEPENDENCY_ISSUE_REF_RE = re.compile(r"#(\d+)")
ANY_HEADING_RE = re.compile(r"^#{1,6}\s")

SCENARIO_RE = re.compile(r"^#{1,6}\s+Scenario:\s*(.+)$")
STEP_RE = re.compile(r"^\s*\*\*(Given|When|Then|And|But)\*\*")

# prd-writer (Step 6b, Step 7d) always nests this section at three hashes,
# one level under its own "## PRD" / pre-existing issue heading -- so the
# section ends at the next sibling "###" heading (e.g. "### Out of scope"),
# not just "##"-or-higher.
SECTION_END_RE = re.compile(r"^(---+|#{1,3}\s)")

# Native Gherkin fenced block support (issue #898, step 3.8).
# prd-writer writes scenarios in a ```gherkin fence; the PDD measurement
# script reads from that fence first and falls back to the old Markdown
# format when no such fence is present.
_GHERKIN_FENCE_OPEN_RE = re.compile(r"^```\s*gherkin\s*$", re.IGNORECASE)
_GHERKIN_FENCE_CLOSE_RE = re.compile(r"^```\s*$")
_NATIVE_SCENARIO_RE = re.compile(r"^\s*Scenario(?:\s+Outline)?:\s*(.*)$", re.IGNORECASE)
_NATIVE_STEP_RE = re.compile(r"^\s*(Given|When|Then|And|But)\s+", re.IGNORECASE)


# Outbound network settings every GitHub-talking subprocess needs: without
# them a proxied environment sends its credential straight to github.com
# instead of through the proxy that resolves it, and the call fails 401.
_NETWORK_ENV_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _gh_env() -> dict:
    env: dict[str, str] = {}
    for key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN", *_NETWORK_ENV_KEYS):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _gh_api(path: str) -> dict:
    repo = os.environ.get("REPO", "")
    if not repo:
        raise RuntimeError("REPO environment variable is not set")
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/issues/{path}"],
        capture_output=True,
        text=True,
        check=True,
        env=_gh_env(),
    )
    return json.loads(result.stdout)


def _fetch_issue(issue_number: int) -> dict:
    return _gh_api(str(issue_number))


def _extract_gherkin_section(body: str) -> str | None:
    """Return the text of the '### Acceptance criteria (Gherkin)' section.

    Section ends at the first '---' horizontal rule or '###'-or-higher heading
    that follows the section heading. Lines inside a fenced block are never
    treated as section boundaries, so a Gherkin comment (# ...) inside a
    ```gherkin fence does not end the section.
    """
    lines = body.splitlines()
    in_section = False
    in_fence = False
    section_lines: list[str] = []

    for line in lines:
        if not in_section:
            if line.strip() == GHERKIN_SECTION_HEADING:
                in_section = True
            continue

        if line.strip().startswith("```"):
            in_fence = not in_fence

        if not in_fence and SECTION_END_RE.match(line):
            break
        section_lines.append(line)

    if not in_section:
        return None
    return "\n".join(section_lines)


def _find_native_gherkin_fence(section: str) -> str | None:
    """Return the content of the first ```gherkin fence in the section, or None.

    Returns the text between the opening ```gherkin and closing ``` markers,
    not including the markers themselves.  Returns None when no gherkin fence
    is present (fall back to the old Markdown format).
    """
    lines = section.splitlines()
    in_fence = False
    fence_lines: list[str] = []

    for line in lines:
        if not in_fence:
            if _GHERKIN_FENCE_OPEN_RE.match(line.strip()):
                in_fence = True
            continue
        # Inside the gherkin fence
        if _GHERKIN_FENCE_CLOSE_RE.match(line.strip()):
            return "\n".join(fence_lines)
        fence_lines.append(line)

    return None


def _parse_native_gherkin(fence_content: str) -> dict:
    """Parse native Gherkin from a fenced block's content (issue #898, step 3.8).

    Counts Scenario and Scenario Outline lines as scenarios, and Given/When/
    Then/And/But step lines.  Ignores Feature:, Examples:, tags (@), comments
    (#), table rows (|), and blank lines.
    """
    lines = fence_content.splitlines()
    scenarios: list[dict] = []
    keyword_counts: dict[str, int] = {
        "given": 0, "when": 0, "then": 0, "and": 0, "but": 0,
    }
    current_scenario: dict | None = None

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if stripped.startswith("@"):
            continue
        if re.match(r"Feature:", stripped, re.IGNORECASE):
            continue
        if re.match(r"Examples:", stripped, re.IGNORECASE):
            continue
        if stripped.startswith("|"):
            continue

        scenario_match = _NATIVE_SCENARIO_RE.match(line)
        if scenario_match:
            if current_scenario is not None:
                if current_scenario["steps"] == 0:
                    _fail(
                        f"malformed input: scenario '{current_scenario['scenario_title']}' "
                        "has no recognized step lines"
                    )
                scenarios.append(current_scenario)
            title = scenario_match.group(1).strip()
            current_scenario = {
                "scenario_index": len(scenarios) + 1,
                "scenario_title": title,
                "steps": 0,
            }
            continue

        if current_scenario is not None:
            step_match = _NATIVE_STEP_RE.match(line)
            if step_match:
                keyword = step_match.group(1).lower()
                keyword_counts[keyword] += 1
                current_scenario["steps"] += 1

    if current_scenario is not None:
        if current_scenario["steps"] == 0:
            _fail(
                f"malformed input: scenario '{current_scenario['scenario_title']}' "
                "has no recognized step lines"
            )
        scenarios.append(current_scenario)

    total_steps = sum(s["steps"] for s in scenarios)
    return {
        "scenarios": len(scenarios),
        "scenario_step_counts": scenarios,
        "total_steps": total_steps,
        "given_steps": keyword_counts["given"],
        "when_steps": keyword_counts["when"],
        "then_steps": keyword_counts["then"],
        "and_steps": keyword_counts["and"],
        "but_steps": keyword_counts["but"],
    }


def _extract_user_stories_count(body: str) -> int | None:
    """Count 'As a'-starting bullets in '### User stories'. None if absent."""
    lines = body.splitlines()
    in_section = False
    count = 0
    found_section = False

    for line in lines:
        if not in_section:
            if USER_STORIES_HEADING_RE.match(line.strip()):
                in_section = True
                found_section = True
            continue

        if SECTION_END_RE.match(line):
            break

        stripped = line.lstrip("- *").strip()
        if stripped.startswith("As a"):
            count += 1

    if not found_section:
        return None
    return count


def _extract_dependency_count(body: str) -> int | None:
    """Count distinct '#N' issue references in '## Dependencies'.

    None if the section is absent. "None -- can be delivered
    independently." (no issue reference) correctly yields 0, not None.
    """
    lines = body.splitlines()
    in_section = False
    found_section = False
    section_lines: list[str] = []

    for line in lines:
        if not in_section:
            if line.strip() == DEPENDENCIES_HEADING:
                in_section = True
                found_section = True
            continue

        if line.strip().startswith("---") or ANY_HEADING_RE.match(line):
            break
        section_lines.append(line)

    if not found_section:
        return None
    refs = DEPENDENCY_ISSUE_REF_RE.findall("\n".join(section_lines))
    return len(set(refs))


def _parse_gherkin_section(section: str) -> dict:
    """Parse the Gherkin section text and return raw measurement fields.

    Raises SystemExit on malformed input (zero-step scenario, etc.).
    """
    lines = section.splitlines()
    scenarios: list[dict] = []
    keyword_counts: dict[str, int] = {
        "given": 0, "when": 0, "then": 0, "and": 0, "but": 0,
    }

    current_scenario: dict | None = None
    in_fence = False

    for line in lines:
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        scenario_match = SCENARIO_RE.match(line)
        if scenario_match:
            if current_scenario is not None:
                if current_scenario["steps"] == 0:
                    _fail(
                        f"malformed input: scenario '{current_scenario['scenario_title']}' "
                        "has no recognized step lines"
                    )
                scenarios.append(current_scenario)
            title = scenario_match.group(1).strip()
            current_scenario = {
                "scenario_index": len(scenarios) + 1,
                "scenario_title": title,
                "steps": 0,
            }
            continue

        if current_scenario is not None:
            step_match = STEP_RE.match(line)
            if step_match:
                keyword = step_match.group(1).lower()
                keyword_counts[keyword] += 1
                current_scenario["steps"] += 1

    if current_scenario is not None:
        if current_scenario["steps"] == 0:
            _fail(
                f"malformed input: scenario '{current_scenario['scenario_title']}' "
                "has no recognized step lines"
            )
        scenarios.append(current_scenario)

    total_steps = sum(s["steps"] for s in scenarios)

    return {
        "scenarios": len(scenarios),
        "scenario_step_counts": scenarios,
        "total_steps": total_steps,
        "given_steps": keyword_counts["given"],
        "when_steps": keyword_counts["when"],
        "then_steps": keyword_counts["then"],
        "and_steps": keyword_counts["and"],
        "but_steps": keyword_counts["but"],
    }


def _validate(measurements: dict) -> None:
    """Check the three reconciliation invariants. Raises SystemExit on failure."""
    if measurements["scenarios"] != len(measurements["scenario_step_counts"]):
        _fail("reconciliation failed: scenarios != len(scenario_step_counts)")
    if measurements["total_steps"] != sum(
        s["steps"] for s in measurements["scenario_step_counts"]
    ):
        _fail("reconciliation failed: total_steps != sum of scenario_step_counts")
    keyword_total = (
        measurements["given_steps"]
        + measurements["when_steps"]
        + measurements["then_steps"]
        + measurements["and_steps"]
        + measurements["but_steps"]
    )
    if measurements["total_steps"] != keyword_total:
        _fail("reconciliation failed: total_steps != sum of keyword counts")


def _fail(message: str) -> NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)
    print("AI_AGILE_STATUS: blocked", file=sys.stderr, flush=True)
    sys.exit(1)


def _skip(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    print("AI_AGILE_STATUS: complete", file=sys.stderr, flush=True)
    sys.exit(0)


def _extract_classification(labels: list[str]) -> str | None:
    for lbl in labels:
        if lbl.startswith("classification: "):
            return lbl[len("classification: "):]
    return None


def _extract_parent_issue_number(labels: list[str]) -> int | None:
    for lbl in labels:
        if lbl.startswith("parent-issue:"):
            try:
                return int(lbl[len("parent-issue:"):])
            except ValueError:
                pass
    return None


def _compute_hierarchy(
    labels: list[str],
) -> tuple[int | None, int | None, int | None]:
    """Return (parent_issue_number, root_issue_number, decomposition_depth).

    Traverses the parent chain by fetching parent issues until a root is found.
    Returns (None, None, None) when the issue has no parent-issue label.
    Returns (parent_issue_number, None, None) if a mid-chain fetch fails --
    the immediate parent is known but the root and depth could not be resolved.
    """
    parent_num = _extract_parent_issue_number(labels)
    if parent_num is None:
        return None, None, None

    depth = 1
    root_num = parent_num
    current_num = parent_num
    seen: set[int] = set()

    while True:
        if current_num in seen:
            break
        seen.add(current_num)
        try:
            parent_issue = _fetch_issue(current_num)
        except (subprocess.CalledProcessError, RuntimeError):
            print(
                f"WARNING: hierarchy traversal incomplete at issue #{current_num} -- "
                "root_issue_number and decomposition_depth may be wrong",
                file=sys.stderr,
            )
            return parent_num, None, None
        parent_labels = [lbl["name"] for lbl in parent_issue.get("labels", [])]
        grandparent = _extract_parent_issue_number(parent_labels)
        if grandparent is None:
            break
        root_num = grandparent
        current_num = grandparent
        depth += 1

    return parent_num, root_num, depth


def _read_existing_pdd_record(issue_number: int, env: dict) -> dict | None:
    """Return the pdd_measurements record for issue_number from the ledger, or None."""
    fetch = subprocess.run(
        ["git", "fetch", "origin", METRICS_BRANCH],
        capture_output=True, text=True, env=env,
    )
    if fetch.returncode != 0:
        return None
    result = subprocess.run(
        ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            if (rec.get("record_type") == "pdd_measurements" and
                    rec.get("github_issue_number") == issue_number):
                return rec
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _ledger_has_cycle_id(cycle_id: str, env: dict) -> bool:
    """Return True if cycle_id already exists in the metrics ledger.

    Fetches the metrics branch first: a standard CI checkout has no local ref
    for this orphan branch, so `git show origin/{branch}:...` would otherwise
    fail every time on a fresh runner and silently return False, defeating
    the whole point of this dedup check (same pattern as read_metrics_records
    in pipeline_orchestrator.py).
    """
    fetch = subprocess.run(
        ["git", "fetch", "origin", METRICS_BRANCH],
        capture_output=True, text=True, env=env,
    )
    if fetch.returncode != 0:
        return False
    result = subprocess.run(
        ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        return False
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            if rec.get("cycle_id") == cycle_id:
                return True
        except (json.JSONDecodeError, ValueError):
            continue
    return False


def _append_metrics_record(record: dict) -> None:
    """Write one record line to the metrics ledger via append-metrics-record.sh.

    Raises RuntimeError when the write did not land (exit non-zero).
    """
    # append-metrics-record.sh lives only in this submodule -- it is never
    # symlinked or copied into a consuming repo's own scripts/ -- so it must
    # be resolved relative to this file, not AI_AGILE_ROOT (which names the
    # consuming repo's root). aggregate-metrics.sh and the orchestrator's own
    # _orchestration_script_path() resolve it the same way.
    script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "scripts", "append-metrics-record.sh",
    )

    if not os.path.isfile(script):
        raise RuntimeError(f"append-metrics-record.sh not found at {script}")

    record_line = json.dumps(record, separators=(",", ":")) + "\n"
    commit_message = (
        f"metrics: {record.get('agent_id', 'step')} "
        f"on #{record.get('github_issue_number')}"
    )

    env = {}
    for key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN",
                "AI_AGILE_BOT_TOKEN", "LANG", "LC_ALL", "LC_CTYPE",
                *_NETWORK_ENV_KEYS):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["AI_AGILE_METRICS_BRANCH"] = METRICS_BRANCH
    env["AI_AGILE_METRICS_FILE"] = METRICS_RECORDS_FILE
    env["AI_AGILE_METRICS_COMMIT_MESSAGE"] = commit_message

    cycle_id = record.get("cycle_id", "")
    if cycle_id and _ledger_has_cycle_id(cycle_id, env):
        print(
            f"WARNING: cycle_id {cycle_id!r} already in ledger; skipping duplicate append",
            file=sys.stderr,
        )
        return

    with tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8",
    ) as record_file:
        record_file.write(record_line)
        record_path = record_file.name
    try:
        result = subprocess.run(
            ["bash", script, record_path],
            env=env, capture_output=True, text=True, timeout=300,
        )
    finally:
        try:
            os.unlink(record_path)
        except OSError:
            pass

    if result.returncode != 0:
        raise RuntimeError(
            f"append-metrics-record.sh exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:500]}"
        )


def _replace_metrics_record(record: dict) -> None:
    """Replace the existing pdd_measurements row for the issue in the ledger.

    Uses replace-metrics-record.sh which re-reads the ledger on each push
    rejection, so concurrent appends to other rows are never lost.
    Raises RuntimeError when the write did not land (exit non-zero).
    """
    # replace-metrics-record.sh lives only in this submodule, like
    # append-metrics-record.sh, so resolve it relative to this file and never
    # under AI_AGILE_ROOT (which names the consuming repo's root).
    script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "scripts", "replace-metrics-record.sh",
    )

    if not os.path.isfile(script):
        raise RuntimeError(f"replace-metrics-record.sh not found at {script}")

    record_line = json.dumps(record, separators=(",", ":")) + "\n"
    commit_message = (
        f"metrics: {record.get('agent_id', 'step')} "
        f"on #{record.get('github_issue_number')} (overwrite)"
    )

    env = {}
    for key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN",
                "AI_AGILE_BOT_TOKEN", "LANG", "LC_ALL", "LC_CTYPE",
                *_NETWORK_ENV_KEYS):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["AI_AGILE_METRICS_BRANCH"] = METRICS_BRANCH
    env["AI_AGILE_METRICS_FILE"] = METRICS_RECORDS_FILE
    env["AI_AGILE_METRICS_COMMIT_MESSAGE"] = commit_message
    env["AI_AGILE_METRICS_RECORD_TYPE"] = "pdd_measurements"
    env["AI_AGILE_METRICS_ISSUE_NUMBER"] = str(record.get("github_issue_number", ""))

    with tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8",
    ) as record_file:
        record_file.write(record_line)
        record_path = record_file.name
    try:
        result = subprocess.run(
            ["bash", script, record_path],
            env=env, capture_output=True, text=True, timeout=300,
        )
    finally:
        try:
            os.unlink(record_path)
        except OSError:
            pass

    if result.returncode != 0:
        raise RuntimeError(
            f"replace-metrics-record.sh exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:500]}"
        )


def _fetch_all_approved_issues() -> list:
    """Return all issues (open and closed) carrying 'prd-writer:approved'."""
    repo = os.environ.get("REPO", "")
    if not repo:
        raise RuntimeError("REPO environment variable is not set")
    result = subprocess.run(
        [
            "gh", "api",
            f"repos/{repo}/issues?labels=prd-writer%3Aapproved&state=all&per_page=100",
            "--paginate",
        ],
        capture_output=True, text=True, check=True,
        env=_gh_env(),
    )
    return json.loads(result.stdout)


def _fetch_comments(issue_number: int) -> list:
    """Return all comments for the given issue."""
    repo = os.environ.get("REPO", "")
    if not repo:
        raise RuntimeError("REPO environment variable is not set")
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/issues/{issue_number}/comments", "--paginate"],
        capture_output=True, text=True, check=True,
        env=_gh_env(),
    )
    return json.loads(result.stdout)


def _load_all_cycle_ids(env: dict) -> set:
    """Return the set of all cycle_ids present in the metrics ledger."""
    fetch = subprocess.run(
        ["git", "fetch", "origin", METRICS_BRANCH],
        capture_output=True, text=True, env=env,
    )
    if fetch.returncode != 0:
        return set()
    result = subprocess.run(
        ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        return set()
    cycle_ids: set = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            cid = rec.get("cycle_id")
            if cid:
                cycle_ids.add(cid)
        except (json.JSONDecodeError, ValueError):
            continue
    return cycle_ids


def _load_all_pdd_records(env: dict) -> dict | None:
    """Return a dict mapping github_issue_number to its pdd_measurements record.

    Returns None, not {}, when the ledger cannot be read, so a failed read is
    distinguishable from an empty ledger: the caller falls back to the
    per-issue read, which retries for each issue instead of letting one
    transient failure turn every replace into an append.
    """
    fetch = subprocess.run(
        ["git", "fetch", "origin", METRICS_BRANCH],
        capture_output=True, text=True, env=env,
    )
    if fetch.returncode != 0:
        return None
    result = subprocess.run(
        ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        return None
    records: dict = {}
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            if rec.get("record_type") == "pdd_measurements":
                issue_num = rec.get("github_issue_number")
                if issue_num is not None and issue_num not in records:
                    records[issue_num] = rec
        except (json.JSONDecodeError, ValueError):
            continue
    return records


def _backfill_one_issue(
    issue: dict,
    known_cycle_ids: set,
    from_date: datetime.date | None = None,
    to_date: datetime.date | None = None,
    env: dict | None = None,
    dry_run: bool = False,
    pdd_records: dict | None = None,
) -> bool:
    """Measure one issue for backfill. Returns True if a record was written.

    Raises ValueError with a human-readable reason when the issue cannot be
    measured (no artefact comment, malformed Gherkin, etc.). The caller is
    responsible for catching ValueError, logging it, and continuing the batch.

    When from_date and to_date are provided, issues whose prd-writer artefact
    comment was created outside the range are skipped (returns False). In-range
    issues with an existing record are replaced; without one, a new record is
    appended.
    """
    issue_number = issue["number"]
    cycle_id = str(uuid.uuid5(CYCLE_ID_NAMESPACE, f"pdd-measurements/issue-{issue_number}"))
    has_range = from_date is not None and to_date is not None

    if not has_range and cycle_id in known_cycle_ids:
        print(f"backfill: issue #{issue_number}: already measured, skipping", file=sys.stderr)
        return False

    try:
        comments = _fetch_comments(issue_number)
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        raise ValueError(f"failed to fetch comments: {exc}") from exc

    artefact_created_at = None
    for comment in comments:
        if PRD_WRITER_ARTEFACT_MARKER in comment.get("body", ""):
            artefact_created_at = comment["created_at"]
            break

    if artefact_created_at is None:
        raise ValueError("no prd-writer artefact comment found")

    if has_range:
        try:
            artefact_date = datetime.date.fromisoformat(artefact_created_at[:10])
        except ValueError:
            raise ValueError(
                f"artefact created_at has unparseable date: {artefact_created_at!r}"
            )
        if not (from_date <= artefact_date <= to_date):
            print(
                f"backfill: issue #{issue_number}: artefact date {artefact_date} outside range, skipping",
                file=sys.stderr,
            )
            return False

    body = issue.get("body") or ""
    labels = [lbl["name"] for lbl in issue.get("labels", [])]

    gherkin_section = _extract_gherkin_section(body)
    if gherkin_section is None:
        raise ValueError("no '### Acceptance criteria (Gherkin)' section")

    try:
        fence_content = _find_native_gherkin_fence(gherkin_section)
        if fence_content is not None:
            measurements = _parse_native_gherkin(fence_content)
        else:
            measurements = _parse_gherkin_section(gherkin_section)
        _validate(measurements)
    except SystemExit as exc:
        raise ValueError(f"invalid gherkin (exit {exc.code})") from exc

    user_stories = _extract_user_stories_count(body)
    measurements["user_stories"] = user_stories
    measurements["dependency_count"] = _extract_dependency_count(body)
    measurements["metric_version"] = METRIC_VERSION

    parent_issue_number, root_issue_number, decomposition_depth = _compute_hierarchy(labels)
    classification = _extract_classification(labels)

    record: dict = {
        "record_type": "pdd_measurements",
        "github_issue_number": issue_number,
        "timestamp_start": artefact_created_at,
        "timestamp_end": artefact_created_at,
        "agent_id": AGENT_ID,
        "cycle_id": cycle_id,
        "duration_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "retry_count": 0,
        "retry_errors": [],
        "classification": classification,
    }
    if parent_issue_number is not None:
        record["parent_issue_number"] = parent_issue_number
        record["root_issue_number"] = root_issue_number
        record["decomposition_depth"] = decomposition_depth
    else:
        record["parent_issue_number"] = None
        record["root_issue_number"] = None
        record["decomposition_depth"] = None
    record.update(measurements)

    if has_range:
        _env = env or {}
        if pdd_records is not None:
            existing = pdd_records.get(issue_number)
        else:
            existing = _read_existing_pdd_record(issue_number, _env)
        if existing is not None:
            for _field in ("cycle_id", "timestamp_start", "timestamp_end"):
                if existing.get(_field) is None:
                    raise ValueError(
                        f"existing record for #{issue_number} has no {_field}; cannot replace"
                    )
                record[_field] = existing[_field]
            if dry_run:
                print(
                    f"dry-run: issue #{issue_number}: would replace row"
                    f" (cycle_id={record['cycle_id']!r})"
                )
            else:
                try:
                    _replace_metrics_record(record)
                except RuntimeError as exc:
                    raise ValueError(f"failed to replace metrics record: {exc}") from exc
        else:
            if dry_run:
                print(f"dry-run: issue #{issue_number}: would write new row")
            else:
                try:
                    _append_metrics_record(record)
                except RuntimeError as exc:
                    raise ValueError(f"failed to write metrics record: {exc}") from exc
    else:
        if dry_run:
            print(f"dry-run: issue #{issue_number}: would write new row")
        else:
            try:
                _append_metrics_record(record)
            except RuntimeError as exc:
                raise ValueError(f"failed to write metrics record: {exc}") from exc

    known_cycle_ids.add(cycle_id)
    return True


def _run_backfill(
    from_date: datetime.date | None = None,
    to_date: datetime.date | None = None,
    dry_run: bool = False,
) -> None:
    """Run the backfill pass over all prd-writer:approved issues."""
    repo = os.environ.get("REPO", "")
    if not repo:
        _fail("REPO environment variable is not set")

    env = _gh_env()

    if from_date is None:
        print("backfill: loading existing cycle IDs from ledger", file=sys.stderr)
        known_cycle_ids = _load_all_cycle_ids(env)
        print(f"backfill: {len(known_cycle_ids)} existing cycle IDs loaded", file=sys.stderr)
        pdd_records = None
    else:
        known_cycle_ids = set()
        print("backfill: loading pdd_measurements records from ledger", file=sys.stderr)
        pdd_records = _load_all_pdd_records(env)
        if pdd_records is None:
            print(
                "backfill: could not read the ledger; reading it once per issue instead",
                file=sys.stderr,
            )
        else:
            print(f"backfill: {len(pdd_records)} pdd_measurements records loaded", file=sys.stderr)

    try:
        issues = _fetch_all_approved_issues()
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        _fail(f"failed to fetch approved issues: {exc}")

    print(f"backfill: {len(issues)} approved issues found", file=sys.stderr)

    written = 0
    skipped = 0

    for issue in issues:
        issue_number = issue["number"]
        try:
            did_write = _backfill_one_issue(
                issue, known_cycle_ids, from_date, to_date, env, dry_run=dry_run,
                pdd_records=pdd_records,
            )
            if did_write:
                action = "would measure" if dry_run else "measured"
                print(f"backfill: issue #{issue_number}: {action}", file=sys.stderr)
                written += 1
            else:
                skipped += 1
        except (ValueError, RuntimeError) as exc:
            print(f"backfill: issue #{issue_number}: skipped ({exc})", file=sys.stderr)
            skipped += 1

    print(
        f"backfill: complete: written={written} skipped={skipped}",
        file=sys.stderr,
    )
    print("AI_AGILE_STATUS: complete", file=sys.stderr, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Parse Gherkin section from an issue and write PDD measurements."
    )
    parser.add_argument("--issue", type=int, help="GitHub issue number")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Retroactively measure all prd-writer:approved issues not yet in the ledger",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Replace the existing pdd_measurements row for --issue N (if any) "
            "with the recomputed one, preserving the original cycle_id and timestamps"
        ),
    )
    parser.add_argument(
        "--from", dest="from_date", metavar="YYYY-MM-DD",
        help="Start date (inclusive) for date range backfill; requires --backfill and --to",
    )
    parser.add_argument(
        "--to", dest="to_date", metavar="YYYY-MM-DD",
        help="End date (inclusive) for date range backfill; requires --backfill and --from",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help=(
            "Report planned ledger changes without committing any. "
            "Works with --issue N --overwrite and with --backfill."
        ),
    )
    args = parser.parse_args()

    if (args.from_date is not None or args.to_date is not None) and not args.backfill:
        parser.error("--from and --to require --backfill")

    if args.backfill:
        from_date: datetime.date | None = None
        to_date: datetime.date | None = None
        if args.from_date is not None or args.to_date is not None:
            if args.from_date is None or args.to_date is None:
                parser.error("--from and --to must be used together")
            try:
                from_date = datetime.date.fromisoformat(args.from_date)
            except ValueError:
                _fail(f"--from: invalid date {args.from_date!r}; expected YYYY-MM-DD")
            try:
                to_date = datetime.date.fromisoformat(args.to_date)
            except ValueError:
                _fail(f"--to: invalid date {args.to_date!r}; expected YYYY-MM-DD")
            today = datetime.date.today()
            if from_date > today:
                _fail(f"--from {args.from_date!r} is a future date")
            if to_date > today:
                _fail(f"--to {args.to_date!r} is a future date")
            if from_date > to_date:
                _fail(f"--from {args.from_date!r} is after --to {args.to_date!r}")
        _run_backfill(from_date, to_date, dry_run=args.dry_run)
        return

    if args.issue is None:
        parser.error("--issue is required unless --backfill is specified")

    timestamp_start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    start_ms = time.monotonic()

    try:
        issue = _fetch_issue(args.issue)
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        _fail(f"failed to fetch issue #{args.issue}: {exc}")

    labels = [lbl["name"] for lbl in issue.get("labels", [])]
    if "prd-writer:approved" not in labels:
        _skip(
            f"issue #{args.issue} does not carry 'prd-writer:approved'; skipping"
        )

    body = issue.get("body") or ""

    gherkin_section = _extract_gherkin_section(body)
    if gherkin_section is None:
        _fail(
            f"issue #{args.issue} has no '### Acceptance criteria (Gherkin)' section"
        )

    fence_content = _find_native_gherkin_fence(gherkin_section)
    if fence_content is not None:
        measurements = _parse_native_gherkin(fence_content)
    else:
        measurements = _parse_gherkin_section(gherkin_section)
    _validate(measurements)

    user_stories = _extract_user_stories_count(body)
    measurements["user_stories"] = user_stories
    measurements["dependency_count"] = _extract_dependency_count(body)
    measurements["metric_version"] = METRIC_VERSION

    timestamp_end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    duration_ms = int((time.monotonic() - start_ms) * 1000)

    parent_issue_number, root_issue_number, decomposition_depth = _compute_hierarchy(labels)
    classification = _extract_classification(labels)

    record: dict = {
        "record_type": "pdd_measurements",
        "github_issue_number": args.issue,
        "timestamp_start": timestamp_start,
        "timestamp_end": timestamp_end,
        "agent_id": AGENT_ID,
        "cycle_id": str(uuid.uuid5(CYCLE_ID_NAMESPACE, f"pdd-measurements/issue-{args.issue}")),
        "duration_ms": duration_ms,
        "input_tokens": 0,
        "output_tokens": 0,
        "retry_count": 0,
        "retry_errors": [],
        "classification": classification,
    }
    if parent_issue_number is not None:
        record["parent_issue_number"] = parent_issue_number
        record["root_issue_number"] = root_issue_number
        record["decomposition_depth"] = decomposition_depth
    else:
        record["parent_issue_number"] = None
        record["root_issue_number"] = None
        record["decomposition_depth"] = None
    record.update(measurements)

    if args.overwrite:
        _env: dict[str, str] = {}
        for _key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN",
                     "AI_AGILE_BOT_TOKEN", *_NETWORK_ENV_KEYS):
            _val = os.environ.get(_key)
            if _val is not None:
                _env[_key] = _val
        existing = _read_existing_pdd_record(args.issue, _env)
        if existing is not None:
            for _field in ("cycle_id", "timestamp_start", "timestamp_end"):
                if existing.get(_field) is None:
                    _fail(f"existing record for #{args.issue} has no {_field}; cannot overwrite")
                record[_field] = existing[_field]
        if args.dry_run:
            if existing is not None:
                print(
                    f"dry-run: issue #{args.issue}: would replace row"
                    f" (cycle_id={record['cycle_id']!r})"
                )
            else:
                print(f"dry-run: issue #{args.issue}: would write new row")
        else:
            try:
                _replace_metrics_record(record)
            except RuntimeError as exc:
                _fail(f"failed to replace metrics record: {exc}")
    elif args.dry_run:
        _env_dr: dict[str, str] = {}
        for _key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN",
                     "AI_AGILE_BOT_TOKEN", *_NETWORK_ENV_KEYS):
            _val = os.environ.get(_key)
            if _val is not None:
                _env_dr[_key] = _val
        if _ledger_has_cycle_id(record["cycle_id"], _env_dr):
            print(f"dry-run: issue #{args.issue}: would skip (already measured)")
        else:
            print(f"dry-run: issue #{args.issue}: would write new row")
    else:
        try:
            _append_metrics_record(record)
        except RuntimeError as exc:
            _fail(f"failed to write metrics record: {exc}")

    print(json.dumps(measurements, indent=2))
    print("AI_AGILE_STATUS: complete", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
