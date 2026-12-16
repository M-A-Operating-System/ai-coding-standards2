"""
Parses native Gherkin .feature files, expands Scenario Outline rows into
individual cases, and derives stable case IDs per design spec 06 s3.4.

Case ID format: capability/feature/scenario[/row]
  capability: directory portion of the path argument (the folder relative to
              docs/features/ by convention)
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


def parse_feature_file(path):
    """
    Parse a .feature file and return a list of case dicts.

    Each dict has a single key 'id' with the full case ID string.
    The directory component of path (os.path.dirname) is used as the
    capability segment; the file name without extension is the feature segment.

    Raises FeatureFileError naming the file and line on parse errors or
    when a scenario carries no @id: tag.
    """
    with open(path, encoding="utf-8") as f:
        text = f.read()

    parser = Parser()
    try:
        doc = parser.parse(TokenScanner(text))
    except ParserError as exc:
        line = _first_error_line(exc)
        raise FeatureFileError(f"{path}:{line}: {exc}") from exc

    capability = os.path.dirname(path)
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

        if not examples:
            cases.append({"id": f"{prefix}/{scenario_id}"})
        else:
            for block in examples:
                header_cells = block.get("tableHeader", {}).get("cells", [])
                row_col = _row_column_index(header_cells)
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
                    cases.append({"id": f"{prefix}/{scenario_id}/{row_value}"})

    return cases


def _extract_id_tag(tags, file_path, line):
    for tag in tags:
        name = tag.get("name", "")
        if name.startswith("@id:"):
            value = name[4:]
            if not value:
                raise FeatureFileError(f"{file_path}:{line}: @id: tag has an empty value")
            return value
    raise FeatureFileError(f"{file_path}:{line}: scenario has no @id: tag")


def _row_column_index(header_cells):
    for i, cell in enumerate(header_cells):
        if cell.get("value") == "row":
            return i
    return None


def _first_error_line(exc):
    if hasattr(exc, "errors") and exc.errors:
        loc = getattr(exc.errors[0], "location", None)
        if isinstance(loc, dict) and "line" in loc:
            return loc["line"]
    match = re.search(r"\((\d+):\d+\)", str(exc))
    if match:
        return int(match.group(1))
    return 0
