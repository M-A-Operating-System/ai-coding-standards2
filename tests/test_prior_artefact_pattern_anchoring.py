"""Conformance tests for issue #803: prior-artefact detection patterns must be anchored.

Traces docs/features/audit-prior-artefact-search-patterns-in-prd-writer-prd-docs-updater-
issue-cleanup-branch-cleanup-and-the-orchestrator.md. Covers:

  Scenario: Prior-artefact search pattern ignores comments that embed the artefact
            marker as a substring
  Scenario: Legitimate prior artefact comments are still detected after the pattern change
"""
import re
import sys
import os
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

REPO_ROOT = Path(__file__).parent.parent
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"

AGENT_FILES = [
    (AGENTS_DIR / "01_product_docs" / "prd-writer.md", "01_product_docs/prd-writer"),
    (AGENTS_DIR / "01_product_docs" / "prd-docs-updater.md", "01_product_docs/prd-docs-updater"),
    (AGENTS_DIR / "00_ondemand" / "issue-cleanup.md", "00_ondemand/issue-cleanup"),
    (AGENTS_DIR / "00_ondemand" / "branch-cleanup.md", "00_ondemand/branch-cleanup"),
]

ORCHESTRATOR_PY = REPO_ROOT / "pipeline" / "pipeline_orchestrator.py"


def _step0_text(path: Path) -> str:
    text = path.read_text()
    match = re.search(
        r"(?:## Step 0|## Step 1 -- Determine propose vs\. execute mode|Check whether you already posted)[^\n]*\n(.*?)(?=\n---|\n## Step 1 --|\n## Step 2|\Z)",
        text,
        re.DOTALL,
    )
    if match:
        return match.group(1)
    return text


# ---------------------------------------------------------------------------
# Static: prior-artefact jq filters must use test("^<!-- ...) not contains(
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("agent_file,agent_name", AGENT_FILES, ids=lambda p: p.stem if hasattr(p, "stem") else p)
class TestAgentPriorArtefactPatternAnchored:
    """Scenario: Prior-artefact search pattern ignores comments that embed
    the artefact marker as a substring -- verified by checking the jq filter
    in each agent uses a regex anchored to the start of the body."""

    def test_uses_anchored_test_not_contains(self, agent_file, agent_name):
        text = agent_file.read_text()
        agent_slug = agent_name.split("/")[-1]
        contains_pattern = f'contains("ai-agile/artefact/v1 by {agent_name}")'
        anchored_pattern = f'test("^<!-- ai-agile/artefact/v1 by {agent_name}")'
        assert contains_pattern not in text, (
            f"{agent_file.name} still uses contains() for prior-artefact detection "
            f"of {agent_name!r} -- replace with the anchored test() pattern"
        )
        assert anchored_pattern in text, (
            f"{agent_file.name} does not use the anchored test() pattern for "
            f"prior-artefact detection of {agent_name!r}"
        )

    def test_does_not_match_embedded_marker(self, agent_file, agent_name):
        text = agent_file.read_text()
        embedded_body = (
            f'The command contains(\\"ai-agile/artefact/v1 by {agent_name}\\") was run here.'
        )
        anchored_pattern = f'test("^<!-- ai-agile/artefact/v1 by {agent_name}")'
        import re as _re
        regex = _re.compile(r'test\("(\^[^"]+)"\)')
        for m in regex.finditer(text):
            if f"ai-agile/artefact/v1 by {agent_name}" in m.group(1):
                anchor_re = m.group(1)
                assert not _re.search(anchor_re, embedded_body), (
                    f"Anchored pattern {anchor_re!r} still matches a comment "
                    f"that only embeds the marker as a substring"
                )
                assert _re.search(anchor_re, f"<!-- ai-agile/artefact/v1 by {agent_name} -->"), (
                    f"Anchored pattern {anchor_re!r} does not match a legitimate artefact comment"
                )
                return
        pytest.fail(
            f"{agent_file.name}: could not find anchored test() pattern for {agent_name!r}"
        )


# ---------------------------------------------------------------------------
# Static: orchestrator _prior_rerun must use startswith, not substring `in`
# ---------------------------------------------------------------------------

class TestOrchestratorPriorRerunAnchored:
    """Scenario: Prior-artefact search pattern ignores comments that embed
    the artefact marker as a substring -- verified in the orchestrator's
    _prior_rerun detection."""

    def test_prior_marker_includes_html_comment_prefix(self):
        text = ORCHESTRATOR_PY.read_text()
        assert '_prior_marker = f"<!-- ai-agile/artefact/v1 by' in text, (
            "pipeline_orchestrator.py _prior_marker must include the HTML comment "
            "prefix so startswith() anchors to the start of the body"
        )

    def test_uses_startswith_not_substring_in(self):
        text = ORCHESTRATOR_PY.read_text()
        assert "_prior_marker in b" not in text, (
            "pipeline_orchestrator.py _prior_rerun still uses substring 'in' check "
            "-- must use b.startswith(_prior_marker) to anchor to body start"
        )
        assert "b.startswith(_prior_marker)" in text, (
            "pipeline_orchestrator.py _prior_rerun must use b.startswith(_prior_marker)"
        )


# ---------------------------------------------------------------------------
# Behavioral: Python startswith logic used by the orchestrator
# ---------------------------------------------------------------------------

class TestPriorRerunDetectionBehavior:
    """Behavioral proof that the orchestrator's detection logic satisfies both
    acceptance scenarios from the feature doc."""

    AGENT = "01_product_docs/prd-writer"
    MARKER = f"<!-- ai-agile/artefact/v1 by {AGENT}"

    def _detect(self, bodies):
        return any(b.startswith(self.MARKER) for b in bodies)

    def test_does_not_detect_embedded_marker(self):
        """Scenario R1: a comment embedding the marker as a substring is not detected."""
        embedded = (
            "<!-- ai-agile/metrics/v1 -->\n"
            "The command `contains(\"ai-agile/artefact/v1 by 01_product_docs/prd-writer\")` "
            "was logged here verbatim."
        )
        assert not self._detect([embedded]), (
            "A comment that embeds the artefact marker as a substring must not be "
            "treated as a prior artefact"
        )

    def test_detects_legitimate_artefact(self):
        """Scenario R4: a comment whose body begins with the HTML marker is detected."""
        artefact = (
            "<!-- ai-agile/artefact/v1 by 01_product_docs/prd-writer -->\n\n"
            "## PRD content here"
        )
        assert self._detect([artefact]), (
            "A comment whose body begins with the HTML artefact marker must be "
            "detected as a prior artefact"
        )

    def test_empty_list_returns_false(self):
        assert not self._detect([]), "No comments must yield no prior artefact"

    def test_mixed_list_detects_only_anchored(self):
        embedded = "metrics comment mentioning ai-agile/artefact/v1 by 01_product_docs/prd-writer"
        artefact = "<!-- ai-agile/artefact/v1 by 01_product_docs/prd-writer -->\n\nContent"
        assert not self._detect([embedded]), "Embedded-only list must not detect"
        assert self._detect([embedded, artefact]), "List with real artefact must detect"
