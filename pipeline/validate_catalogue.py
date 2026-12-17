#!/usr/bin/env python3
"""
validate_catalogue.py - Load and validate step catalogues against feature files.

Loads step catalogue entries from YAML files under docs/features/<capability>/_steps/
and the shared docs/features/_steps/, then validates each step in the given feature
files against the loaded catalogue using Cucumber Expressions with typed parameters.

Usage:
    python pipeline/validate_catalogue.py \\
        [--root ROOT] [--executors KIND,...] FEATURE_FILE...

Arguments:
    FEATURE_FILE  Feature file(s) to validate.
    --root ROOT   Root of the docs/features/ tree. The capability is derived from
                  the feature file's directory relative to this root.
                  Default: docs/features relative to the repository root.
    --executors   Comma-separated list of kinds with registered executors.
                  When given, steps whose kind is not in this list are rejected.
                  When omitted, the executor check is skipped.

Exit status: 0 when all steps match exactly one catalogue entry with a valid oracle;
             1 on any error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("ERROR: pyyaml not installed. Run: pip install pyyaml", file=sys.stderr)
    sys.exit(2)

try:
    import jsonschema
except ImportError:
    print("ERROR: jsonschema not installed. Run: pip install jsonschema", file=sys.stderr)
    sys.exit(2)

try:
    from gherkin.errors import ParserError
    from gherkin.parser import Parser
    from gherkin.token_scanner import TokenScanner
except ImportError:
    print(
        "ERROR: gherkin-official not installed. Run: pip install gherkin-official",
        file=sys.stderr,
    )
    sys.exit(2)


HERE = Path(__file__).parent
_SCHEMA_PATH = HERE / "schemas" / "step-catalogue.schema.json"

VALID_ORACLES = frozenset({"equals", "contains", "matches", "absent", "count", "exists"})

# Maps gherkin keywordType to catalogue role; None means inherit previous step's role.
_KEYWORD_TYPE_TO_ROLE = {
    "Context": "precondition",
    "Action": "action",
    "Outcome": "observation",
    "Conjunction": None,
}

# Placeholder text substituted for <col> in outline template steps during structural
# matching. It is long enough to avoid accidental overlap with phrase literal text.
_OUTLINE_PLACEHOLDER = "outline__placeholder__value"
_OUTLINE_COL_RE = re.compile(r"<[^>]+>")


class CatalogueError(ValueError):
    """Raised when a catalogue YAML file fails to load or validate."""


class CatalogueEntry:
    """One validated entry from a step catalogue YAML file."""

    def __init__(self, data: dict, source_file: str) -> None:
        self.phrase: str = data["phrase"]
        self.role: str = data["role"]
        self.kind: str = data["kind"]
        self.parameters: dict = data.get("parameters") or {}
        self.oracle: dict | None = data.get("oracle")
        self.description: str = data["description"]
        self.code_backed: dict | None = data.get("code_backed")
        self.source_file: str = source_file
        try:
            self._re = re.compile(phrase_to_regex(self.phrase, self.parameters))
            self._structural_re = re.compile(
                phrase_to_regex(self.phrase, self.parameters, structural=True)
            )
        except re.error as exc:
            raise CatalogueError(
                f"{source_file}: {self.phrase}: invalid regex in parameters: {exc}"
            ) from exc

    def matches(self, text: str) -> bool:
        """True when text matches the phrase's type-aware regex."""
        return bool(self._re.match(text))

    def matches_structural(self, text: str) -> bool:
        """True when text matches the phrase's structural regex (all params become .*)."""
        return bool(self._structural_re.match(text))


# ---------------------------------------------------------------------------
# Cucumber Expression -> regex
# ---------------------------------------------------------------------------

def phrase_to_regex(
    phrase: str,
    parameters: dict | None = None,
    structural: bool = False,
) -> str:
    """Convert a Cucumber Expression phrase to a Python regex string.

    When structural=True every parameter placeholder becomes (.*) so that
    outline template steps (with <col> substituted as a fixed placeholder) can
    be matched purely on phrase structure before per-row type validation.
    """
    if parameters is None:
        parameters = {}
    result = "^"
    last = 0
    for m in re.finditer(r"\{([^}]+)\}", phrase):
        result += re.escape(phrase[last : m.start()])
        result += "(.*)" if structural else _param_to_capture(m.group(1), parameters)
        last = m.end()
    result += re.escape(phrase[last:])
    result += "$"
    return result


def _param_to_capture(expr: str, parameters: dict) -> str:
    """Return a regex capture group for a Cucumber Expression parameter."""
    if ":" in expr:
        # Inline alternation: name:val1|val2
        _, _, values_str = expr.partition(":")
        return "(" + "|".join(re.escape(v) for v in values_str.split("|")) + ")"

    # Built-in Cucumber Expression types
    if expr == "int":
        return r"(-?\d+)"
    if expr == "float":
        return r"(-?\d*\.?\d+)"
    if expr == "word":
        return r"(\S+)"
    if expr == "string":
        return r'("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'

    # Named parameter from the entry's parameters dict
    param_def = parameters.get(expr)
    if param_def is None:
        return r"(.+)"
    if isinstance(param_def, str):
        return _type_name_capture(param_def)
    if isinstance(param_def, dict):
        ptype = param_def.get("type", "")
        if ptype == "enumeration":
            vals = param_def.get("values") or []
            if vals:
                return "(" + "|".join(re.escape(str(v)) for v in vals) + ")"
        elif ptype == "regex":
            return "(" + (param_def.get("pattern") or ".+") + ")"
    return r"(.+)"


def _type_name_capture(name: str) -> str:
    # Named parameter type:"string" matches any non-empty text (.+), unlike the
    # built-in {string} Cucumber type which requires a quoted-string literal.
    return {
        "integer": r"(-?\d+)",
        "float": r"(-?\d*\.?\d+)",
        "word": r"(\S+)",
        "string": r"(.+)",
        "table": r"(.+)",
    }.get(name, r"(.+)")


# ---------------------------------------------------------------------------
# Catalogue loading
# ---------------------------------------------------------------------------

def _load_schema() -> dict:
    with open(_SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


def load_catalogue_file(path: Path, schema: dict) -> list[CatalogueEntry]:
    """Parse and schema-validate one YAML file; return its entries.

    Raises CatalogueError naming the file, entry phrase, and offending field on
    any schema violation.  Also raises CatalogueError for observation entries
    that declare no oracle (a semantic rule the JSON Schema cannot express).
    """
    with open(path, encoding="utf-8") as f:
        try:
            data = yaml.safe_load(f)
        except yaml.YAMLError as exc:
            raise CatalogueError(f"{path}: YAML parse error: {exc}") from exc

    if data is None:
        return []
    if not isinstance(data, list):
        raise CatalogueError(f"{path}: catalogue must be a YAML list of entries")

    validator = jsonschema.Draft7Validator(schema)
    schema_errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if schema_errors:
        err = schema_errors[0]
        path_parts = list(err.absolute_path)
        idx = path_parts[0] if path_parts and isinstance(path_parts[0], int) else None
        if idx is not None and isinstance(data[idx], dict):
            phrase = data[idx].get("phrase", f"entry[{idx}]")
            # For "required property" errors the missing field name is in the message.
            field_match = re.search(r"'(\w+)' is a required property", err.message)
            field = field_match.group(1) if field_match else (
                "/".join(str(p) for p in path_parts[1:]) or "(entry)"
            )
        else:
            phrase = "(unknown)"
            field = "/".join(str(p) for p in path_parts) or "(entry)"
        raise CatalogueError(f"{path}: {phrase}: {field}: {err.message}")

    entries = []
    for i, entry_data in enumerate(data):
        if not isinstance(entry_data, dict):
            continue
        phrase = entry_data.get("phrase", f"entry[{i}]")
        # Semantic rule: observation entries must declare an oracle.
        if entry_data.get("role") == "observation" and "oracle" not in entry_data:
            raise CatalogueError(
                f"{path}: {phrase}: observation has no oracle"
            )
        # Semantic rule: oracle.compare must be from the closed set.
        oracle = entry_data.get("oracle")
        if oracle is not None:
            compare = oracle.get("compare", "")
            if compare not in VALID_ORACLES:
                raise CatalogueError(
                    f"{path}: {phrase}: oracle compare '{compare}' is not in the "
                    f"closed set ({', '.join(sorted(VALID_ORACLES))})"
                )
        entries.append(CatalogueEntry(entry_data, str(path)))
    return entries


def _load_steps_dir(steps_dir: Path, schema: dict) -> list[CatalogueEntry]:
    """Load all *.yaml files from a _steps/ directory."""
    if not steps_dir.is_dir():
        return []
    entries: list[CatalogueEntry] = []
    for yaml_file in sorted(steps_dir.glob("*.yaml")):
        entries.extend(load_catalogue_file(yaml_file, schema))
    return entries


def load_catalogue(
    root: Path, capability: str, schema: dict
) -> list[CatalogueEntry]:
    """Load the merged catalogue (capability + shared) for one capability.

    Raises CatalogueError when the same phrase appears more than once across
    the loaded files.
    """
    shared = _load_steps_dir(root / "_steps", schema)
    cap_entries = _load_steps_dir(root / capability / "_steps", schema) if capability else []
    all_entries = cap_entries + shared

    seen: dict[str, str] = {}  # phrase -> source_file
    for entry in all_entries:
        if entry.phrase in seen:
            raise CatalogueError(
                f"duplicate phrase: '{entry.phrase}' defined in "
                f"{seen[entry.phrase]} and {entry.source_file}"
            )
        seen[entry.phrase] = entry.source_file

    return all_entries


# ---------------------------------------------------------------------------
# Feature file validation
# ---------------------------------------------------------------------------

def _parse_gherkin(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    try:
        return Parser().parse(TokenScanner(text))
    except ParserError as exc:
        raise CatalogueError(f"{path}: Gherkin parse error: {exc}") from exc


def _matching_entries(
    text: str, role: str, entries: list[CatalogueEntry]
) -> list[CatalogueEntry]:
    """Return catalogue entries of the given role whose phrase matches text."""
    return [e for e in entries if e.role == role and e.matches(text)]


def _structural_entries(
    text: str, role: str, entries: list[CatalogueEntry]
) -> list[CatalogueEntry]:
    """Return entries of the given role that structurally match text."""
    return [e for e in entries if e.role == role and e.matches_structural(text)]


def _validate_step_match(
    step_text: str,
    role: str,
    entries: list[CatalogueEntry],
    file_label: str,
    line: int,
    known_executors: frozenset[str] | None,
) -> list[str]:
    """Return error strings for one step, or empty list when step is valid."""
    matched = _matching_entries(step_text, role, entries)
    if len(matched) == 0:
        return [f"{file_label}:{line}: step '{step_text}': no matching catalogue entry"]
    if len(matched) > 1:
        phrases = ", ".join(f"'{e.phrase}'" for e in matched)
        return [
            f"{file_label}:{line}: step '{step_text}': "
            f"matches more than one catalogue entry: {phrases}"
        ]
    entry = matched[0]
    errors: list[str] = []

    if known_executors is not None and entry.kind not in known_executors:
        errors.append(
            f"{file_label}:{line}: step '{step_text}': "
            f"kind '{entry.kind}' has no registered executor"
        )

    if role == "observation":
        expected = entry.oracle.get("expected", "")
        if not expected:
            errors.append(
                f"{file_label}:{line}: step '{step_text}': "
                f"oracle expected value is empty"
            )

    return errors


def validate_feature_file(
    path: Path,
    entries: list[CatalogueEntry],
    known_executors: frozenset[str] | None = None,
) -> tuple[list[str], dict[str, list[tuple[str, int]]]]:
    """Validate all steps in a feature file against catalogue entries.

    Returns:
        errors: list of error strings (empty when file is valid).
        phrase_uses: mapping of phrase -> [(file_label, scenario_line)] for
                     single-use phrase detection (counted per scenario).
    """
    try:
        doc = _parse_gherkin(path)
    except CatalogueError as exc:
        return [str(exc)], {}

    file_label = str(path)
    errors: list[str] = []
    phrase_uses: dict[str, list[tuple[str, int]]] = {}

    feature_node = doc.get("feature") or {}

    for child in feature_node.get("children", []):
        background = child.get("background")
        if background is not None:
            _validate_steps_block(
                background.get("steps", []),
                entries,
                file_label,
                known_executors,
                errors,
                phrase_uses,
                require_then=False,
                scenario_line=0,
            )
            continue

        scenario = child.get("scenario")
        if scenario is None:
            continue

        scenario_line = scenario.get("location", {}).get("line", 0)
        steps = scenario.get("steps", [])

        # Validate the scenario's own steps (non-outline or outline template).
        _validate_steps_block(
            steps,
            entries,
            file_label,
            known_executors,
            errors,
            phrase_uses,
            require_then=True,
            scenario_line=scenario_line,
        )

        # For Scenario Outlines, also validate each substituted row.
        for example_block in scenario.get("examples", []):
            header = example_block.get("tableHeader", {}).get("cells", [])
            col_names = [c.get("value", "") for c in header]
            for row in example_block.get("tableBody", []):
                cells = row.get("cells", [])
                row_line = row.get("location", {}).get("line", scenario_line)
                row_values = {
                    col_names[i]: cells[i].get("value", "")
                    for i in range(min(len(col_names), len(cells)))
                }
                _validate_outline_row(
                    steps, row_values, row_line, entries, file_label,
                    known_executors, errors,
                )

    return errors, phrase_uses


def _validate_steps_block(
    steps: list[dict],
    entries: list[CatalogueEntry],
    file_label: str,
    known_executors: frozenset[str] | None,
    errors: list[str],
    phrase_uses: dict[str, list[tuple[str, int]]],
    require_then: bool,
    scenario_line: int,
) -> None:
    """Validate a list of steps (from one scenario or Background)."""
    prev_role: str | None = None
    has_then = False
    scenario_phrases: set[str] = set()

    for step in steps:
        ktype = step.get("keywordType", "")
        step_text = step.get("text", "")
        line = step.get("location", {}).get("line", 0)

        role = _KEYWORD_TYPE_TO_ROLE.get(ktype)
        if role is None:
            # Conjunction (And / But): inherit previous role.
            if prev_role is None:
                errors.append(
                    f"{file_label}:{line}: step '{step_text}': "
                    f"'And'/'But' has no preceding step to inherit role from"
                )
                continue
            role = prev_role
        prev_role = role

        if role == "observation":
            has_then = True

        # For outline template steps (containing <col>), do structural matching
        # to check the phrase shape; skip type-aware errors (those are per-row).
        if _OUTLINE_COL_RE.search(step_text):
            template_text = _OUTLINE_COL_RE.sub(_OUTLINE_PLACEHOLDER, step_text)
            structural = _structural_entries(template_text, role, entries)
            if len(structural) == 0:
                errors.append(
                    f"{file_label}:{line}: step '{step_text}': "
                    f"no matching catalogue entry"
                )
            elif len(structural) > 1:
                phrases = ", ".join(f"'{e.phrase}'" for e in structural)
                errors.append(
                    f"{file_label}:{line}: step '{step_text}': "
                    f"matches more than one catalogue entry: {phrases}"
                )
            else:
                scenario_phrases.add(structural[0].phrase)
                if known_executors is not None and structural[0].kind not in known_executors:
                    errors.append(
                        f"{file_label}:{line}: step '{step_text}': "
                        f"kind '{structural[0].kind}' has no registered executor"
                    )
            continue

        step_errors = _validate_step_match(
            step_text, role, entries, file_label, line, known_executors
        )
        errors.extend(step_errors)

        if not step_errors:
            matched = _matching_entries(step_text, role, entries)
            if matched:
                scenario_phrases.add(matched[0].phrase)

    if require_then and not has_then:
        # Find the last step line for the error location, or use scenario_line.
        last_line = steps[-1].get("location", {}).get("line", scenario_line) if steps else scenario_line
        errors.append(
            f"{file_label}:{last_line}: scenario starting at line {scenario_line} "
            f"has no Then step"
        )

    for phrase in scenario_phrases:
        phrase_uses.setdefault(phrase, []).append((file_label, scenario_line))


def _validate_outline_row(
    steps: list[dict],
    row_values: dict[str, str],
    row_line: int,
    entries: list[CatalogueEntry],
    file_label: str,
    known_executors: frozenset[str] | None,
    errors: list[str],
) -> None:
    """Validate steps for one Scenario Outline row after value substitution."""
    prev_role: str | None = None

    for step in steps:
        ktype = step.get("keywordType", "")
        step_text = step.get("text", "")

        # Substitute <col> placeholders with this row's values.
        def _sub(m: re.Match) -> str:
            col = m.group(0)[1:-1]  # strip < >
            return row_values.get(col, m.group(0))

        substituted = _OUTLINE_COL_RE.sub(_sub, step_text)

        role = _KEYWORD_TYPE_TO_ROLE.get(ktype)
        if role is None:
            role = prev_role
            if role is None:
                continue
        prev_role = role

        # Only report type-mismatch errors for rows where the template step was
        # structurally valid (template errors are already reported above).
        template_text = _OUTLINE_COL_RE.sub(_OUTLINE_PLACEHOLDER, step_text)
        structural = _structural_entries(template_text, role, entries)
        if len(structural) != 1:
            continue  # template-level error already reported

        matched = _matching_entries(substituted, role, entries)
        if len(matched) == 0:
            errors.append(
                f"{file_label}:{row_line}: outline row: step '{step_text}' "
                f"with substituted text '{substituted}': value does not match "
                f"parameter type for entry '{structural[0].phrase}'"
            )
        elif len(matched) > 1:
            phrases = ", ".join(f"'{e.phrase}'" for e in matched)
            errors.append(
                f"{file_label}:{row_line}: outline row: step '{step_text}' "
                f"matches more than one catalogue entry: {phrases}"
            )
        else:
            # Also validate oracle for this row's Then step.
            entry = matched[0]
            if role == "observation":
                oracle = entry.oracle
                if oracle is None:
                    errors.append(
                        f"{file_label}:{row_line}: outline row: step '{step_text}': "
                        f"observation entry has no oracle"
                    )
                else:
                    compare = oracle.get("compare", "")
                    if compare not in VALID_ORACLES:
                        errors.append(
                            f"{file_label}:{row_line}: outline row: step '{step_text}': "
                            f"oracle compare '{compare}' is not in the closed set"
                        )
                    expected = oracle.get("expected", "")
                    if not expected:
                        errors.append(
                            f"{file_label}:{row_line}: outline row: step '{step_text}': "
                            f"oracle expected value is empty"
                        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _derive_capability(feature_path: Path, root: Path) -> str:
    """Return the capability name (directory relative to root)."""
    try:
        rel = feature_path.parent.relative_to(root)
    except ValueError:
        return ""
    parts = rel.parts
    # The capability is the first directory component; _steps is not a capability.
    return parts[0] if parts and parts[0] != "_steps" else ""


def main() -> int:
    repo_root = HERE.parent
    parser = argparse.ArgumentParser(
        description="Validate Gherkin feature files against the step catalogue."
    )
    parser.add_argument(
        "feature_files",
        nargs="+",
        help="Feature file(s) to validate.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=repo_root / "docs" / "features",
        help="Root of docs/features/ (default: docs/features relative to repo root).",
    )
    parser.add_argument(
        "--executors",
        default="",
        help="Comma-separated list of kinds with registered executors. "
             "When given, steps whose kind is not in this list are rejected.",
    )
    args = parser.parse_args()

    root: Path = args.root
    known_executors: frozenset[str] | None = (
        frozenset(k.strip() for k in args.executors.split(",") if k.strip())
        if args.executors.strip()
        else None
    )

    try:
        schema = _load_schema()
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot load catalogue schema: {exc}", file=sys.stderr)
        return 1

    all_errors: list[str] = []
    all_phrase_uses: dict[str, list[tuple[str, int]]] = {}

    for feature_arg in args.feature_files:
        feature_path = Path(feature_arg)
        capability = _derive_capability(feature_path.resolve(), root.resolve())

        try:
            entries = load_catalogue(root, capability, schema)
        except CatalogueError as exc:
            all_errors.append(str(exc))
            continue

        file_errors, phrase_uses = validate_feature_file(
            feature_path, entries, known_executors
        )
        all_errors.extend(file_errors)
        for phrase, uses in phrase_uses.items():
            all_phrase_uses.setdefault(phrase, []).extend(uses)

    # Report single-use phrases (without failing).
    for phrase in sorted(all_phrase_uses):
        uses = all_phrase_uses[phrase]
        if len(uses) == 1:
            file_label, scenario_line = uses[0]
            print(
                f"WARNING: single-use phrase: '{phrase}' "
                f"(used in {file_label} at line {scenario_line})"
            )

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
