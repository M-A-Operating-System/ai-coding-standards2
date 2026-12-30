#!/usr/bin/env python3
"""testing_process_metrics.py -- compute testing process and vocabulary measures.

Reports the measures defined in 06_testing-strategy.md section 11 and
07_step-catalogue.md section 10:

Process measures (06 s11):
  scenarios_realised_share  Share of non-pending scenarios (realised = built).
  drift_count               Pending scenarios (designed but not yet built).
  pending_count             Number of @pending scenarios.
  oldest_pending_age_days   Age in days of the oldest @pending scenario.
  bugs_per_week_by_where_found      Bug rate grouped by where-found field.
  bugs_per_week_by_root_cause_class Bug rate grouped by root-cause-class field.

Vocabulary measures (07 s10):
  steps_matched_share   Share of steps matching exactly one catalogue entry.
  phrases_per_kind      Phrase count per observable kind.
  code_backed_share     Code-backed entries as a share of all entries.
  executor_mutation_score  Not yet measured automatically; reported as null.

Usage:
    python3 -I pipeline/testing_process_metrics.py \\
        [--features docs/features] [--repo OWNER/REPO] [--json]

Environment:
    AI_AGILE_ROOT  Root of the consuming repo (defaults to cwd).
    REPO           owner/repo for GitHub issue queries.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[assignment]

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from feature_files import FeatureFileError, parse_feature_file


# Root-cause classes as declared in the bug report template.
ROOT_CAUSE_CLASSES = [
    "mode parity",
    "step seam",
    "prompt or agent behaviour",
    "silent default",
    "test gap",
]

WHERE_FOUND_OPTIONS = [
    "client repository",
    "development",
    "review",
]

# How many weeks to look back when computing bugs-per-week rates.
_BUG_RATE_WEEKS = 4


# ---------------------------------------------------------------------------
# Scenario / feature-file metrics
# ---------------------------------------------------------------------------

def collect_scenario_metrics(
    features_dir: Path,
    repo_root: Optional[Path] = None,
) -> dict:
    """Scan feature files and return scenario counts and pending age.

    Returns a dict with:
      total_scenarios       int
      pending_count         int
      realised_count        int   (total - pending)
      scenarios_realised_share  float  (realised / total, or null when total==0)
      oldest_pending_age_days   float or null
    """
    if not features_dir.is_dir():
        return {
            "total_scenarios": 0,
            "pending_count": 0,
            "realised_count": 0,
            "scenarios_realised_share": None,
            "oldest_pending_age_days": None,
        }

    total = 0
    pending = 0
    pending_files: list[Path] = []

    for feat_file in sorted(features_dir.rglob("*.feature")):
        try:
            cases = parse_feature_file(str(feat_file), root=str(features_dir))
        except FeatureFileError:
            continue
        for case in cases:
            total += 1
            if case.get("pending"):
                pending += 1
                if feat_file not in pending_files:
                    pending_files.append(feat_file)

    realised = total - pending
    realised_share = realised / total if total > 0 else None

    oldest_age = _oldest_pending_age_days(pending_files, repo_root or features_dir.parent)

    return {
        "total_scenarios": total,
        "pending_count": pending,
        "realised_count": realised,
        "scenarios_realised_share": round(realised_share, 4) if realised_share is not None else None,
        "oldest_pending_age_days": round(oldest_age, 1) if oldest_age is not None else None,
    }


def _oldest_pending_age_days(
    pending_files: list[Path],
    repo_root: Path,
) -> Optional[float]:
    """Return age in days of the oldest @pending introduction across the files."""
    if not pending_files:
        return None

    oldest_ts: Optional[float] = None

    for feat_file in pending_files:
        # Find the first commit that introduced @pending into this file.
        result = subprocess.run(
            [
                "git", "log",
                "--diff-filter=M,A",
                "--format=%at",
                "-S", "@pending",
                "--",
                str(feat_file),
            ],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                ts = float(line)
                if oldest_ts is None or ts < oldest_ts:
                    oldest_ts = ts

    if oldest_ts is None:
        return None

    now = datetime.now(timezone.utc).timestamp()
    return (now - oldest_ts) / 86400.0


# ---------------------------------------------------------------------------
# Catalogue / vocabulary metrics
# ---------------------------------------------------------------------------

def collect_catalogue_metrics(features_dir: Path) -> dict:
    """Scan catalogue YAML files and feature steps; return vocabulary measures.

    Returns a dict with:
      total_entries         int
      code_backed_entries   int
      code_backed_share     float or null
      phrases_per_kind      {kind: count}
      total_steps           int
      steps_matched         int
      steps_matched_share   float or null
    """
    if yaml is None:
        return {
            "total_entries": 0,
            "code_backed_entries": 0,
            "code_backed_share": None,
            "phrases_per_kind": {},
            "total_steps": 0,
            "steps_matched": 0,
            "steps_matched_share": None,
            "_error": "pyyaml not installed",
        }

    entries = _load_all_catalogue_entries(features_dir)

    total_entries = len(entries)
    code_backed_entries = sum(1 for e in entries if e.get("code_backed"))
    code_backed_share = (
        code_backed_entries / total_entries if total_entries > 0 else None
    )

    phrases_per_kind: dict = {}
    for e in entries:
        kind = e.get("kind", "unknown")
        phrases_per_kind[kind] = phrases_per_kind.get(kind, 0) + 1

    # Count steps in feature files and check how many match exactly one entry.
    total_steps, steps_matched = _count_matched_steps(features_dir, entries)
    steps_matched_share = (
        steps_matched / total_steps if total_steps > 0 else None
    )

    return {
        "total_entries": total_entries,
        "code_backed_entries": code_backed_entries,
        "code_backed_share": (
            round(code_backed_share, 4) if code_backed_share is not None else None
        ),
        "phrases_per_kind": phrases_per_kind,
        "total_steps": total_steps,
        "steps_matched": steps_matched,
        "steps_matched_share": (
            round(steps_matched_share, 4) if steps_matched_share is not None else None
        ),
    }


def _load_all_catalogue_entries(features_dir: Path) -> list[dict]:
    """Load raw catalogue entry dicts from all _steps/*.yaml files."""
    entries: list[dict] = []
    steps_dirs = []

    shared = features_dir / "_steps"
    if shared.is_dir():
        steps_dirs.append(shared)

    for cap_dir in sorted(features_dir.iterdir()):
        if cap_dir.name.startswith("_") or not cap_dir.is_dir():
            continue
        cap_steps = cap_dir / "_steps"
        if cap_steps.is_dir():
            steps_dirs.append(cap_steps)

    for steps_dir in steps_dirs:
        for yaml_file in sorted(steps_dir.glob("*.yaml")):
            try:
                with open(yaml_file, encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                if isinstance(data, list):
                    entries.extend(
                        e for e in data if isinstance(e, dict)
                    )
            except Exception:
                continue

    return entries


def _count_matched_steps(features_dir: Path, entries: list[dict]) -> tuple[int, int]:
    """Count total steps in feature files and how many match one catalogue entry.

    A step matches when it structurally matches exactly one entry's phrase
    after stripping the keyword. The match is structural (placeholder-based)
    so outline template steps count as matched when their structure fits.
    """
    phrase_patterns = []
    for e in entries:
        phrase = e.get("phrase", "")
        if not phrase:
            continue
        # Build a structural regex by escaping literal parts and replacing
        # {param} placeholders with (.+) before escaping.
        parts = re.split(r"\{[^}]+\}", phrase)
        pat = "^" + "(.+)".join(re.escape(p) for p in parts) + "$"
        try:
            phrase_patterns.append(re.compile(pat))
        except re.error:
            continue

    total = 0
    matched = 0

    keywords = re.compile(
        r"^\s*(Given|When|Then|And|But)\s+", re.IGNORECASE
    )

    for feat_file in sorted(features_dir.rglob("*.feature")):
        try:
            with open(feat_file, encoding="utf-8") as f:
                for line in f:
                    m = keywords.match(line)
                    if not m:
                        continue
                    step_text = line[m.end():].strip()
                    if not step_text:
                        continue
                    # Replace outline placeholders <col> with a fixed placeholder
                    step_text = re.sub(r"<[^>]+>", "outline__placeholder__value", step_text)
                    total += 1
                    n_matches = sum(
                        1 for pat in phrase_patterns if pat.match(step_text)
                    )
                    if n_matches == 1:
                        matched += 1
        except OSError:
            continue

    return total, matched


# ---------------------------------------------------------------------------
# Bug metrics (GitHub)
# ---------------------------------------------------------------------------

_GH_ENV_KEYS = (
    "PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _gh_env() -> dict:
    env: dict = {}
    for key in _GH_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def collect_bug_metrics(repo: str, weeks: int = _BUG_RATE_WEEKS) -> dict:
    """Fetch closed bug issues and compute weekly rates by field values.

    Reads the 'where-found' and 'root-cause-class' body fields from each
    bug issue using the GitHub API. Returns a dict with:
      bugs_per_week_by_where_found      {option: rate}
      bugs_per_week_by_root_cause_class {option: rate}
      total_bugs_in_window              int
      _error                            str or null
    """
    cutoff = datetime.now(timezone.utc) - timedelta(weeks=weeks)

    result = subprocess.run(
        [
            "gh", "api",
            f"repos/{repo}/issues?state=closed&labels=classification%3A+bug&per_page=100",
            "--paginate",
            "--jq", ".[]",
        ],
        capture_output=True,
        text=True,
        env=_gh_env(),
    )

    if result.returncode != 0:
        return {
            "bugs_per_week_by_where_found": {},
            "bugs_per_week_by_root_cause_class": {},
            "total_bugs_in_window": 0,
            "_error": "GitHub query failed: " + result.stderr.strip()[:200],
        }

    by_where_found: dict = {k: 0 for k in WHERE_FOUND_OPTIONS}
    by_root_cause: dict = {k: 0 for k in ROOT_CAUSE_CLASSES}
    total = 0

    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            issue = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(issue, dict):
            continue
        if "pull_request" in issue:
            continue
        closed_at_str = issue.get("closed_at") or ""
        if closed_at_str:
            try:
                closed_at = datetime.fromisoformat(
                    closed_at_str.rstrip("Z") + "+00:00"
                )
            except ValueError:
                continue
            if closed_at < cutoff:
                continue
        else:
            continue

        total += 1
        body = issue.get("body") or ""
        wf = _extract_dropdown_value(body, "where-found", WHERE_FOUND_OPTIONS)
        rc = _extract_dropdown_value(body, "root-cause-class", ROOT_CAUSE_CLASSES)
        if wf:
            by_where_found[wf] = by_where_found.get(wf, 0) + 1
        if rc:
            by_root_cause[rc] = by_root_cause.get(rc, 0) + 1

    # Convert counts to per-week rates.
    per_week_wf = {k: round(v / weeks, 3) for k, v in by_where_found.items()}
    per_week_rc = {k: round(v / weeks, 3) for k, v in by_root_cause.items()}

    return {
        "bugs_per_week_by_where_found": per_week_wf,
        "bugs_per_week_by_root_cause_class": per_week_rc,
        "total_bugs_in_window": total,
        "_error": None,
    }


def _extract_dropdown_value(body: str, field_id: str, options: list[str]) -> Optional[str]:
    """Extract the selected value of a GitHub form dropdown from the issue body.

    GitHub renders dropdown selections as the option text in the body section
    under the field's label heading.
    """
    for option in options:
        # Look for the option text in the body near a heading that matches
        # the field's label. This is a heuristic: GitHub form fields are
        # rendered as "### Label\n\nValue" in the issue body.
        if option.lower() in body.lower():
            # Confirm the option appears after the field heading.
            label_map = {
                "where-found": "Where found",
                "root-cause-class": "Root-cause class",
            }
            heading = label_map.get(field_id, field_id)
            # Find heading and check the following text.
            idx = body.find(f"### {heading}")
            if idx == -1:
                idx = body.lower().find(heading.lower())
            if idx != -1:
                snippet = body[idx: idx + 300].lower()
                if option.lower() in snippet:
                    return option
    return None


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

def load_baselines(baselines_path: Path) -> Optional[dict]:
    """Load baselines from a JSON file, or return None if the file doesn't exist."""
    if not baselines_path.exists():
        return None
    try:
        with open(baselines_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def record_baselines(baselines_path: Path, metrics: dict) -> None:
    """Write metrics as the baseline record."""
    baseline = {
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "measures": metrics,
    }
    baselines_path.parent.mkdir(parents=True, exist_ok=True)
    with open(baselines_path, "w", encoding="utf-8") as f:
        json.dump(baseline, f, indent=2)
        f.write("\n")


# ---------------------------------------------------------------------------
# Top-level report
# ---------------------------------------------------------------------------

def compute_all_metrics(
    features_dir: Path,
    repo: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> dict:
    """Compute all testing process and vocabulary measures.

    Returns a flat dict of all measures plus metadata.
    """
    scenario_m = collect_scenario_metrics(features_dir, repo_root=repo_root)
    catalogue_m = collect_catalogue_metrics(features_dir)

    bug_m: dict
    if repo:
        bug_m = collect_bug_metrics(repo)
    else:
        bug_m = {
            "bugs_per_week_by_where_found": {},
            "bugs_per_week_by_root_cause_class": {},
            "total_bugs_in_window": 0,
            "_error": "no REPO provided",
        }

    drift_count = scenario_m["pending_count"]

    return {
        "scenarios_realised_share": scenario_m["scenarios_realised_share"],
        "drift_count": drift_count,
        "pending_count": scenario_m["pending_count"],
        "oldest_pending_age_days": scenario_m["oldest_pending_age_days"],
        "bugs_per_week_by_where_found": bug_m["bugs_per_week_by_where_found"],
        "bugs_per_week_by_root_cause_class": bug_m["bugs_per_week_by_root_cause_class"],
        "steps_matched_share": catalogue_m["steps_matched_share"],
        "phrases_per_kind": catalogue_m["phrases_per_kind"],
        "code_backed_share": catalogue_m["code_backed_share"],
        "executor_mutation_score": None,
        "_meta": {
            "total_scenarios": scenario_m["total_scenarios"],
            "realised_count": scenario_m["realised_count"],
            "total_entries": catalogue_m["total_entries"],
            "code_backed_entries": catalogue_m["code_backed_entries"],
            "total_steps": catalogue_m["total_steps"],
            "steps_matched": catalogue_m["steps_matched"],
            "total_bugs_in_window": bug_m["total_bugs_in_window"],
            "bug_window_weeks": _BUG_RATE_WEEKS,
            "bug_error": bug_m.get("_error"),
            "catalogue_error": catalogue_m.get("_error"),
        },
    }


def print_report(metrics: dict, baselines: Optional[dict] = None) -> None:
    """Print a human-readable report of all measures."""

    def _fmt(value, baseline_value=None, is_rate: bool = False) -> str:
        if value is None:
            return "null"
        if isinstance(value, float):
            if is_rate:
                s = f"{value:.3f}"
            else:
                s = f"{value:.4f}"
        else:
            s = str(value)
        if baseline_value is not None:
            if isinstance(value, (int, float)) and isinstance(baseline_value, (int, float)):
                delta = value - baseline_value
                s += f"  (baseline: {baseline_value}, delta: {delta:+.4g})"
        return s

    bm = baselines.get("measures", {}) if baselines else {}

    print("Testing Process Metrics")
    print("=" * 60)

    meta = metrics.get("_meta", {})
    total = meta.get("total_scenarios", 0)
    realised = meta.get("realised_count", 0)
    pending = metrics.get("pending_count", 0)
    print(f"\n--- Scenarios (06 s11) ---")
    print(f"  Total scenarios:            {total}")
    print(f"  Realised (not @pending):    {realised}")
    print(f"  Pending (@pending):         {pending}")
    print(
        f"  scenarios_realised_share:   "
        f"{_fmt(metrics.get('scenarios_realised_share'), bm.get('scenarios_realised_share'))}"
    )
    print(
        f"  drift_count:                "
        f"{_fmt(metrics.get('drift_count'), bm.get('drift_count'))}"
    )
    print(
        f"  pending_count:              "
        f"{_fmt(metrics.get('pending_count'), bm.get('pending_count'))}"
    )
    print(
        f"  oldest_pending_age_days:    "
        f"{_fmt(metrics.get('oldest_pending_age_days'), bm.get('oldest_pending_age_days'))}"
    )

    print(f"\n--- Bugs (06 s11, {meta.get('bug_window_weeks', 4)}-week window) ---")
    bug_err = meta.get("bug_error")
    if bug_err:
        print(f"  [warning: {bug_err}]")
    print("  By where found:")
    for k, v in (metrics.get("bugs_per_week_by_where_found") or {}).items():
        bv = (bm.get("bugs_per_week_by_where_found") or {}).get(k)
        print(f"    {k}: {_fmt(v, bv, is_rate=True)} bugs/week")
    print("  By root-cause class:")
    for k, v in (metrics.get("bugs_per_week_by_root_cause_class") or {}).items():
        bv = (bm.get("bugs_per_week_by_root_cause_class") or {}).get(k)
        print(f"    {k}: {_fmt(v, bv, is_rate=True)} bugs/week")

    total_entries = meta.get("total_entries", 0)
    code_backed = meta.get("code_backed_entries", 0)
    total_steps = meta.get("total_steps", 0)
    steps_matched = meta.get("steps_matched", 0)
    cat_err = meta.get("catalogue_error")

    print(f"\n--- Vocabulary (07 s10) ---")
    if cat_err:
        print(f"  [warning: {cat_err}]")
    print(f"  Total catalogue entries:    {total_entries}")
    print(f"  Code-backed entries:        {code_backed}")
    print(
        f"  code_backed_share:          "
        f"{_fmt(metrics.get('code_backed_share'), bm.get('code_backed_share'))}"
    )
    print(f"\n  Phrases per kind:")
    for kind, count in sorted((metrics.get("phrases_per_kind") or {}).items()):
        bv = (bm.get("phrases_per_kind") or {}).get(kind)
        print(f"    {kind}: {_fmt(count, bv)}")
    print(f"\n  Total steps in feature files: {total_steps}")
    print(f"  Steps matching one entry:     {steps_matched}")
    print(
        f"  steps_matched_share:          "
        f"{_fmt(metrics.get('steps_matched_share'), bm.get('steps_matched_share'))}"
    )
    print(
        f"\n  executor_mutation_score:    "
        f"{_fmt(metrics.get('executor_mutation_score'), bm.get('executor_mutation_score'))} "
        f"[not yet measured automatically]"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Compute testing process and vocabulary measures."
    )
    parser.add_argument(
        "--features", default=None, metavar="PATH",
        help="Root of the docs/features/ tree (default: AI_AGILE_ROOT/docs/features)",
    )
    parser.add_argument(
        "--repo", default=None, metavar="OWNER/REPO",
        help="GitHub repo for bug queries (default: REPO env var)",
    )
    parser.add_argument(
        "--json", dest="output_json", action="store_true",
        help="Emit metrics as JSON to stdout instead of a human-readable report",
    )
    parser.add_argument(
        "--record-baseline", action="store_true",
        help="Write current metrics to the baselines file and exit",
    )
    parser.add_argument(
        "--baselines", default=None, metavar="PATH",
        help="Path to the baselines JSON file",
    )
    args = parser.parse_args(argv)

    repo_root_str = os.environ.get("AI_AGILE_ROOT") or os.getcwd()
    repo_root = Path(repo_root_str)

    if args.features:
        features_dir = Path(args.features)
    else:
        features_dir = repo_root / "docs" / "features"

    repo = args.repo or os.environ.get("REPO", "")

    baselines_path = Path(args.baselines) if args.baselines else (
        repo_root / "pipeline" / "testing-process-baselines.json"
    )

    metrics = compute_all_metrics(features_dir, repo=repo or None, repo_root=repo_root)

    if args.record_baseline:
        record_baselines(baselines_path, metrics)
        print(f"Baselines recorded to {baselines_path}", file=sys.stderr)
        if args.output_json:
            print(json.dumps(metrics, indent=2))
        else:
            print_report(metrics)
        return

    baselines = load_baselines(baselines_path)

    if args.output_json:
        output = dict(metrics)
        if baselines:
            output["_baselines"] = baselines
        print(json.dumps(output, indent=2))
    else:
        print_report(metrics, baselines=baselines)


if __name__ == "__main__":
    main()
