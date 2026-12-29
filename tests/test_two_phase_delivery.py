"""Tests for issue #247: two-phase design->build delivery.

The design phase publishes the approved documentation to main via a design PR
(issue-{N}-docs, no Closes) that merges at the prd-docs-updater:approved gate;
the build phase then opens the code PR (issue-{N}, Closes) from the updated
main. Covers:

  - pipeline.json wires the two-phase chain in the right order,
  - the flow declares both pull requests and each step says which it
    commits to (issue #406 -- naming is declared, never computed),
  - the new scripts exist and delegate/behave correctly,
  - delete-branch.sh cleans up issue-{N}-docs.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))
from pipeline_orchestrator import (
    AgentDef, WorkItem, _push_step_branch, load_pipeline,
)

REPO_ROOT = Path(__file__).parent.parent
PIPELINE_JSON = REPO_ROOT / "pipeline" / "pipeline.json"
SCRIPTS = REPO_ROOT / "scripts"
DELETE_BRANCH_SCRIPT = SCRIPTS / "delete-branch.sh"
MERGE_DOCS_PR_SCRIPT = SCRIPTS / "merge-docs-pr.sh"


def _agents_by_name():
    agents, _ = load_pipeline(PIPELINE_JSON)
    return {a.agent: a for a in agents}


# ---------------------------------------------------------------------------
# pipeline.json two-phase chain
# ---------------------------------------------------------------------------

class TestTwoPhaseChain:
    def test_design_to_build_trigger_order(self):
        """The design->build chain is wired in order via trigger labels."""
        a = _agents_by_name()
        # design phase
        assert a["01_product_docs/create-docs-pr"].trigger["label"] == "prd-writer:complete"
        assert a["01_product_docs/prd-docs-updater"].trigger["label"] == "create-docs-pr:complete"
        assert a["01_product_docs/merge-docs-pr"].trigger["label"] == "prd-docs-updater:complete"
        # build phase
        assert a["01_product_docs/create-pr"].trigger["label"] == "merge-docs-pr:complete"
        assert a["03_execute/feature-to-tests"].trigger["label"] == "create-pr:complete"
        assert a["03_execute/test-writer"].trigger["label"] == "feature-to-tests:complete"
        assert a["03_execute/test-reviewer"].trigger["label"] == "test-writer:complete"
        assert a["03_execute/validate-test-design"].trigger["label"] == "test-reviewer:complete"
        assert a["03_execute/coder"].trigger["label"] == "validate-test-design:complete"

    def test_dependencies_track_the_chain(self):
        a = _agents_by_name()
        assert a["01_product_docs/prd-docs-updater"].dependencies == ["01_product_docs/create-docs-pr"]
        assert a["01_product_docs/merge-docs-pr"].dependencies == ["01_product_docs/prd-docs-updater"]
        assert a["01_product_docs/create-pr"].dependencies == ["01_product_docs/merge-docs-pr"]
        assert a["03_execute/feature-to-tests"].dependencies == ["01_product_docs/create-pr"]
        assert a["03_execute/test-writer"].dependencies == ["03_execute/feature-to-tests"]
        assert a["03_execute/test-reviewer"].dependencies == ["03_execute/test-writer"]
        assert a["03_execute/validate-test-design"].dependencies == ["03_execute/test-reviewer"]
        assert a["03_execute/coder"].dependencies == ["03_execute/validate-test-design"]

    def test_validate_test_design_review_loop_reinvokes_test_writer(self):
        a = _agents_by_name()
        assert a["03_execute/validate-test-design"].review_loop == {
            "re_invoke": "03_execute/test-writer",
            "max_cycles": 2,
        }

    def test_test_reviewer_review_loop_reinvokes_test_writer(self):
        a = _agents_by_name()
        assert a["03_execute/test-reviewer"].review_loop == {
            "re_invoke": "03_execute/test-writer",
            "max_cycles": 2,
        }

    def test_test_writer_parameters_are_parsed(self):
        a = _agents_by_name()
        assert a["03_execute/test-writer"].parameters == {
            "target": "python",
            "generator": "scripts/generate_steps.py",
        }

    def test_new_steps_are_scripts_pointing_at_real_files(self):
        a = _agents_by_name()
        for name, script in (
            ("01_product_docs/create-docs-pr", "create-docs-pr.sh"),
            ("01_product_docs/merge-docs-pr", "merge-docs-pr.sh"),
        ):
            assert a[name].step_type == "script"
            assert a[name].script_path == f"scripts/{script}"
            assert (REPO_ROOT / a[name].script_path).is_file()

    def test_prd_docs_updater_gate_and_self_gates_unchanged(self):
        """The design gate stays on prd-docs-updater:approved with self_gates."""
        upd = _agents_by_name()["01_product_docs/prd-docs-updater"]
        assert upd.human_gate_after is True
        assert upd.human_gate_label == "prd-docs-updater:approved"
        assert upd.self_gates is True


# ---------------------------------------------------------------------------
# Flow naming: the design pull request and the code pull request (issue #406)
#
# The two phases are two pull requests DECLARED by one flow, not a suffix
# computed in code: the step says which of the flow's pull requests it commits
# to, and the flow says what that pull request's branch is called and whether
# it closes the issue.
# ---------------------------------------------------------------------------

class TestFlowNaming:
    def test_flow_declares_both_pull_requests(self):
        upd = _agents_by_name()["01_product_docs/prd-docs-updater"]
        assert upd.flow == "standard-delivery"
        assert upd.flow_naming["branch"] == "issue-{number}"
        prs = {pr["id"]: pr for pr in upd.flow_naming["pull_requests"]}
        assert prs["docs"]["branch"] == "issue-{number}-docs"
        assert prs["docs"]["closes_issue"] is False
        assert prs["code"]["branch"] == "issue-{number}"
        assert prs["code"]["closes_issue"] is True

    def test_design_steps_commit_to_the_docs_pull_request(self):
        a = _agents_by_name()
        for name in (
            "01_product_docs/create-docs-pr",
            "01_product_docs/prd-docs-updater",
            "01_product_docs/merge-docs-pr",
        ):
            assert a[name].commits_to == "docs", name

    def test_build_steps_commit_to_the_code_pull_request(self):
        a = _agents_by_name()
        assert a["01_product_docs/create-pr"].commits_to == "code"
        assert a["03_execute/coder"].commits_to == "code"

    def test_prd_docs_updater_resolves_to_the_design_branch(self):
        from pipeline_orchestrator import WorkItem, step_branch
        wi = WorkItem(number=247, kind="issue", title="t", labels=set(), url="u")
        assert step_branch(_agents_by_name()["01_product_docs/prd-docs-updater"], wi) == "issue-247-docs"

    def test_coder_resolves_to_the_code_branch(self):
        from pipeline_orchestrator import WorkItem, step_branch
        wi = WorkItem(number=247, kind="issue", title="t", labels=set(), url="u")
        assert step_branch(_agents_by_name()["03_execute/coder"], wi) == "issue-247"

    def test_ci_gate_without_commits_to_uses_the_flow_primary_branch(self):
        from pipeline_orchestrator import WorkItem, step_branch
        wi = WorkItem(number=247, kind="issue", title="t", labels=set(), url="u")
        assert step_branch(_agents_by_name()["03_execute/ci-gate"], wi) == "issue-247"

    def test_design_pr_does_not_close_the_issue_and_the_code_pr_does(self):
        from pipeline_orchestrator import step_pr_closes_issue
        a = _agents_by_name()
        assert step_pr_closes_issue(a["01_product_docs/create-docs-pr"]) is False
        assert step_pr_closes_issue(a["01_product_docs/create-pr"]) is True

    def test_steps_are_told_their_branch_and_closing_shape(self):
        import pipeline_orchestrator as orch
        from pipeline_orchestrator import WorkItem
        wi = WorkItem(number=247, kind="issue", title="t", labels=set(), url="u")
        env = orch._flow_context_env(_agents_by_name()["01_product_docs/create-docs-pr"], wi)
        assert env["BRANCH"] == "issue-247-docs"
        assert env["PR_CLOSES_ISSUE"] == "false"
        assert env["AI_AGILE_FLOW"] == "standard-delivery"
        env = orch._flow_context_env(_agents_by_name()["01_product_docs/create-pr"], wi)
        assert env["BRANCH"] == "issue-247"
        assert env["PR_CLOSES_ISSUE"] == "true"

    def test_no_step_declares_a_retired_branch_suffix(self):
        """branch_suffix is superseded by commits_to + the flow's naming."""
        raw = json.loads(PIPELINE_JSON.read_text())
        for flow in raw["flows"].values():
            for step in flow["steps"]:
                assert "branch_suffix" not in step, step["agent"]
        schema = json.loads((REPO_ROOT / "pipeline" / "schemas" / "pipeline.schema.json").read_text())
        assert "branch_suffix" not in schema["definitions"]["step"]["properties"]

    def test_schema_declares_flow_naming(self):
        schema = json.loads((REPO_ROOT / "pipeline" / "schemas" / "pipeline.schema.json").read_text())
        naming = schema["definitions"]["flow"]["properties"]["naming"]
        assert "branch" in naming["properties"]
        assert "pull_requests" in naming["properties"]
        assert "commits_to" in schema["definitions"]["step"]["properties"]["git_ops"]["properties"]


# ---------------------------------------------------------------------------
# create-docs-pr.sh delegates to create-pr.sh under its own identity
# ---------------------------------------------------------------------------

class TestCreateDocsPrWrapper:
    def test_delegates_under_its_own_announcement_identity(self):
        text = (SCRIPTS / "create-docs-pr.sh").read_text()
        assert 'CREATE_PR_AGENT="01_product_docs/create-docs-pr"' in text
        assert "create-pr.sh" in text

    def test_wrapper_no_longer_computes_the_design_branch_itself(self):
        """The branch and the non-closing body come from the flow, not the wrapper."""
        text = (SCRIPTS / "create-docs-pr.sh").read_text()
        assert "BRANCH_SUFFIX" not in text
        assert 'PR_CLOSES_ISSUE="false"' not in text

    def test_create_pr_takes_its_branch_and_closing_shape_from_the_flow(self):
        text = (SCRIPTS / "create-pr.sh").read_text()
        assert 'BRANCH="${BRANCH:?' in text
        assert 'PR_CLOSES_ISSUE="${PR_CLOSES_ISSUE:?' in text
        assert 'PR_BODY="Closes #${ISSUE_NUMBER}"' in text
        assert 'BRANCH="issue-${ISSUE_NUMBER}' not in text


# ---------------------------------------------------------------------------
# merge-docs-pr.sh idempotent no-PR path (subprocess, PATH-mocked gh)
# ---------------------------------------------------------------------------

class TestMergeDocsPrScript:
    def _run(self, tmp_path, issue_number, pr_list_output=""):
        mock_dir = tmp_path / "mocks"
        mock_dir.mkdir()
        mock_gh = mock_dir / "gh"
        # Mock gh: echo the configured pr-list output; succeed for every call.
        mock_gh.write_text(
            "#!/usr/bin/env bash\n"
            f"if [[ \"$1\" == \"pr\" && \"$2\" == \"list\" ]]; then echo '{pr_list_output}'; fi\n"
            "exit 0\n"
        )
        mock_gh.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{mock_dir}:{os.environ.get('PATH', '')}",
            "REPO": "owner/repo",
            "ISSUE_NUMBER": str(issue_number),
            # The design branch is declared by the flow and exported by the
            # orchestrator (issue #406), not derived inside the script.
            "BRANCH": f"issue-{issue_number}-docs",
        }
        env.pop("GITHUB_TOKEN", None)
        env.pop("GH_TOKEN", None)
        env.pop("AI_AGILE_BOT_TOKEN", None)
        result = subprocess.run(
            ["bash", str(MERGE_DOCS_PR_SCRIPT)],
            env=env, capture_output=True, text=True,
        )
        return result.stdout + result.stderr, result.returncode

    def test_no_open_design_pr_is_complete_and_idempotent(self, tmp_path):
        """No open issue-{N}-docs PR (already merged) -> complete, nothing merged."""
        output, rc = self._run(tmp_path, 247, pr_list_output="")
        assert rc == 0
        assert "AI_AGILE_STATUS: complete" in output
        assert "nothing to do" in output.lower()

    def test_rejects_non_integer_issue_number(self, tmp_path):
        output, rc = self._run(tmp_path, "not-a-number")
        assert rc != 0
        assert "not a valid integer" in output.lower()

    def _run_with_pr(self, tmp_path, mergeable="MERGEABLE", merge_exit=0, pr_number="5"):
        """Mock an OPEN design PR; configure its mergeable state and merge exit."""
        mock_dir = tmp_path / "mocks"
        mock_dir.mkdir()
        mock_gh = mock_dir / "gh"
        # Map the old GraphQL mergeable values onto REST mergeable_state.
        mergeable_state = "dirty" if mergeable == "CONFLICTING" else "clean"
        mock_gh.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "$1" == "api" ]]; then\n'
            '  args="$*"\n'
            '  case "$args" in\n'
            # Merge (PUT .../pulls/N/merge): succeed or fail per merge_exit.
            f'    *"--method PUT"*"/merge"*) exit {merge_exit} ;;\n'
            # Best-effort branch ref delete.
            '    *"--method DELETE"*) exit 0 ;;\n'
            # Resolve the open design PR by head branch.
            f'    *"pulls?head="*) echo "{pr_number}" ;;\n'
            # Idempotency check on issue comments.
            '    *"/comments"*) echo "0" ;;\n'
            # Read the PR mergeable_state.
            f'    *"mergeable_state"*) echo "{mergeable_state}" ;;\n'
            "  esac\n"
            "  exit 0\n"
            "fi\n"
            "exit 0\n"
        )
        mock_gh.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{mock_dir}:{os.environ.get('PATH', '')}",
            "REPO": "owner/repo",
            "ISSUE_NUMBER": "247",
            "BRANCH": "issue-247-docs",
            "GITHUB_TOKEN": "x",
        }
        result = subprocess.run(
            ["bash", str(MERGE_DOCS_PR_SCRIPT)],
            env=env, capture_output=True, text=True,
        )
        return result.stdout + result.stderr, result.returncode

    def test_conflicting_design_pr_emits_review_not_merge(self, tmp_path):
        """A design PR conflicting with main must emit review, never force a merge."""
        out, rc = self._run_with_pr(tmp_path, mergeable="CONFLICTING")
        assert rc == 0
        assert "AI_AGILE_STATUS: review" in out
        assert "AI_AGILE_STATUS: complete" not in out
        assert "conflict" in out.lower()

    def test_merge_failure_emits_review(self, tmp_path):
        """A blocked/failed `gh pr merge` must emit review, not silently pass."""
        out, rc = self._run_with_pr(tmp_path, mergeable="MERGEABLE", merge_exit=1)
        assert rc == 0
        assert "AI_AGILE_STATUS: review" in out
        assert "AI_AGILE_STATUS: complete" not in out
        assert "could not be merged" in out.lower()

    def test_clean_design_pr_merges_and_completes(self, tmp_path):
        """A mergeable design PR is merged and the step completes."""
        out, rc = self._run_with_pr(tmp_path, mergeable="MERGEABLE", merge_exit=0)
        assert rc == 0
        assert "AI_AGILE_STATUS: complete" in out
        assert "merged design pr" in out.lower()


# ---------------------------------------------------------------------------
# delete-branch.sh cleans up the design branch issue-{N}-docs
# ---------------------------------------------------------------------------

class TestDeleteDesignBranch:
    def _run(self, tmp_path, branch, gh_exit=0, gh_output=""):
        mock_dir = tmp_path / "mocks"
        mock_dir.mkdir()
        mock_gh = mock_dir / "gh"
        mock_gh.write_text(f"#!/usr/bin/env bash\necho '{gh_output}'\nexit {gh_exit}\n")
        mock_gh.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{mock_dir}:{os.environ.get('PATH', '')}",
            "REPO": "owner/repo",
            "BRANCH": branch,
        }
        result = subprocess.run(
            ["bash", str(DELETE_BRANCH_SCRIPT)],
            env=env, capture_output=True, text=True,
        )
        return result.stdout + result.stderr, result.returncode

    def test_design_branch_is_deleted(self, tmp_path):
        """issue-{N}-docs matches the delete pattern and is removed."""
        output, rc = self._run(tmp_path, "issue-247-docs", gh_exit=0)
        assert rc == 0
        assert "AI_AGILE_STATUS: complete" in output
        assert "skipping" not in output.lower()

    def test_unrelated_docs_branch_is_skipped(self, tmp_path):
        """A branch that merely ends in -docs but is not issue-{N}-docs is skipped."""
        output, rc = self._run(tmp_path, "feature-docs")
        assert rc == 0
        assert "skipping" in output.lower()


# ---------------------------------------------------------------------------
# A committing step pushes to the branch its own flow declares (issue #273)
# ---------------------------------------------------------------------------


class TestCommitAfterUsesTheFlowsBranch:
    """_push_step_branch moves the branch the step's flow declares, so design
    commits land on issue-{N}-docs and code commits on issue-{N} -- the same
    two destinations as before, now declared rather than computed."""

    @staticmethod
    def _one_clean_commit(args, **kwargs):
        """A worktree holding exactly one commit, nothing uncommitted, and no
        file added at the repository root."""
        sub = args[1]
        out = {"rev-list": "1", "status": "", "diff": ""}.get(sub, "")
        return MagicMock(returncode=0, stdout=out, stderr="")

    def _pushed_refspec(self, name):
        agent = _agents_by_name()[name]
        work_item = WorkItem(
            number=247, kind="issue", title="t", labels=set(), url="u",
        )
        with patch(
            "pipeline_orchestrator.subprocess.run",
            side_effect=self._one_clean_commit,
        ) as run:
            result = _push_step_branch(agent, work_item, cwd="/tmp/wt")
        assert result is None, result
        pushes = [c for c in run.call_args_list if c.args[0][:2] == ["git", "push"]]
        assert len(pushes) == 1, run.call_args_list
        assert pushes[0].kwargs["cwd"] == "/tmp/wt"
        return pushes[0].args[0]

    def test_design_step_commits_to_the_design_branch(self):
        assert self._pushed_refspec("01_product_docs/prd-docs-updater") == [
            "git", "push", "origin", "HEAD:issue-247-docs",
        ]

    def test_code_step_commits_to_the_code_branch(self):
        assert self._pushed_refspec("03_execute/coder") == [
            "git", "push", "origin", "HEAD:issue-247",
        ]

    def test_commit_after_fails_loud_without_a_declared_branch(self):
        """A committing step whose flow declares no branch is a broken
        declaration, not a run against a guessed name (STD-ARCH-014)."""
        agent = AgentDef(
            agent="03_execute/coder", phase="03_execute", objects=["issue"],
            trigger={}, dependencies=[], human_gate_after=False,
            human_gate_label=None, description="t", commit_after=True,
            flow="nameless-flow",
        )
        work_item = WorkItem(number=247, kind="issue", title="t", labels=set(), url="u")
        with patch("pipeline_orchestrator.subprocess.run") as run:
            result = _push_step_branch(agent, work_item, cwd="/tmp/wt")
        assert result is not None and "no naming.branch" in result
        run.assert_not_called()


# ---------------------------------------------------------------------------
# Sub-issue base-branch resolution (issue #638)
# Scenarios R1, R2, R3 from the acceptance criteria.
# ---------------------------------------------------------------------------

class TestSubIssueBaseBranch:
    """flow_base_branch() routes sub-issues to their parent's own issue
    branch and leaves standalone issues on the repository default branch."""

    def _coder_def(self):
        return _agents_by_name()["03_execute/coder"]

    def test_sub_issue_base_is_parent_issue_branch(self):
        """R1: issue #50 with parent-issue:42 -> base = issue-42."""
        import pipeline_orchestrator as po
        wi = WorkItem(number=50, kind="issue", title="t",
                      labels={"parent-issue:42"}, url="u")
        assert po.flow_base_branch(self._coder_def(), wi) == "issue-42"

    def test_sub_issue_flow_context_env_sets_base_branch(self):
        """R1: BASE_BRANCH env var is set to the parent's issue branch."""
        import pipeline_orchestrator as po
        wi = WorkItem(number=50, kind="issue", title="t",
                      labels={"parent-issue:42"}, url="u")
        env = po._flow_context_env(self._coder_def(), wi)
        assert env.get("BASE_BRANCH") == "issue-42"
        assert env["BRANCH"] == "issue-50"

    def test_standalone_issue_base_is_none(self):
        """R2: issue with no parent-issue label -> flow_base_branch returns None."""
        import pipeline_orchestrator as po
        wi = WorkItem(number=10, kind="issue", title="t", labels=set(), url="u")
        assert po.flow_base_branch(self._coder_def(), wi) is None

    def test_standalone_issue_flow_context_env_omits_base_branch(self):
        """R2: BASE_BRANCH is not set for standalone issues."""
        import pipeline_orchestrator as po
        wi = WorkItem(number=10, kind="issue", title="t", labels=set(), url="u")
        env = po._flow_context_env(self._coder_def(), wi)
        assert "BASE_BRANCH" not in env

    def test_grandchild_uses_one_hop_parent_only(self):
        """R3: issue #200 with parent-issue:100 -> base = issue-100 (not issue-42)."""
        import pipeline_orchestrator as po
        wi = WorkItem(number=200, kind="issue", title="t",
                      labels={"parent-issue:100"}, url="u")
        assert po.flow_base_branch(self._coder_def(), wi) == "issue-100"


def test_test_writer_instructions_stage_explicit_paths_only():
    """The agent's own steps never tell it to run `git add -A`, which its rules forbid."""
    import re
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-writer.md"
    ).read_text()
    stage_commands = re.findall(r"`?git add [^`\n]*", text)
    offenders = [c for c in stage_commands if re.search(r"git add (-A|\.)(\s|`|$)", c)
                 and "never use" not in text[max(0, text.find(c) - 60): text.find(c)]]
    assert offenders == [], offenders


def test_test_writer_states_its_write_boundary_and_pdd_gate_return():
    """The agent says where it may write and where a missing decision goes."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-writer.md"
    ).read_text()
    assert "Write only to the product test paths" in text
    assert "Never write to product code" in text
    assert "the work to the PDD gate" in " ".join(text.split())


def test_test_writer_commit_snippets_skip_an_empty_index():
    """Each commit snippet is guarded so a no-op generator run does not fail the commit."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-writer.md"
    ).read_text()
    commits = [ln for ln in text.splitlines() if "git commit -m" in ln]
    assert all("git diff --cached --quiet ||" in ln for ln in commits), commits


def test_test_writer_blocks_on_an_unexplained_check_failure():
    """A --check failure that is not a missing flag blocks with the error text."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-writer.md"
    ).read_text().split())
    assert "failed for a reason other than a missing flag" in text
    assert "includes `CHECK_ERR`" in text
    assert "Do not stage or commit anything to recover" in text


def test_test_writer_stages_only_existing_target_directories_and_keeps_check_output():
    """support/ is staged with fixtures when present, and --check output is not discarded."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-writer.md"
    ).read_text()
    assert "for d in fixtures support; do" in text
    assert "for d in steps fixtures support; do" in text
    assert '--check 2>&1)"' in text
    assert "2>&1 >/dev/null" not in text


def test_test_reviewer_lists_changed_executor_files_when_scoping():
    """Step 1 shows how to find changed executor files, not only code_backed entries."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-reviewer.md"
    ).read_text()
    assert 'pulls/$PR_NUMBER/files' in text
    assert "executor|support" in text
    assert "inconclusive" in text


def test_test_reviewer_does_not_depend_on_undeclared_parameters():
    """The step declares no parameters, so its prompt must not read parameters.TARGET."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "test-reviewer.md"
    ).read_text()
    assert "parameters.TARGET" not in text


def test_merge_conflict_prompt_handles_mixed_generated_and_product_conflicts():
    """Generated-file conflicts alone complete; mixed with product code they go to review."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "merge-conflict.md"
    ).read_text().split())
    assert "regenerate-steps" in text
    assert "see the branching rules below" in text
    assert "both** generated step definition files and product code files" in text
    assert "need no hand resolution" in text


def test_regenerate_steps_runs_the_generator_under_a_restricted_environment():
    """The script gives the generator only PATH, not the ambient environment (STD-SEC-022)."""
    from pathlib import Path

    text = (Path(__file__).parent.parent / "scripts" / "regenerate-steps.sh").read_text()
    assert text.count('env -i PATH="${PATH}" python3 -I') == 2


def test_regenerate_steps_handles_a_missing_generated_directory():
    """A repository with no generated directory completes instead of failing on git add."""
    from pathlib import Path

    text = (Path(__file__).parent.parent / "scripts" / "regenerate-steps.sh").read_text()
    guard = text.index('if [[ ! -d "${GENERATED_DIR}" ]]')
    assert guard < text.index('git -C "$REPO_ROOT" add "${GENERATED_DIR}"')


def test_regenerate_steps_reports_blocked_when_git_fails():
    """A failing git add or git commit is a named blocked outcome, not a silent exit."""
    from pathlib import Path

    text = (Path(__file__).parent.parent / "scripts" / "regenerate-steps.sh").read_text()
    assert "git add failed" in text
    assert "git commit failed" in text
    assert text.count("AI_AGILE_STATUS: blocked") >= 3


def test_regenerate_steps_commit_is_limited_to_the_generated_directory():
    """The commit carries a pathspec, so a previously staged file cannot ride along."""
    from pathlib import Path

    text = (Path(__file__).parent.parent / "scripts" / "regenerate-steps.sh").read_text()
    assert '-- "${GENERATED_DIR}" 2>&1' in text


def test_coder_reports_a_disputed_test_as_a_blocked_outcome():
    """Until the orchestrator can route a new outcome, a disputed test is `blocked`."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "coder.md"
    ).read_text()
    assert '"outcome": "test disputed"' not in text
    assert '"outcome": "blocked"' in text
    assert "message starts with `test disputed:`" in " ".join(text.split())


def test_prd_docs_updater_writes_into_the_capability_folder_and_blocks_without_a_label():
    """The feature file goes under docs/features/<capability>/ and a missing label blocks."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs"
        / "prd-docs-updater.md"
    ).read_text().split())
    assert "docs/features/{capability}/{feature}.feature" in text
    assert "{capability}/{slug}.feature" not in text
    assert "docs/features/{slug}.feature" not in text
    assert "names the missing `capability:` label" in text


def test_prd_writer_blocks_a_design_with_no_falsifiable_then_clause():
    """prd-writer has a design-level block, not only the validator-based one."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs" / "prd-writer.md"
    ).read_text().split())
    assert "Block when the design is untestable" in text
    assert "no falsifiable Then-clause can be derived" in text


def test_pr_reviewer_cites_the_blocking_tests_classes_by_standard_id():
    """The 06 s5.4 finding classes are in the prompt and cite real STD IDs."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
    ).read_text().split())
    assert "Blocking tests findings" in text
    assert "Pending case not delivered** (`STD-PROC-035`)" in text
    assert "Protected path modified by coder** (`STD-TEST-017`)" in text
    assert "cite `06 s5.4` in `standard`" not in text


def test_prd_writer_validator_call_names_a_feature_file():
    """validate_catalogue.py needs a feature file, so the prompt writes the draft to scratch."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs" / "prd-writer.md"
    ).read_text()
    assert "validate_catalogue.py --root" in text
    assert "draft.feature" in text


def test_pr_reviewer_says_how_to_scope_pending_cases_to_the_issue():
    """The pending-case finding names how to tell this issue's scenarios from others."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
    ).read_text().split())
    assert "artefact that `03_execute/feature-to-tests` posts on the issue" in text
    assert "prd-docs-updater commits" not in text


def test_prd_docs_updater_keeps_its_tagging_merge_and_revalidation_contract():
    """The pending tag, the catalogue merge and the re-validation are all in the prompt."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs"
        / "prd-docs-updater.md"
    ).read_text().split())
    assert "Tag added or changed scenarios `@pending`" in text
    assert "Merge catalogue entries" in text
    assert 'python3 pipeline/validate_catalogue.py "docs/features/$CAPABILITY/$FEATURE.feature"' in text
    assert "{feature-slug}" not in text


def test_prd_writer_shows_a_scenario_outline_with_a_row_column():
    """The format block includes an Examples table with a `row` column."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs" / "prd-writer.md"
    ).read_text()
    assert "Scenario Outline: {short imperative name}" in text
    assert "| row " in text


def test_prd_writer_reads_the_capability_label_before_validating():
    """The validator draft goes under the issue's real capability, not only `draft`."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / ".claude" / "agents" / "01_product_docs" / "prd-writer.md"
    ).read_text()
    assert 'select(startswith("capability:"))' in text
    assert 'CAP="${CAP:-draft}"' in text
    assert 'CAP="${CAPABILITY:-draft}"' not in text


def test_adr_005_no_longer_excuses_the_standards_that_step_3_9_removed():
    """Step 3.9 (#899) removed the interim exceptions for STD-PROC-035, STD-TEST-016 and STD-TEST-017."""
    import json
    from pathlib import Path

    adrs = json.loads((Path(__file__).parent.parent / "adrs" / "adrs.json").read_text())
    entries = adrs if isinstance(adrs, list) else adrs.get("adrs", [])
    adr = next(a for a in entries if a.get("id") == "ADR-005")
    for std in ("STD-PROC-035", "STD-TEST-016", "STD-TEST-017"):
        assert std not in adr["authorises_exception_to"], std


def test_pr_reviewer_tests_section_handles_a_missing_artefact_and_adr_exceptions():
    """No silent no-op without the artefact, and ADR exceptions downgrade a class."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
    ).read_text().split())
    assert "pending cases could not be scoped" in text
    assert "downgrades that class to Informational" in text
    assert "ADR-005 currently" not in text
    assert "read `adrs/adrs.json` for the current list" in text


def test_pr_reviewer_omits_the_standard_field_when_a_class_has_no_std_id():
    """The blocking-tests section follows the schema guidance: omit, do not leave empty."""
    from pathlib import Path

    text = " ".join((
        Path(__file__).parent.parent / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
    ).read_text().split())
    assert "omit the `standard` field" in text
    assert "leave `standard` empty" not in text


def test_prd_docs_updater_description_names_the_capability_label_requirement():
    """Issue authors see in the step description that a capability: label is mandatory."""
    import json
    from pathlib import Path

    data = json.loads((Path(__file__).parent.parent / "pipeline" / "pipeline.json").read_text())
    found = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("agent") == "01_product_docs/prd-docs-updater":
                found.append(o["description"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    assert found and all("capability: label" in d for d in found)


def test_req_3_7_feature_file_matches_the_blocked_test_disputed_contract():
    """The design scenario states the same outcome the coder prompt implements."""
    from pathlib import Path

    text = (
        Path(__file__).parent.parent / "docs" / "features"
        / "agent-contract-updates-prd-writer-prd-docs-updater-coder-pr-reviewer-req-3-7.md"
    ).read_text()
    assert 'outcome: "test disputed"' not in text
    assert "message starting `test disputed:`" in text
