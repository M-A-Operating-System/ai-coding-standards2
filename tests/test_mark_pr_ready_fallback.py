"""Marking a PR ready must work in restricted sessions too (issue #821).

`gh pr ready` is GraphQL-only and fails where GraphQL is refused (Claude Code on
the web), which left design and code PRs as drafts and blocked `merge-docs-pr`.
The scripts now fall back to the REST route
`POST /repos/{owner}/{repo}/pulls/{n}/ccr/ready_for_review`, still fail loudly if
both fail, and `merge-docs-pr` re-checks the draft state before it merges.

The `gh` CLI is replaced by a fake that records every call and keeps the PR's
draft state in a file, so each scenario runs the real scripts end to end.
"""
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
MARK = REPO_ROOT / "scripts" / "mark-pr-ready.sh"
MERGE_DOCS = REPO_ROOT / "scripts" / "merge-docs-pr.sh"

# A fake `gh`. Behaviour is set by files in $FAKE_DIR so a script that clears the
# environment still sees it: pr_ready_rc, rest_rc (exit codes) and draft (state).
FAKE_GH = r'''#!/usr/bin/env bash
d="${FAKE_DIR:?}"
echo "$*" >> "$d/calls.log"
set_ready() { echo false > "$d/draft"; }
args="$*"
case "$args" in
  "pr ready "*)
    rc=$(cat "$d/pr_ready_rc"); [ "$rc" = 0 ] && set_ready; exit "$rc" ;;
  "api -X POST repos/"*"/ccr/ready_for_review")
    rc=$(cat "$d/rest_rc"); [ "$rc" = 0 ] && { set_ready; echo '{"draft":false}'; }; exit "$rc" ;;
  "api repos/"*"/pulls/"*" --jq .draft")
    cat "$d/draft"; exit 0 ;;
  "api repos/"*"/pulls/"*" --jq .mergeable_state")
    echo clean; exit 0 ;;
  "api repos/"*"/pulls?head="*)
    echo 7; exit 0 ;;
  "api --method PUT repos/"*"/merge"*)
    echo MERGE >> "$d/events.log"; echo '{}'; exit 0 ;;
  "api --method POST repos/"*"/issues/"*"/comments"*)
    echo COMMENT >> "$d/events.log"; exit 0 ;;
  "api --method DELETE "*)
    exit 0 ;;
  "api repos/"*"/issues/"*"/comments --paginate"*)
    exit 0 ;;
esac
echo "UNHANDLED: $args" >> "$d/calls.log"
exit 1
'''


@pytest.fixture
def sandbox(tmp_path):
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)

    def configure(pr_ready_rc=1, rest_rc=0, draft="true"):
        (fake_dir / "pr_ready_rc").write_text(str(pr_ready_rc))
        (fake_dir / "rest_rc").write_text(str(rest_rc))
        (fake_dir / "draft").write_text(draft)

    def run(script, extra_env=None):
        env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "FAKE_DIR": str(fake_dir),
            "REPO": "o/r",
            "GH_TOKEN": "x",
            "GITHUB_TOKEN": "x",
        }
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, cwd=tmp_path
        )

    def calls():
        log = fake_dir / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def events():
        log = fake_dir / "events.log"
        return log.read_text().splitlines() if log.exists() else []

    configure()
    return type("Sandbox", (), {
        "configure": staticmethod(configure), "run": staticmethod(run),
        "calls": staticmethod(calls), "events": staticmethod(events),
    })


def _rest_calls(calls):
    return [c for c in calls if "/ccr/ready_for_review" in c]


# --------------------------------------------------------------------------
# mark-pr-ready.sh
# --------------------------------------------------------------------------

def test_mark_ready_uses_gh_pr_ready_when_it_works(sandbox):
    sandbox.configure(pr_ready_rc=0, draft="true")
    result = sandbox.run(MARK, {"PR_NUMBER": "7"})
    assert result.returncode == 0, result.stderr
    assert _rest_calls(sandbox.calls()) == [], "no fallback when gh pr ready works"


def test_mark_ready_falls_back_to_rest_when_gh_pr_ready_fails(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=0, draft="true")
    result = sandbox.run(MARK, {"PR_NUMBER": "7"})
    assert result.returncode == 0, result.stderr
    assert len(_rest_calls(sandbox.calls())) == 1
    assert "trying the REST route" in result.stderr


def test_mark_ready_fails_loudly_when_both_routes_fail(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=1, draft="true")
    result = sandbox.run(MARK, {"PR_NUMBER": "7"})
    assert result.returncode != 0
    assert "REST route also failed" in result.stderr
    assert "could not mark PR #7 ready" in result.stderr


def test_mark_ready_skips_a_pr_that_is_already_ready(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=1, draft="false")
    result = sandbox.run(MARK, {"PR_NUMBER": "7"})
    assert result.returncode == 0
    assert not [c for c in sandbox.calls() if c.startswith("pr ready")]
    assert _rest_calls(sandbox.calls()) == []


# --------------------------------------------------------------------------
# merge-docs-pr.sh
# --------------------------------------------------------------------------

MERGE_ENV = {"ISSUE_NUMBER": "9", "BRANCH": "issue-9-docs"}


def test_merge_docs_marks_ready_through_rest_then_merges(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=0, draft="true")
    result = sandbox.run(MERGE_DOCS, MERGE_ENV)
    assert result.returncode == 0, result.stderr
    assert len(_rest_calls(sandbox.calls())) == 1
    assert "MERGE" in sandbox.events()
    assert result.stdout.strip().splitlines()[-1] == "AI_AGILE_STATUS: complete"


def test_merge_docs_does_not_merge_a_pr_that_is_still_a_draft(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=1, draft="true")
    result = sandbox.run(MERGE_DOCS, MERGE_ENV)
    assert "MERGE" not in sandbox.events(), "must not attempt the merge on a draft"
    assert "still a draft" in result.stderr
    last = result.stdout.strip().splitlines()[-1]
    assert last.startswith("AI_AGILE_STATUS: review")
    assert "still a draft" in last
    assert "COMMENT" in sandbox.events(), "the cause is explained on the issue"


def test_merge_docs_merges_when_the_pr_was_already_ready(sandbox):
    sandbox.configure(pr_ready_rc=1, rest_rc=1, draft="false")
    result = sandbox.run(MERGE_DOCS, MERGE_ENV)
    assert "MERGE" in sandbox.events()
    assert result.stdout.strip().splitlines()[-1] == "AI_AGILE_STATUS: complete"


# --------------------------------------------------------------------------
# the wording that was wrong
# --------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "scripts/mark-pr-ready.sh",
    "scripts/merge-docs-pr.sh",
    ".claude/commands/maos-run.md",
])
def test_no_file_claims_there_is_no_rest_route(path):
    text = (REPO_ROOT / path).read_text()
    assert "no REST equivalent" not in text
    assert "update_pull_request" not in text, "the assist must not need an MCP tool"


def test_maos_run_documents_the_rest_route():
    text = (REPO_ROOT / ".claude" / "commands" / "maos-run.md").read_text()
    assert "ccr/ready_for_review" in text
