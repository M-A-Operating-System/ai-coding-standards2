#!/usr/bin/env python3
"""
check_drift.py -- verify that product tests and feature scenarios are in sync.

Usage:
    python pipeline/check_drift.py --junit RESULTS_XML --features FEATURES_DIR

Exits 0 when both checks pass, 1 when either fails.

Checks (STD-PROC-032):
  1. Drift: a scenario that is not @pending has no passing result in the XML.
  2. Orphan: a product test (has a case_id property) maps to no known scenario.

Unit tests (no case_id property in the JUnit XML) are excluded from both checks.
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from feature_files import FeatureFileError, parse_feature_file


def _load_scenarios(features_dir: Path) -> tuple[set[str], set[str]]:
    """Return (all_case_ids, pending_case_ids) from .feature files under features_dir."""
    all_ids: set[str] = set()
    pending_ids: set[str] = set()
    for feat_file in sorted(features_dir.rglob("*.feature")):
        try:
            cases = parse_feature_file(str(feat_file), root=str(features_dir))
        except FeatureFileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)
        for case in cases:
            all_ids.add(case["id"])
            if case.get("pending"):
                pending_ids.add(case["id"])
    return all_ids, pending_ids


def _parse_junit(xml_path: Path) -> tuple[set[str], set[str]]:
    """Return (product_case_ids, passing_case_ids) from a JUnit XML file.

    product_case_ids: every case_id property found in the report.
    passing_case_ids: case_ids whose testcase has no failure/error/skipped element.
    """
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        print(f"error: JUnit XML is malformed: {xml_path}: {exc}", file=sys.stderr)
        sys.exit(1)
    root = tree.getroot()

    product_ids: set[str] = set()
    passing_ids: set[str] = set()

    for tc in root.iter("testcase"):
        case_id = None
        props = tc.find("properties")
        if props is not None:
            for prop in props.findall("property"):
                if prop.get("name") == "case_id":
                    case_id = prop.get("value")
                    break
        if case_id is None:
            continue  # unit test; skip

        product_ids.add(case_id)
        has_failure = (
            tc.find("failure") is not None
            or tc.find("error") is not None
            or tc.find("skipped") is not None
        )
        if not has_failure:
            passing_ids.add(case_id)

    return product_ids, passing_ids


def check_drift(features_dir: Path, junit_path: Path) -> list[str]:
    """Return a list of drift/orphan messages (empty means clean)."""
    all_ids, pending_ids = _load_scenarios(features_dir)
    non_pending_ids = all_ids - pending_ids
    product_ids, passing_ids = _parse_junit(junit_path)

    failures = []

    for scenario_id in sorted(non_pending_ids):
        if scenario_id not in passing_ids:
            failures.append(f"drift: scenario has no passing result: {scenario_id}")

    for case_id in sorted(product_ids):
        if case_id not in all_ids:
            failures.append(f"orphan: product test maps to no scenario: {case_id}")

    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check for drift between scenarios and test results."
    )
    parser.add_argument(
        "--junit", required=True, metavar="PATH",
        help="JUnit XML file produced by pytest --junitxml",
    )
    parser.add_argument(
        "--features", required=True, metavar="PATH",
        help="Root directory of feature files (docs/features/)",
    )
    args = parser.parse_args(argv)

    junit_path = Path(args.junit)
    features_dir = Path(args.features)

    if not junit_path.is_file():
        print(f"error: JUnit XML file not found: {junit_path}", file=sys.stderr)
        sys.exit(1)
    if not features_dir.is_dir():
        print(f"error: features directory not found: {features_dir}", file=sys.stderr)
        sys.exit(1)

    failures = check_drift(features_dir, junit_path)
    if failures:
        for msg in failures:
            print(msg)
        sys.exit(1)

    print("ok: no drift detected")


if __name__ == "__main__":
    main()
