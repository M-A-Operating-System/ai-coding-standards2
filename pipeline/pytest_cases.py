"""
pytest plugin: attaches Gherkin case IDs as JUnit properties and provides
a --case-id option that selects cases by their stable identity.

Loaded via tests/conftest.py:
    pytest_plugins = ["pytest_cases"]
"""
import re
from pathlib import Path
from typing import Optional

import pytest


def _features_root(config) -> Optional[Path]:
    root = Path(str(config.rootdir))
    candidate = root / "docs" / "features"
    return candidate if candidate.is_dir() else None


def _all_feature_files(root: Path):
    return list(root.rglob("*.feature"))


def _id_values_in_file(path: Path):
    """Extract @id: tag values from a feature file."""
    return re.findall(r'@id:([a-z0-9][a-z0-9-]*)', path.read_text(encoding="utf-8"))


def _build_id_map(feat_root: Optional[Path]) -> dict:
    """Return mapping id_value -> [feature Path, ...] for every feature file under feat_root.

    An id only has to be unique within its own file, so one id can map to several files.
    """
    if feat_root is None:
        return {}
    mapping: dict = {}
    for fp in _all_feature_files(feat_root):
        for id_val in _id_values_in_file(fp):
            mapping.setdefault(id_val, []).append(fp)
    return mapping


def _get_id_marker_value(item) -> Optional[str]:
    """Return the @id: marker value from an item, or None."""
    for marker in item.iter_markers():
        if marker.name.startswith("id:"):
            return marker.name[3:]
    return None


def _get_bdd_feature_path(item) -> Optional[Path]:
    """Try to get the feature file path from a pytest-bdd item."""
    fn = getattr(item, "function", None)
    if fn is None:
        return None
    scenario = getattr(fn, "__scenario__", None)
    if scenario is not None:
        feature = getattr(scenario, "feature", None)
        if feature is not None:
            filename = getattr(feature, "filename", None)
            if filename is not None:
                return Path(str(filename))
    return None


def _get_row(item) -> Optional[str]:
    """Return the 'row' parameter value for a scenario outline item."""
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    return callspec.params.get("row")


def build_case_id(item, feat_root: Optional[Path], id_map: dict) -> Optional[str]:
    """Build the full case ID for a product test item.

    Returns None when the item carries no @id: marker.
    """
    id_val = _get_id_marker_value(item)
    if id_val is None:
        return None

    feat_path = _get_bdd_feature_path(item)
    if feat_path is None:
        candidates = id_map.get(id_val, [])
        if len(candidates) > 1:
            names = ", ".join(sorted(str(c) for c in candidates))
            raise AmbiguousCaseId(
                f"@id:{id_val} is declared in several feature files ({names}) and "
                f"{item.nodeid} does not say which one it belongs to"
            )
        feat_path = candidates[0] if candidates else None

    if feat_path is None or feat_root is None:
        row = _get_row(item)
        return f"{id_val}/{row}" if row else id_val

    try:
        rel = Path(str(feat_path)).relative_to(feat_root)
    except ValueError:
        row = _get_row(item)
        return f"{id_val}/{row}" if row else id_val

    parts = rel.parts
    if len(parts) >= 2:
        capability = parts[0]
        feature = Path(parts[-1]).stem
        if len(parts) == 2:
            prefix = f"{capability}/{feature}"
        else:
            middle = "/".join(parts[1:-1])
            prefix = f"{capability}/{middle}/{feature}"
    else:
        prefix = Path(parts[0]).stem if parts else ""

    row = _get_row(item)
    return f"{prefix}/{id_val}/{row}" if row else f"{prefix}/{id_val}"


class AmbiguousCaseId(Exception):
    """An @id: is declared in several feature files and the item does not say which."""


class _CasesPlugin:
    def __init__(self, config):
        self._feat_root = _features_root(config)
        self._id_map = _build_id_map(self._feat_root)
        self._register_markers(config)

    def _register_markers(self, config):
        config.addinivalue_line(
            "markers", "product: generated product test linked to a Gherkin scenario"
        )
        config.addinivalue_line("markers", "pending: designed but not yet built")
        # An ini "markers" line is split on ':' to get the marker name, so it can
        # never register a name such as 'id:read-by-visibility'. pytest-bdd turns
        # every Gherkin tag into pytest.mark.<tag>, and --strict-markers checks the
        # names in MarkGenerator._markers, so add the id: names there directly.
        # Guard with getattr: _markers is a private attribute with no stability
        # guarantee; if it disappears the strict-markers check gracefully skips
        # id: names rather than crashing.
        known = getattr(pytest.mark, "_markers", None)
        if known is not None:
            for id_val in self._id_map:
                known.add(f"id:{id_val}")

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, session, config, items):
        case_ids_opt = config.getoption("--case-id", default=None)
        to_deselect = []

        for item in items:
            case_id = None
            is_product = any(m.name == "product" for m in item.iter_markers())
            if is_product:
                if _get_id_marker_value(item) is None:
                    item._missing_case_id = f"product test has no @id: tag: {item.nodeid}"
                else:
                    try:
                        case_id = build_case_id(item, self._feat_root, self._id_map)
                    except AmbiguousCaseId as exc:
                        item._missing_case_id = str(exc)
                if case_id is not None:
                    item.user_properties.append(("case_id", case_id))
                    item._case_id = case_id

            # --case-id runs exactly the named cases, so anything else goes. A product
            # test with no @id: stays, so that it still fails the run in setup.
            if (
                case_ids_opt is not None
                and case_id not in case_ids_opt
                and not getattr(item, "_missing_case_id", None)
            ):
                to_deselect.append(item)

        if to_deselect:
            config.hook.pytest_deselected(items=to_deselect)
            for item in to_deselect:
                items.remove(item)

    @pytest.hookimpl
    def pytest_runtest_setup(self, item):
        problem = getattr(item, "_missing_case_id", None)
        if problem:
            pytest.fail(problem, pytrace=False)


def pytest_addoption(parser):
    parser.addoption(
        "--case-id",
        action="append",
        default=None,
        metavar="CASE_ID",
        help=(
            "Run only the named case IDs (repeatable). "
            "Overrides any -m filter, so a named @pending case still runs."
        ),
    )


def pytest_configure(config):
    if config.getoption("--case-id", default=None):
        # Named cases run exactly, including @pending ones. Every other test is
        # deselected by collection, so drop the -m filter (scripts/test.sh always
        # passes -m "not pending", plus any scope and level) so it cannot hide them.
        config.option.markexpr = ""
    plugin = _CasesPlugin(config)
    config.pluginmanager.register(plugin, "pytest_cases_plugin")
