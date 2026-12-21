#!/usr/bin/env python3
"""
feature_to_tests.py -- compile the case inventory from approved feature files.

For each feature file given, validates Gherkin syntax and case-identity rules
(STD-PROC-034), then extracts the pending cases that the issue delivers.

Usage:
    python pipeline/feature_to_tests.py \\
        [--root PATH] [--revision SHA] FEATURE_FILE...

    --root      Root of docs/features/ for relative case IDs (default: docs/features
                relative to repo root).
    --revision  Approved revision to record in the inventory (default: empty string).

Outputs a JSON object on stdout:
    {
      "files":    [list of source file paths],
      "cases":    [list of case ID strings],
      "pending":  [list of pending case ID strings],
      "revision": "sha-or-empty"
    }

Exits 0 on success, 1 on Gherkin parse error or case-identity violation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from feature_files import FeatureFileError, parse_feature_file
from validate_cases import check_file


def compile_inventory(
    feature_paths: list[str],
    root: str,
    revision: str = "",
) -> dict:
    """Validate and compile the case inventory from the given feature files.

    Returns a dict with keys: files, cases, pending, revision.
    Raises FeatureFileError on Gherkin parse errors or case-identity violations.
    """
    all_errors: list[str] = []
    all_cases: list[str] = []
    pending_cases: list[str] = []

    for path in feature_paths:
        errors = check_file(path)
        if errors:
            raise FeatureFileError("\n".join(errors))

        cases = parse_feature_file(path, root=root)
        for case in cases:
            case_id = case["id"]
            all_cases.append(case_id)
            if case.get("pending"):
                pending_cases.append(case_id)

    return {
        "files": feature_paths,
        "cases": all_cases,
        "pending": pending_cases,
        "revision": revision,
    }


def main() -> int:
    repo_root = HERE.parent
    default_root = str(repo_root / "docs" / "features")

    parser = argparse.ArgumentParser(
        description="Compile case inventory from approved feature files."
    )
    parser.add_argument("feature_files", nargs="*", help="Feature files to compile.")
    parser.add_argument(
        "--root",
        default=default_root,
        help="Root of docs/features/ for case ID derivation.",
    )
    parser.add_argument(
        "--revision",
        default="",
        help="Approved revision to record (e.g. git SHA).",
    )
    args = parser.parse_args()

    if not args.feature_files:
        print(
            json.dumps(
                {"files": [], "cases": [], "pending": [], "revision": args.revision}
            )
        )
        return 0

    try:
        inventory = compile_inventory(args.feature_files, args.root, args.revision)
    except FeatureFileError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(inventory, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
