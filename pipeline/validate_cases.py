#!/usr/bin/env python3
"""
validate_cases.py -- validate STD-PROC-034 case-identity rules across feature files.

Usage:
    python pipeline/validate_cases.py [FILE ...] [--base REF] [--retired-ids PATH]
                                      [--root PATH] [--skip-base-check]

If no FILE arguments are given, all *.feature files under docs/features/ are
validated (relative to --root).

Exits 0 if valid, non-zero on any violation. Violations are printed to stderr.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml
from gherkin.errors import ParserError
from gherkin.parser import Parser
from gherkin.token_scanner import TokenScanner


HERE = Path(__file__).parent
DEFAULT_ROOT = HERE.parent

_KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _is_kebab(value: str) -> bool:
    return bool(_KEBAB_RE.match(value))


def _parse_gherkin(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return Parser().parse(TokenScanner(text))


def _parse_gherkin_text(text: str) -> dict:
    return Parser().parse(TokenScanner(text))


def _id_tag_values(tags: list[dict]) -> list[str]:
    return [t["name"][4:] for t in tags if t.get("name", "").startswith("@id:")]


def check_file(path: str) -> list[str]:
    """Return a list of violation messages for a single feature file."""
    errors: list[str] = []

    folder_name = Path(path).parent.name
    if folder_name and not _is_kebab(folder_name):
        errors.append(
            f"{path}: folder name '{folder_name}' is not a valid kebab-case capability ID"
        )

    file_stem = Path(path).stem
    if not _is_kebab(file_stem):
        errors.append(
            f"{path}: file name '{file_stem}' is not a valid kebab-case feature ID"
        )

    try:
        doc = _parse_gherkin(path)
    except (ParserError, OSError) as exc:
        errors.append(f"{path}: parse error: {exc}")
        return errors

    feature_node = doc.get("feature") or {}
    ids_in_file: list[str] = []

    for child in feature_node.get("children", []):
        scenario = child.get("scenario")
        if scenario is None:
            continue

        tags = scenario.get("tags", [])
        line = scenario.get("location", {}).get("line", 0)
        id_values = _id_tag_values(tags)

        if len(id_values) == 0:
            errors.append(f"{path}:{line}: scenario has no @id: tag")
            continue

        if len(id_values) > 1:
            errors.append(
                f"{path}:{line}: scenario has {len(id_values)} @id: tags"
                f" (exactly one required): {id_values}"
            )
            for id_val in id_values:
                if not _is_kebab(id_val):
                    errors.append(
                        f"{path}:{line}: @id: value '{id_val}' is not kebab-case"
                        f" (must match [a-z0-9]+(-[a-z0-9]+)*)"
                    )
                if id_val in ids_in_file:
                    errors.append(
                        f"{path}:{line}: duplicate @id: value '{id_val}' in this file"
                    )
                else:
                    ids_in_file.append(id_val)
            continue

        scenario_id = id_values[0]

        if not _is_kebab(scenario_id):
            errors.append(
                f"{path}:{line}: @id: value '{scenario_id}' is not kebab-case"
                f" (must match [a-z0-9]+(-[a-z0-9]+)*)"
            )

        if scenario_id in ids_in_file:
            errors.append(
                f"{path}:{line}: duplicate @id: value '{scenario_id}' in this file"
            )
        else:
            ids_in_file.append(scenario_id)

        for block in scenario.get("examples", []):
            block_line = block.get("location", {}).get("line", line)
            header_cells = block.get("tableHeader", {}).get("cells", [])

            row_col: int | None = None
            for i, cell in enumerate(header_cells):
                if cell.get("value") == "row":
                    row_col = i
                    break

            if row_col is None:
                errors.append(
                    f"{path}:{block_line}: Scenario Outline Examples table"
                    f" has no 'row' column"
                )
                continue

            row_keys: list[str] = []
            for row in block.get("tableBody", []):
                cells = row.get("cells", [])
                row_line = row.get("location", {}).get("line", block_line)
                row_value = cells[row_col]["value"] if row_col < len(cells) else ""

                if not row_value:
                    errors.append(
                        f"{path}:{row_line}: 'row' column value must not be empty"
                    )
                    continue

                if not _is_kebab(row_value):
                    errors.append(
                        f"{path}:{row_line}: 'row' value '{row_value}' is not kebab-case"
                    )

                if row_value in row_keys:
                    errors.append(
                        f"{path}:{row_line}: duplicate row key '{row_value}'"
                        f" within outline '{scenario_id}'"
                    )
                else:
                    row_keys.append(row_value)

    return errors


def _extract_ids(text: str) -> set[str]:
    """Extract all @id: tag values from Gherkin text; silently skip on parse error."""
    try:
        doc = _parse_gherkin_text(text)
    except ParserError:
        return set()
    ids: set[str] = set()
    feature_node = doc.get("feature") or {}
    for child in feature_node.get("children", []):
        scenario = child.get("scenario")
        if scenario is None:
            continue
        for val in _id_tag_values(scenario.get("tags", [])):
            ids.add(val)
    return ids


def _git_show(ref: str, rel_path: str) -> str | None:
    """Return file content at ref:rel_path, or None if the path is absent."""
    try:
        result = subprocess.run(
            ["git", "show", f"{ref}:{rel_path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout if result.returncode == 0 else None
    except OSError:
        return None


def _git_ls_tree_feature_files(ref: str) -> list[str]:
    """List .feature file paths under docs/features/ at ref; empty on error."""
    try:
        result = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", ref, "docs/features/"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return []
        return [
            line for line in result.stdout.splitlines() if line.endswith(".feature")
        ]
    except OSError:
        return []


def _load_retired_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or []
    if not isinstance(data, list):
        sys.exit(
            f"error: {path}: _retired-ids.yaml must be a YAML list, "
            f"got {type(data).__name__}"
        )
    return {str(item) for item in data}


def check_retired_id_reuse(files: list[str], retired_ids: set[str]) -> list[str]:
    """Return errors for any current file that reuses a retired ID."""
    errors: list[str] = []
    for path in files:
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        for id_value in _extract_ids(text):
            if id_value in retired_ids:
                errors.append(
                    f"{path}: ID '{id_value}' is listed as retired and must not be reused"
                )
    return errors


def check_base_branch(
    files: list[str],
    base_ref: str,
    retired_ids: set[str],
    root: Path,
) -> list[str]:
    """Return errors for base-branch ID immutability violations."""
    errors: list[str] = []

    current_rel: set[str] = set()
    for path in files:
        try:
            rel = str(Path(path).relative_to(root))
        except ValueError:
            rel = path
        current_rel.add(rel)

    # Check IDs that have disappeared from each file still present on the branch
    for path in files:
        try:
            rel = str(Path(path).relative_to(root))
        except ValueError:
            rel = path

        base_text = _git_show(base_ref, rel)
        if base_text is None:
            continue

        base_ids = _extract_ids(base_text)

        try:
            with open(path, encoding="utf-8") as f:
                current_text = f.read()
        except OSError:
            continue
        current_ids = _extract_ids(current_text)

        for base_id in base_ids:
            if base_id not in current_ids and base_id not in retired_ids:
                errors.append(
                    f"{path}: base-branch ID '{base_id}' was removed or changed"
                    f" and is not listed in _retired-ids.yaml"
                )

    # Check IDs in files deleted on this branch
    for rel in _git_ls_tree_feature_files(base_ref):
        if rel in current_rel:
            continue
        base_text = _git_show(base_ref, rel)
        if base_text is None:
            continue
        for base_id in _extract_ids(base_text):
            if base_id not in retired_ids:
                errors.append(
                    f"{rel}: base-branch ID '{base_id}' was removed"
                    f" (file deleted) and is not listed in _retired-ids.yaml"
                )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate STD-PROC-034 case-identity rules across feature files"
    )
    parser.add_argument("files", nargs="*", help="Feature files to validate")
    parser.add_argument(
        "--base",
        default="origin/main",
        help="Git ref for base-branch comparison (default: origin/main)",
    )
    parser.add_argument(
        "--retired-ids",
        type=Path,
        default=None,
        dest="retired_ids",
        help="Path to _retired-ids.yaml (default: docs/features/_retired-ids.yaml)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="Repository root (default: inferred from this script's location)",
    )
    parser.add_argument(
        "--skip-base-check",
        action="store_true",
        dest="skip_base_check",
        help="Skip the base-branch immutability check",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    retired_ids_path = args.retired_ids or root / "docs" / "features" / "_retired-ids.yaml"

    if args.files:
        files = args.files
    else:
        features_dir = root / "docs" / "features"
        files = [str(p) for p in features_dir.rglob("*.feature")] if features_dir.is_dir() else []

    if not files:
        print("OK: no feature files found")
        return 0

    retired_ids = _load_retired_ids(retired_ids_path)

    all_errors: list[str] = []

    for path in files:
        all_errors += check_file(path)

    all_errors += check_retired_id_reuse(files, retired_ids)

    if not args.skip_base_check:
        all_errors += check_base_branch(files, args.base, retired_ids, root)

    if all_errors:
        for err in all_errors:
            print(err, file=sys.stderr)
        return 1

    print(f"OK: {len(files)} file(s) validated, no violations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
