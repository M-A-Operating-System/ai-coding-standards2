"""
Parses native Gherkin .feature files, expands Scenario Outline rows into
individual cases, and derives stable case IDs per design spec 06 s3.4.

Case ID format: capability/feature/scenario[/row]
  capability: directory portion of the path argument; when a root is given,
              the directory relative to that root (for example root
              docs/features and path <abs>/docs/features/cap/feat.feature
              give capability "cap")
  feature:    file name without extension
  scenario:   value of the @id: tag on the scenario or outline
  row:        value of the 'row' column in an Examples table (outlines only)
"""

import os
import re

from gherkin.errors import ParserError
from gherkin.parser import Parser
from gherkin.token_scanner import TokenScanner


class FeatureFileError(ValueError):
    pass


def parse_gherkin(text):
    """Parse Gherkin text with the official parser. ParserError propagates."""
    return Parser().parse(TokenScanner(text))


def id_tag_values(tags):
    """Return the values of every @id: tag in a scenario's tag list, in order."""
    return [t["name"][4:] for t in tags if t.get("name", "").startswith("@id:")]


def row_column_index(header_cells):
    """Return the index of the 'row' column in an Examples header, or None."""
    for i, cell in enumerate(header_cells):
        if cell.get("value") == "row":
            return i
    return None


def parse_feature_file(path, root=None):
    """
    Parse a .feature file and return a list of case dicts.

    Each dict has a single key 'id' with the full case ID string.
    The directory component of path (os.path.dirname) is used as the
    capability segment; the file name without extension is the feature segment.
    When root is given, the capability is the directory relative to root, so an
    absolute path yields the same case IDs as the equivalent relative one.

    Raises FeatureFileError naming the file and line on parse errors or
    when a scenario carries no @id: tag, naming the file when root is given
    but the file is not under it, and naming the file when an absolute path is
    given without a root (checked after the file parses, before any case is built).
    """
    with open(path, encoding="utf-8") as f:
        text = f.read()

    try:
        doc = parse_gherkin(text)
    except ParserError as exc:
        line = _first_error_line(exc)
        raise FeatureFileError(f"{path}:{line}: {exc}") from exc

    if root is None and os.path.isabs(path):
        raise FeatureFileError(
            f"{path}: an absolute path needs a root so case IDs are repo-relative"
        )

    capability = os.path.dirname(path)
    if root is not None:
        capability = os.path.relpath(capability, root).replace(os.sep, "/")
        if capability == ".":
            capability = ""
        elif capability == ".." or capability.startswith("../"):
            raise FeatureFileError(f"{path}: file is not under root {root}")
    feature = os.path.splitext(os.path.basename(path))[0]
    prefix = f"{capability}/{feature}" if capability else feature

    cases = []
    feature_node = doc.get("feature") or {}
    for child in feature_node.get("children", []):
        scenario = child.get("scenario")
        if scenario is None:
            continue
        tags = scenario.get("tags", [])
        line = scenario.get("location", {}).get("line", 0)
        scenario_id = _extract_id_tag(tags, path, line)
        examples = scenario.get("examples", [])

        pending = any(t.get("name") == "@pending" for t in tags)
        if not examples:
            cases.append({"id": f"{prefix}/{scenario_id}", "pending": pending})
        else:
            for block in examples:
                header_cells = block.get("tableHeader", {}).get("cells", [])
                row_col = row_column_index(header_cells)
                block_line = block.get("location", {}).get("line", line)
                if row_col is None:
                    raise FeatureFileError(
                        f"{path}:{block_line}: Scenario Outline Examples table has no 'row' column"
                    )
                for row in block.get("tableBody", []):
                    cells = row.get("cells", [])
                    row_line = row.get("location", {}).get("line", block_line)
                    row_value = cells[row_col]["value"] if row_col < len(cells) else ""
                    if not row_value:
                        raise FeatureFileError(
                            f"{path}:{row_line}: 'row' column value must not be empty"
                        )
                    cases.append({"id": f"{prefix}/{scenario_id}/{row_value}", "pending": pending})

    return cases


def _extract_id_tag(tags, file_path, line):
    # Returns the first @id: tag; validate_cases.check_file enforces exactly one.
    for tag in tags:
        name = tag.get("name", "")
        if name.startswith("@id:"):
            value = name[4:]
            if not value:
                raise FeatureFileError(f"{file_path}:{line}: @id: tag has an empty value")
            return value
    raise FeatureFileError(f"{file_path}:{line}: scenario has no @id: tag")


def _first_error_line(exc):
    if hasattr(exc, "errors") and exc.errors:
        loc = getattr(exc.errors[0], "location", None)
        if isinstance(loc, dict) and "line" in loc:
            return loc["line"]
    match = re.search(r"\((\d+):\d+\)", str(exc))
    if match:
        return int(match.group(1))
    return 0
