"""Tests for pipeline/review_outcome.py (issue #512 Part 2, issue #841, issue #842).

Gherkin scenarios traced (issue #512, issue #841, issue #842):
  - Code-computed verdict overrides the model
  - Low-confidence non-critical finding does not block
  - Critical finding always blocks
  - ADR exception is verified, not trusted
  - Human blocker with no findings
  - 15-cell (severity, effort) disposition grid
  - Missing effort fails closed to FIX
  - Unrecognised effort fails closed to FIX
  - Legacy finding with category field does not error
  - Legacy finding missing severity does not error
  - Low/Informational + simple effort produces REQUEST CHANGES
  - Low/Informational + medium effort is flagged for human review
  - Low/Informational + complex effort is deferred to follow-up issue
"""
import json
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))

from review_outcome import (
    APPROVE,
    REQUEST_CHANGES,
    adr_exception_index,
    build_deferred_findings_issue,
    derive_review_verdict,
    find_duplicate_finding_ids,
    finding_blocks,
    finding_disposition,
    improvement_disposition,
    render_review_comment,
    sort_findings,
)


def _finding(**overrides):
    base = {
        "id": "RV-001",
        "title": "example finding",
        "type": "correctness",
        "severity": "Medium",
        "effort": "simple",
        "confidence": 0.9,
        "path": "foo.py",
        "line": 10,
        "evidence": "...",
        "fix": "...",
    }
    base.update(overrides)
    return base


_OVERRIDABLE_STD = {"STD-ARCH-035": {"adr_overridable": True}}


class TestAdrExceptionIndex:
    def test_builds_index_from_authorises_exception_to(self):
        records = [
            {"id": "ADR-002", "status": "accepted", "authorises_exception_to": ["STD-ARCH-035"]},
            {"id": "ADR-001", "status": "accepted", "rationale": "plain decision, no exception"},
        ]
        index = adr_exception_index(records, _OVERRIDABLE_STD)
        assert index == {"ADR-002": {"STD-ARCH-035"}}

    def test_plain_decision_record_contributes_nothing(self):
        records = [{"id": "ADR-001"}]
        assert adr_exception_index(records, _OVERRIDABLE_STD) == {}

    def test_non_accepted_status_contributes_nothing(self):
        """A deprecated, superseded, or merely-proposed ADR cannot still be
        waiving a standard."""
        for status in ("proposed", "deprecated", "superseded", None):
            records = [{"id": "ADR-002", "status": status,
                        "authorises_exception_to": ["STD-ARCH-035"]}]
            assert adr_exception_index(records, _OVERRIDABLE_STD) == {}, f"status={status!r} must not grant an exception"

    def test_accepted_status_contributes_normally(self):
        records = [{"id": "ADR-002", "status": "accepted",
                    "authorises_exception_to": ["STD-ARCH-035"]}]
        assert adr_exception_index(records, _OVERRIDABLE_STD) == {"ADR-002": {"STD-ARCH-035"}}

    def test_standard_marked_non_overridable_contributes_nothing(self):
        """docs/product/standards/14-standards.md: "adr_overridable: false --
        always blocks; no exception is possible" -- an ADR cannot waive a
        standard that says it can never be waived, no matter what its own
        authorises_exception_to claims."""
        records = [{"id": "ADR-002", "status": "accepted",
                    "authorises_exception_to": ["STD-SEC-013"]}]
        standards_by_id = {"STD-SEC-013": {"adr_overridable": False}}
        assert adr_exception_index(records, standards_by_id) == {}

    def test_standard_missing_from_standards_by_id_contributes_nothing(self):
        """A standard the loader couldn't find (stale id, removed standard)
        is treated as non-overridable, not as silently exempt."""
        records = [{"id": "ADR-002", "status": "accepted",
                    "authorises_exception_to": ["STD-ARCH-035"]}]
        assert adr_exception_index(records, {}) == {}


class TestFindingBlocks:
    # -- 15-cell grid: FIX cells (finding_blocks returns True) --

    def test_cell_critical_simple_is_fix(self):
        """Gherkin: 15-cell grid -- Critical / simple."""
        f = _finding(severity="Critical", effort="simple", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_critical_medium_is_fix(self):
        """Gherkin: 15-cell grid -- Critical / medium."""
        f = _finding(severity="Critical", effort="medium", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_critical_complex_is_fix(self):
        """Gherkin: 15-cell grid -- Critical / complex."""
        f = _finding(severity="Critical", effort="complex", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_high_simple_is_fix(self):
        """Gherkin: 15-cell grid -- High / simple."""
        f = _finding(severity="High", effort="simple", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_high_medium_is_fix(self):
        """Gherkin: 15-cell grid -- High / medium."""
        f = _finding(severity="High", effort="medium", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_high_complex_is_fix(self):
        """Gherkin: 15-cell grid -- High / complex."""
        f = _finding(severity="High", effort="complex", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_medium_simple_is_fix(self):
        """Gherkin: 15-cell grid -- Medium / simple."""
        f = _finding(severity="Medium", effort="simple", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_medium_medium_is_fix(self):
        """Gherkin: 15-cell grid -- Medium / medium."""
        f = _finding(severity="Medium", effort="medium", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_medium_complex_is_accept(self):
        """Gherkin: 15-cell grid -- Medium / complex (ACCEPT: follow-up issue)."""
        f = _finding(severity="Medium", effort="complex", confidence=1.0)
        assert finding_blocks(f, {}) is False

    def test_cell_low_simple_is_fix(self):
        """Gherkin: Low or Informational finding with simple effort produces
        REQUEST CHANGES."""
        f = _finding(severity="Low", effort="simple", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_low_medium_is_accept(self):
        """Gherkin: Low or Informational finding with medium effort is
        flagged for human review."""
        f = _finding(severity="Low", effort="medium", confidence=1.0)
        assert finding_blocks(f, {}) is False

    def test_cell_low_complex_is_accept(self):
        """Gherkin: Low or Informational finding with complex effort is
        routed to follow-up issue."""
        f = _finding(severity="Low", effort="complex", confidence=1.0)
        assert finding_blocks(f, {}) is False

    def test_cell_informational_simple_is_fix(self):
        """Gherkin: Low or Informational finding with simple effort produces
        REQUEST CHANGES."""
        f = _finding(severity="Informational", effort="simple", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_cell_informational_medium_is_accept(self):
        """Gherkin: Low or Informational finding with medium effort is
        flagged for human review."""
        f = _finding(severity="Informational", effort="medium", confidence=1.0)
        assert finding_blocks(f, {}) is False

    def test_cell_informational_complex_is_accept(self):
        """Gherkin: Low or Informational finding with complex effort is
        routed to follow-up issue."""
        f = _finding(severity="Informational", effort="complex", confidence=1.0)
        assert finding_blocks(f, {}) is False

    # -- Missing effort fails closed --

    def test_missing_effort_fails_closed_to_fix(self):
        """Gherkin: Finding without effort field defaults to FIX disposition."""
        f = _finding(severity="Low", confidence=1.0)
        del f["effort"]
        assert finding_blocks(f, {}) is True

    # -- Unrecognised effort fails closed (issue #842, R6) --

    def test_unrecognised_effort_fails_closed_to_fix(self):
        """Gherkin (issue #842): a Low finding whose effort is not simple,
        medium, or complex blocks, the same as a missing effort."""
        f = _finding(severity="Low", effort="urgent", confidence=1.0)
        assert finding_blocks(f, {}) is True

    def test_unrecognised_effort_on_accept_cell_severity_still_blocks(self):
        """An unrecognised effort on a severity that would normally have an
        ACCEPT cell (Medium+complex) still fails closed."""
        f = _finding(severity="Medium", effort="unknown", confidence=1.0)
        assert finding_blocks(f, {}) is True

    # -- Legacy-shaped findings do not error (issue #842, R5) --

    def test_legacy_finding_with_category_field_does_not_error(self):
        """Gherkin (issue #842): a finding that carries the old 'category'
        field (from pre-grid schema) is accepted without raising."""
        f = _finding(severity="High", effort="simple", confidence=1.0)
        f["category"] = "defect"
        assert finding_blocks(f, {}) is True

    def test_legacy_finding_missing_severity_does_not_error(self):
        """Gherkin (issue #842): a finding with effort but no severity does
        not raise; the unknown (None, effort) pair falls through to False."""
        f = _finding(effort="simple", confidence=1.0)
        del f["severity"]
        result = finding_blocks(f, {})
        assert isinstance(result, bool)

    # -- Override rules --

    def test_critical_always_blocks_regardless_of_confidence(self):
        """Gherkin: Critical finding always blocks."""
        f = _finding(severity="Critical", effort="simple", confidence=0.3)
        assert finding_blocks(f, {}) is True

    def test_low_confidence_non_critical_does_not_block(self):
        """Gherkin: Low-confidence non-critical finding does not block."""
        f = _finding(severity="Medium", effort="simple", confidence=0.5)
        assert finding_blocks(f, {}) is False

    def test_high_confidence_non_critical_blocks(self):
        f = _finding(severity="Medium", effort="simple", confidence=0.9)
        assert finding_blocks(f, {}) is True

    def test_adr_exception_verified_against_index_is_non_blocking(self):
        """Gherkin: ADR exception is verified, not trusted (grant present)."""
        f = _finding(severity="High", effort="simple", confidence=1.0,
                     type="standard", standard="STD-ARCH-035", adr="ADR-002")
        index = {"ADR-002": {"STD-ARCH-035"}}
        assert finding_blocks(f, index) is False

    def test_adr_not_covering_this_standard_still_blocks(self):
        """Gherkin: ADR exception is verified, not trusted (grant absent)."""
        f = _finding(severity="High", effort="simple", confidence=1.0,
                     type="standard", standard="STD-SEC-022", adr="ADR-002")
        index = {"ADR-002": {"STD-ARCH-035"}}
        assert finding_blocks(f, index) is True

    def test_citing_an_unknown_adr_still_blocks(self):
        f = _finding(severity="High", effort="simple", confidence=1.0,
                     type="standard", standard="STD-ARCH-035", adr="ADR-999")
        assert finding_blocks(f, {}) is True

    def test_adr_exception_overrides_fix_cell(self):
        """Gherkin: ADR exception overrides FIX disposition."""
        f = _finding(severity="Critical", effort="simple", confidence=1.0,
                     type="standard", standard="STD-ARCH-035", adr="ADR-002")
        index = {"ADR-002": {"STD-ARCH-035"}}
        assert finding_blocks(f, index) is False


class TestFindingDisposition:
    def test_low_medium_maps_to_ask_human(self):
        """Gherkin: Low finding with medium effort is flagged for human review."""
        f = _finding(severity="Low", effort="medium")
        assert finding_disposition(f) == "ask-human"

    def test_informational_medium_maps_to_ask_human(self):
        """Gherkin: Informational finding with medium effort is flagged for
        human review."""
        f = _finding(severity="Informational", effort="medium")
        assert finding_disposition(f) == "ask-human"

    def test_low_complex_maps_to_defer(self):
        """Gherkin: Low finding with complex effort is routed to follow-up
        issue."""
        f = _finding(severity="Low", effort="complex")
        assert finding_disposition(f) == "defer"

    def test_informational_complex_maps_to_defer(self):
        """Gherkin: Informational finding with complex effort is routed to
        follow-up issue."""
        f = _finding(severity="Informational", effort="complex")
        assert finding_disposition(f) == "defer"

    def test_medium_complex_maps_to_defer(self):
        f = _finding(severity="Medium", effort="complex")
        assert finding_disposition(f) == "defer"

    def test_fix_cell_has_no_disposition(self):
        """FIX cells are handled by finding_blocks; they return None from
        finding_disposition."""
        f = _finding(severity="Medium", effort="simple")
        assert finding_disposition(f) is None

    def test_missing_effort_returns_none(self):
        f = _finding(severity="Low")
        del f["effort"]
        assert finding_disposition(f) is None

    def test_unrecognised_effort_returns_none(self):
        f = _finding(severity="Low", effort="urgent")
        assert finding_disposition(f) is None

    def test_improvement_disposition_is_alias(self):
        """improvement_disposition is a backward-compatible alias."""
        f = _finding(severity="Low", effort="medium")
        assert improvement_disposition(f) == finding_disposition(f)


class TestBuildDeferredFindingsIssue:
    def test_no_deferred_findings_returns_empty_dict(self):
        findings = [
            _finding(id="RV-001", severity="Critical", effort="simple"),
            _finding(id="RV-002", severity="Low", effort="simple"),
        ]
        assert build_deferred_findings_issue(findings, 42) == {}

    def test_bundles_every_deferred_finding_into_one_issue(self):
        f1 = _finding(id="RV-001", title="first", severity="Low", effort="complex")
        f2 = _finding(id="RV-002", title="second", severity="Informational", effort="complex")
        request = build_deferred_findings_issue([f1, f2], 42)
        assert request["title"]
        assert "RV-001" in request["body"] and "RV-002" in request["body"]
        assert "first" in request["body"] and "second" in request["body"]

    def test_excludes_non_deferred_findings(self):
        f1 = _finding(id="RV-001", severity="Low", effort="complex")
        f2 = _finding(id="RV-002", severity="Low", effort="medium")
        f3 = _finding(id="RV-003", severity="Critical", effort="simple")
        request = build_deferred_findings_issue([f1, f2, f3], 42)
        assert "RV-001" in request["body"]
        assert "RV-002" not in request["body"]
        assert "RV-003" not in request["body"]

    def test_bundles_medium_impact_complex_effort_finding(self):
        f = _finding(id="RV-004", title="medium impact", severity="Medium", effort="complex")
        request = build_deferred_findings_issue([f], 42)
        assert "RV-004" in request["body"]
        assert "medium impact" in request["body"]

    def test_title_includes_pr_number(self):
        f = _finding(severity="Low", effort="complex")
        request = build_deferred_findings_issue([f], 42)
        assert "42" in request["title"]

    def test_labels_include_tech_debt_classification(self):
        f = _finding(severity="Low", effort="complex")
        request = build_deferred_findings_issue([f], 42)
        assert "classification: tech-debt" in request["labels"]


class TestDeriveReviewVerdict:
    def test_no_findings_no_human_blockers_approves(self):
        assert derive_review_verdict([], [], []) == APPROVE

    def test_human_blocker_with_no_findings_requests_changes(self):
        """Gherkin: Human blocker with no findings."""
        assert derive_review_verdict([], ["@alice"], []) == REQUEST_CHANGES

    def test_any_blocking_finding_requests_changes(self):
        f = _finding(severity="Critical", effort="simple", confidence=1.0)
        assert derive_review_verdict([f], [], []) == REQUEST_CHANGES

    def test_low_medium_accept_cell_approves(self):
        """Low+medium is an ACCEPT cell -- does not block."""
        f = _finding(severity="Low", effort="medium", confidence=1.0)
        assert derive_review_verdict([f], [], []) == APPROVE

    def test_low_simple_fix_cell_requests_changes(self):
        """Gherkin: Low or Informational finding with simple effort produces
        REQUEST CHANGES."""
        f = _finding(severity="Low", effort="simple", confidence=1.0)
        assert derive_review_verdict([f], [], []) == REQUEST_CHANGES

    def test_informational_simple_fix_cell_requests_changes(self):
        """Gherkin: Low or Informational finding with simple effort produces
        REQUEST CHANGES."""
        f = _finding(severity="Informational", effort="simple", confidence=1.0)
        assert derive_review_verdict([f], [], []) == REQUEST_CHANGES

    def test_accept_cells_all_approve(self):
        """Informational+medium, Informational+complex, Low+complex, Medium+complex
        are all ACCEPT cells and produce APPROVE on their own."""
        cases = [
            _finding(id="RV-001", severity="Informational", effort="medium"),
            _finding(id="RV-002", severity="Informational", effort="complex"),
            _finding(id="RV-003", severity="Low", effort="medium"),
            _finding(id="RV-004", severity="Low", effort="complex"),
            _finding(id="RV-005", severity="Medium", effort="complex"),
        ]
        assert derive_review_verdict(cases, [], []) == APPROVE

    def test_verified_adr_exception_for_overridable_standard_approves(self):
        f = _finding(severity="High", effort="simple", confidence=1.0,
                     type="standard", standard="STD-ARCH-035", adr="ADR-002")
        records = [{"id": "ADR-002", "status": "accepted",
                    "authorises_exception_to": ["STD-ARCH-035"]}]
        assert derive_review_verdict([f], [], records, _OVERRIDABLE_STD) == APPROVE

    def test_adr_exception_for_non_overridable_standard_still_blocks(self):
        """An ADR cannot waive a standard marked adr_overridable: false, even
        if its own authorises_exception_to lists it -- the standard's own
        flag is checked, never trusted from the ADR's claim alone."""
        f = _finding(severity="High", effort="simple", confidence=1.0,
                     type="standard", standard="STD-SEC-013", adr="ADR-002")
        records = [{"id": "ADR-002", "status": "accepted",
                    "authorises_exception_to": ["STD-SEC-013"]}]
        standards_by_id = {"STD-SEC-013": {"adr_overridable": False}}
        assert derive_review_verdict([f], [], records, standards_by_id) == REQUEST_CHANGES

    def test_only_non_blocking_findings_approves(self):
        f = _finding(severity="Medium", effort="simple", confidence=0.5)
        assert derive_review_verdict([f], [], []) == APPROVE

    def test_model_outcome_is_never_consulted(self):
        """The model's own outcome/verdict fields play no part in this
        computation -- derive_review_verdict takes no such argument."""
        import inspect
        params = inspect.signature(derive_review_verdict).parameters
        assert "outcome" not in params and "verdict" not in params

    def test_legacy_finding_missing_severity_does_not_error_in_verdict(self):
        """Gherkin (issue #842): derive_review_verdict does not raise when
        a finding has effort but no severity."""
        f = _finding(effort="simple", confidence=1.0)
        del f["severity"]
        result = derive_review_verdict([f], [], [])
        assert result in (APPROVE, REQUEST_CHANGES)


class TestFindDuplicateFindingIds:
    def test_no_duplicates_returns_empty(self):
        findings = [_finding(id="RV-001"), _finding(id="RV-002")]
        assert find_duplicate_finding_ids(findings) == []

    def test_duplicate_id_detected(self):
        findings = [_finding(id="RV-001"), _finding(id="RV-001")]
        assert find_duplicate_finding_ids(findings) == ["RV-001"]

    def test_findings_missing_id_are_ignored(self):
        findings = [{"title": "no id"}, {"title": "also no id"}]
        assert find_duplicate_finding_ids(findings) == []


class TestSortFindings:
    def test_sorts_critical_first(self):
        findings = [
            _finding(id="RV-001", severity="Low"),
            _finding(id="RV-002", severity="Critical"),
            _finding(id="RV-003", severity="Medium"),
        ]
        ordered = sort_findings(findings)
        assert [f["id"] for f in ordered] == ["RV-002", "RV-003", "RV-001"]

    def test_stable_within_same_severity(self):
        findings = [
            _finding(id="RV-001", severity="High"),
            _finding(id="RV-002", severity="High"),
        ]
        ordered = sort_findings(findings)
        assert [f["id"] for f in ordered] == ["RV-001", "RV-002"]

    def test_informational_sorts_after_low(self):
        findings = [
            _finding(id="RV-001", severity="Informational"),
            _finding(id="RV-002", severity="Low"),
        ]
        ordered = sort_findings(findings)
        assert [f["id"] for f in ordered] == ["RV-002", "RV-001"]


class TestRenderReviewComment:
    def test_includes_verdict_line(self):
        body = render_review_comment(APPROVE, "abc123", [], [])
        assert "**Verdict: APPROVE**" in body

    def test_includes_reviewed_sha(self):
        body = render_review_comment(APPROVE, "abc123", [], [])
        assert "abc123" in body

    def test_includes_fenced_json_block_with_head_sha_and_findings(self):
        f = _finding(id="RV-001")
        body = render_review_comment(REQUEST_CHANGES, "deadbeef", [f], [])
        assert "```json" in body
        start = body.index("```json") + len("```json")
        end = body.index("```", start)
        payload = json.loads(body[start:end])
        assert payload["head_sha"] == "deadbeef"
        assert payload["findings"][0]["id"] == "RV-001"

    def test_no_findings_says_so(self):
        body = render_review_comment(APPROVE, "abc123", [], [])
        assert "No findings." in body

    def test_human_blockers_are_named_even_with_no_findings(self):
        """A REQUEST CHANGES verdict driven purely by an unresolved human
        review must not read as unexplained -- the old HR-001 finding this
        replaces named the blocking reviewer; the render must too."""
        blockers = [{"user": {"login": "alice", "type": "User"}, "state": "CHANGES_REQUESTED"}]
        body = render_review_comment(REQUEST_CHANGES, "abc123", [], [], human_blockers=blockers)
        assert "@alice" in body
        assert "REQUEST_CHANGES" in body or "REQUEST CHANGES" in body

    def test_no_human_blockers_line_when_none_present(self):
        body = render_review_comment(APPROVE, "abc123", [], [], human_blockers=[])
        assert "Unresolved human" not in body

    def test_rerun_flag_headers_as_rerun(self):
        body = render_review_comment(APPROVE, "abc123", [], [], prior_rerun=True)
        assert "(Re-run)" in body

    def test_json_block_findings_carry_blocking_field(self):
        """Issue #512, Scenario: Coder reads the rendered findings -- coder.md
        must not re-derive severity/confidence/ADR rules itself; the rendered
        JSON already says which findings block."""
        blocking_finding = _finding(id="RV-001", severity="Critical", effort="simple", confidence=1.0)
        non_blocking_finding = _finding(id="RV-002", severity="Medium", effort="simple", confidence=0.5)
        body = render_review_comment(
            REQUEST_CHANGES, "deadbeef", [blocking_finding, non_blocking_finding], [],
        )
        start = body.index("```json") + len("```json")
        end = body.index("```", start)
        payload = json.loads(body[start:end])
        by_id = {f["id"]: f["blocking"] for f in payload["findings"]}
        assert by_id["RV-001"] is True
        assert by_id["RV-002"] is False

    def test_ask_human_finding_is_tagged_distinctly(self):
        """Low+medium (ask-human) must read differently from non-blocking."""
        f = _finding(id="RV-001", severity="Low", effort="medium")
        body = render_review_comment(APPROVE, "abc123", [f], [])
        assert "FLAGGED FOR HUMAN DECISION" in body
        assert "[non-blocking]" not in body

    def test_deferred_finding_is_tagged_distinctly(self):
        f = _finding(id="RV-001", severity="Low", effort="complex")
        body = render_review_comment(APPROVE, "abc123", [f], [])
        assert "DEFERRED" in body
        assert "[non-blocking]" not in body

    def test_low_simple_fix_finding_is_tagged_blocking(self):
        """Gherkin: Low or Informational + simple effort produces REQUEST
        CHANGES -- rendered as BLOCKING."""
        f = _finding(id="RV-001", severity="Low", effort="simple", confidence=1.0)
        body = render_review_comment(REQUEST_CHANGES, "abc123", [f], [])
        assert "BLOCKING" in body

    def test_informational_simple_fix_finding_is_tagged_blocking(self):
        f = _finding(id="RV-001", severity="Informational", effort="simple", confidence=1.0)
        body = render_review_comment(REQUEST_CHANGES, "abc123", [f], [])
        assert "BLOCKING" in body

    def test_non_blocking_fix_cell_with_low_confidence_tagged_non_blocking(self):
        """A FIX cell that is non-blocking due to low confidence (confidence
        gate) is tagged non-blocking, not by a disposition."""
        f = _finding(id="RV-001", severity="Medium", effort="simple", confidence=0.5)
        body = render_review_comment(APPROVE, "abc123", [f], [])
        assert "[non-blocking]" in body

    def test_finding_heading_shows_severity_and_effort_scores(self):
        """Prompts and rendering show both scores (severity and effort)."""
        f = _finding(id="RV-001", severity="Low", effort="medium")
        body = render_review_comment(APPROVE, "abc123", [f], [])
        assert "Low" in body
        assert "medium" in body
        assert "[Low / medium effort]" in body
