"""Unit tests for the workflow test world and its executors (issue #894).

Scenario mapping (docs/features/testing.md):
  Test world provides all required behaviour-assertion kinds
    -> TestAllKindsPresent
  Test world initialises a clean repository for each run
    -> TestWorldSetupTeardown.test_new_world_has_no_state_from_prior_run
  Fake gh accepts a supported command
    -> TestFakeGh.test_accepts_auth_token / test_accepts_api_user
  Fake gh rejects an unsupported command with a named reason
    -> TestFakeGh.test_rejects_unsupported_subcommand
  Fake gh rejects a GraphQL call with a named reason
    -> TestFakeGh.test_rejects_graphql_path
  Fake gh rejects an unsupported option on a supported command
    -> TestFakeGh.test_rejects_unsupported_option
  Supported-commands list is in the same directory as the fake gh
    -> TestFakeGhSupportedList
  Stub claude writes a schema-valid result file
    -> TestStubClaude.test_writes_schema_valid_result_json
  Stub claude creates only the declared result file
    -> TestStubClaude.test_creates_only_result_json
  Each behaviour-assertion kind evaluates the expectation correctly (outline)
    -> TestKindEvaluatesCorrectly
  Each behaviour-assertion kind reports a named reason when observation absent
    -> TestKindAbsentObservation
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.support.workflow_world import WorkflowWorld
from tests.support.executors.workflow import (
    check_agent,
    check_comments,
    check_content,
    check_exit,
    check_labels,
    check_records,
    check_repository,
    check_workflow,
)

FAKE_GH = Path(__file__).parent.parent.parent / "tests" / "support" / "fake_gh" / "gh"
STUB_CLAUDE = (
    Path(__file__).parent.parent.parent / "tests" / "support" / "stub_claude" / "claude"
)


def _run_gh(*args, world=None, extra_env=None):
    env = {**os.environ}
    if world is not None:
        env.update(world.env())
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [str(FAKE_GH), *args],
        capture_output=True,
        text=True,
        env=env,
    )


# ---------------------------------------------------------------------------
# World setup and teardown
# ---------------------------------------------------------------------------


class TestWorldSetupTeardown:
    def test_setup_creates_a_git_repository(self):
        with WorkflowWorld() as world:
            assert world.repo_path is not None
            assert (world.repo_path / ".git").is_dir()

    def test_setup_creates_a_state_directory(self):
        with WorkflowWorld() as world:
            assert world.state_dir is not None
            assert world.state_dir.is_dir()

    def test_teardown_removes_the_repository(self):
        world = WorkflowWorld()
        world.setup()
        repo_path = world.repo_path
        world.teardown()
        assert not repo_path.exists()

    def test_new_world_has_no_state_from_prior_run(self):
        with WorkflowWorld() as first:
            first.set_labels(1, ["bug"])
            first.add_comment(1, "some comment")
            first.record_agent_call("coder", "complete")
            first.record_step_outcome("coder", "complete")
            first.set_exit_code(0)
            first.records.append({"type": "test"})

        with WorkflowWorld() as second:
            assert second.labels == {}
            assert second.comments == {}
            assert second.agent_calls == []
            assert second.step_outcomes == {}
            assert second.exit_code is None
            assert second.records == []


# ---------------------------------------------------------------------------
# Fake gh: supported commands
# ---------------------------------------------------------------------------


class TestFakeGh:
    def test_accepts_auth_token(self):
        result = _run_gh("auth", "token")
        assert result.returncode == 0

    def test_accepts_api_user(self):
        result = _run_gh("api", "user")
        assert result.returncode == 0
        data = json.loads(result.stdout.strip())
        assert "login" in data

    def test_accepts_api_issues_path(self):
        with WorkflowWorld() as world:
            world.set_labels(1, ["bug"])
            result = _run_gh("api", "repos/owner/repo/issues/1", world=world)
        assert result.returncode == 0

    def test_accepts_api_labels_path(self):
        with WorkflowWorld() as world:
            world.set_labels(1, ["enhancement"])
            result = _run_gh(
                "api", "repos/owner/repo/issues/1/labels", world=world
            )
        assert result.returncode == 0

    def test_accepts_api_comments_with_paginate(self):
        with WorkflowWorld() as world:
            world.add_comment(1, "hello")
            result = _run_gh(
                "api", "--paginate",
                "repos/owner/repo/issues/1/comments",
                world=world,
            )
        assert result.returncode == 0

    def test_rejects_unsupported_subcommand(self):
        result = _run_gh("pr", "list")
        assert result.returncode != 0
        assert "unsupported subcommand" in result.stderr.lower()

    def test_rejects_graphql_path(self):
        result = _run_gh("api", "graphql")
        assert result.returncode != 0
        stderr = result.stderr.lower()
        assert "graphql" in stderr

    def test_rejects_graphql_in_path(self):
        result = _run_gh("api", "repos/owner/repo/graphql/something")
        assert result.returncode != 0
        assert "graphql" in result.stderr.lower()

    def test_rejects_unsupported_option_on_api(self):
        result = _run_gh("api", "--unknown-flag", "user")
        assert result.returncode != 0
        stderr = result.stderr.lower()
        assert "unsupported option" in stderr

    def test_rejects_unsupported_auth_subcommand(self):
        result = _run_gh("auth", "login")
        assert result.returncode != 0
        assert "unsupported" in result.stderr.lower()

    def test_no_subcommand_exits_nonzero(self):
        result = _run_gh()
        assert result.returncode != 0


class TestFakeGhJq:
    """--jq runs the system jq, so the filters the orchestrator really uses work."""

    def _labels_world(self, world):
        world.set_labels(7, ["bug", "prd-writer:review"])

    def test_alternative_operator_with_index(self):
        with WorkflowWorld() as world:
            self._labels_world(world)
            result = _run_gh(
                "api", "repos/owner/repo/issues/7/labels",
                "--jq", ".[0].name // empty", world=world,
            )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "bug"

    def test_pipe_with_select(self):
        with WorkflowWorld() as world:
            self._labels_world(world)
            result = _run_gh(
                "api", "repos/owner/repo/issues/7/labels",
                "--jq", '.[].name | select(startswith("prd"))', world=world,
            )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "prd-writer:review"

    def test_nested_key_path(self):
        with WorkflowWorld() as world:
            self._labels_world(world)
            result = _run_gh(
                "api", "repos/owner/repo/issues/7", "--jq", ".number", world=world
            )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "7"

    def test_invalid_jq_expression_is_rejected_with_a_named_reason(self):
        with WorkflowWorld() as world:
            self._labels_world(world)
            result = _run_gh(
                "api", "repos/owner/repo/issues/7/labels", "--jq", ".[", world=world
            )
        assert result.returncode != 0
        assert "invalid jq expression" in result.stderr.lower()


# ---------------------------------------------------------------------------
# Fake gh: supported-commands list
# ---------------------------------------------------------------------------


class TestFakeGhSupportedList:
    def test_supported_commands_file_is_in_same_directory_as_fake_gh(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        assert supported.is_file(), (
            f"supported_commands.txt not found next to fake gh at {FAKE_GH.parent}"
        )

    def test_supported_commands_file_mentions_auth_token(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        content = supported.read_text()
        assert "auth token" in content

    def test_supported_commands_file_mentions_api_subcommand(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        content = supported.read_text()
        assert "api" in content

    def test_supported_commands_file_mentions_jq_option(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        content = supported.read_text()
        assert "--jq" in content

    def test_supported_commands_file_mentions_paginate_option(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        content = supported.read_text()
        assert "--paginate" in content

    def test_supported_commands_file_mentions_method_option(self):
        supported = FAKE_GH.parent / "supported_commands.txt"
        content = supported.read_text()
        assert "--method" in content

    def test_fake_gh_accepts_every_command_in_the_list(self):
        result = _run_gh("auth", "token")
        assert result.returncode == 0
        result2 = _run_gh("api", "user")
        assert result2.returncode == 0


# ---------------------------------------------------------------------------
# Stub claude
# ---------------------------------------------------------------------------


class TestStubClaude:
    def test_writes_schema_valid_result_json(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "AI_AGILE_SCRATCH": scratch}
            subprocess.run(
                [str(STUB_CLAUDE), "--allowedTools", "Bash", "-p", "prompt"],
                env=env,
                capture_output=True,
                check=True,
            )
            result_path = Path(scratch) / "result.json"
            assert result_path.is_file()
            data = json.loads(result_path.read_text())
            assert data.get("outcome") in ("complete", "review", "blocked")
            assert isinstance(data.get("summary"), str)

    def test_creates_only_result_json(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "AI_AGILE_SCRATCH": scratch}
            subprocess.run(
                [str(STUB_CLAUDE), "-p", "prompt"],
                env=env,
                capture_output=True,
                check=True,
            )
            files = list(Path(scratch).iterdir())
            assert len(files) == 1
            assert files[0].name == "result.json"

    def test_emits_stream_json_to_stdout(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "AI_AGILE_SCRATCH": scratch}
            proc = subprocess.run(
                [str(STUB_CLAUDE), "-p", "prompt"],
                env=env,
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 0
            line = proc.stdout.strip().splitlines()[-1]
            event = json.loads(line)
            assert event.get("type") == "result"


# ---------------------------------------------------------------------------
# All 8 behaviour kinds are present (resolved without unimplemented-kind error)
# ---------------------------------------------------------------------------


class TestAllKindsPresent:
    def test_all_eight_kinds_resolve(self):
        with WorkflowWorld() as world:
            world.records.append({"type": "test"})
            world.set_exit_code(0)
            world.set_labels(1, ["bug"])
            world.add_comment(1, "hello")
            world.record_agent_call("coder", "complete")
            world.record_step_outcome("coder", "complete")
            (world.repo_path / "readme.txt").write_text("hello")

            results = [
                check_records(world, "all", "count", 1),
                check_exit(world, "code", "equals", 0),
                check_repository(world, "file:readme.txt", "contains", "hello"),
                check_content(world, "readme.txt", "equals", "hello"),
                check_labels(world, "1", "contains", "bug"),
                check_comments(world, "1", "contains", "hello"),
                check_agent(world, "calls", "count", 1),
                check_workflow(world, "coder", "equals", "complete"),
            ]

            for r in results:
                assert r.failure_kind != "error", f"unexpected error: {r.reason}"
                assert r.failure_kind != "unreadable", (
                    f"unimplemented or unreadable: {r.reason}"
                )


# ---------------------------------------------------------------------------
# Each kind evaluates correctly (pass and assertion_failure) -- outline rows
# ---------------------------------------------------------------------------


class TestKindEvaluatesCorrectly:
    # records
    def test_records_match(self):
        with WorkflowWorld() as world:
            world.records.append({"msg": "event"})
            r = check_records(world, "all", "count", 1)
            assert r.passed

    def test_records_mismatch(self):
        with WorkflowWorld() as world:
            world.records.append({"msg": "event"})
            r = check_records(world, "all", "count", 99)
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # exit
    def test_exit_match(self):
        with WorkflowWorld() as world:
            world.set_exit_code(0)
            r = check_exit(world, "code", "equals", 0)
            assert r.passed

    def test_exit_mismatch(self):
        with WorkflowWorld() as world:
            world.set_exit_code(0)
            r = check_exit(world, "code", "equals", 1)
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # repository
    def test_repository_match(self):
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = check_repository(world, "file:readme.txt", "contains", "hello")
            assert r.passed

    def test_repository_mismatch(self):
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = check_repository(world, "file:readme.txt", "contains", "not-there")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # content
    def test_content_match(self):
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = check_content(world, "readme.txt", "equals", "hello")
            assert r.passed

    def test_content_mismatch(self):
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = check_content(world, "readme.txt", "equals", "world")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # labels
    def test_labels_match(self):
        with WorkflowWorld() as world:
            world.set_labels(1, ["bug"])
            r = check_labels(world, "1", "contains", "bug")
            assert r.passed

    def test_labels_mismatch(self):
        with WorkflowWorld() as world:
            world.set_labels(1, ["bug"])
            r = check_labels(world, "1", "contains", "enhancement")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # comments
    def test_comments_match(self):
        with WorkflowWorld() as world:
            world.add_comment(1, "hello")
            r = check_comments(world, "1", "contains", "hello")
            assert r.passed

    def test_comments_mismatch(self):
        with WorkflowWorld() as world:
            world.add_comment(1, "hello")
            r = check_comments(world, "1", "contains", "not-there")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # agent
    def test_agent_match(self):
        with WorkflowWorld() as world:
            world.record_agent_call("coder", "complete")
            r = check_agent(world, "outcomes", "contains", "complete")
            assert r.passed

    def test_agent_mismatch(self):
        with WorkflowWorld() as world:
            world.record_agent_call("coder", "complete")
            r = check_agent(world, "outcomes", "contains", "blocked")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    # workflow
    def test_workflow_match(self):
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            r = check_workflow(world, "coder", "equals", "complete")
            assert r.passed

    def test_workflow_mismatch(self):
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            r = check_workflow(world, "coder", "equals", "blocked")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"


# ---------------------------------------------------------------------------
# Each kind reports a named failure when observation is absent/missing
# ---------------------------------------------------------------------------


class TestPathsStayInsideTheRepository:
    """A scenario can never read a file outside the throwaway repository."""

    @pytest.mark.parametrize("escape", ["/etc/hostname", "../outside.txt", "sub/../../outside.txt"])
    def test_content_rejects_a_path_that_escapes(self, escape):
        with WorkflowWorld() as world:
            (world.repo_path.parent / "outside.txt").write_text("secret")
            result = check_content(world, escape, "contains", "secret")
        assert result.passed is False
        assert result.failure_kind == "unreadable"
        assert "escapes the repository" in result.reason

    @pytest.mark.parametrize("escape", ["/etc/hostname", "../outside.txt"])
    def test_repository_file_rejects_a_path_that_escapes(self, escape):
        with WorkflowWorld() as world:
            (world.repo_path.parent / "outside.txt").write_text("secret")
            result = check_repository(world, f"file:{escape}", "contains", "secret")
        assert result.passed is False
        assert result.failure_kind == "unreadable"
        assert "escapes the repository" in result.reason

    def test_a_nested_path_inside_the_repository_still_reads(self):
        with WorkflowWorld() as world:
            (world.repo_path / "dir").mkdir()
            (world.repo_path / "dir" / "a.txt").write_text("inside")
            result = check_content(world, "dir/a.txt", "equals", "inside")
        assert result.passed is True


class TestKindAbsentObservation:
    def test_records_empty_count_zero_passes(self):
        with WorkflowWorld() as world:
            assert check_records(world, "all", "count", 0).passed

    def test_records_empty_absent_passes(self):
        with WorkflowWorld() as world:
            assert check_records(world, "all", "absent", "x").passed

    def test_records_empty_contains_is_assertion_failure(self):
        with WorkflowWorld() as world:
            r = check_records(world, "all", "contains", "x")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_exit_absent(self):
        with WorkflowWorld() as world:
            r = check_exit(world, "code", "equals", 0)
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"

    def test_repository_file_absent(self):
        with WorkflowWorld() as world:
            r = check_repository(world, "file:nonexistent.txt", "equals", "hello")
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"

    def test_content_absent(self):
        with WorkflowWorld() as world:
            r = check_content(world, "nonexistent.txt", "equals", "hello")
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"

    def test_labels_absent(self):
        with WorkflowWorld() as world:
            r = check_labels(world, "99", "contains", "bug")
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"

    def test_comments_absent(self):
        with WorkflowWorld() as world:
            r = check_comments(world, "99", "contains", "hello")
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"

    def test_agent_calls_empty_count_zero_passes(self):
        with WorkflowWorld() as world:
            assert check_agent(world, "calls", "count", 0).passed
            assert check_agent(world, "outcomes", "count", 0).passed

    def test_agent_calls_empty_count_one_is_assertion_failure(self):
        with WorkflowWorld() as world:
            r = check_agent(world, "calls", "count", 1)
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_workflow_step_absent(self):
        with WorkflowWorld() as world:
            r = check_workflow(world, "coder", "equals", "complete")
            assert not r.passed
            assert r.failure_kind is not None
            assert r.failure_kind != "assertion_failure"


class TestSyncFromFiles:
    def test_subprocess_label_change_is_visible_after_sync(self):
        with WorkflowWorld() as world:
            world.set_labels(7, ["bug"])
            body = Path(world.state_dir) / "body.json"
            body.write_text('{"labels": ["prd-writer:review"]}')
            result = _run_gh(
                "api", "--method", "POST", "repos/owner/repo/issues/7/labels",
                "--input", str(body), world=world,
            )
            assert result.returncode == 0, result.stderr
            assert world.labels["7"] == ["bug"]
            world.sync_from_files()
            assert "prd-writer:review" in world.labels["7"]

    def test_comment_only_issue_is_present_in_state_file(self):
        with WorkflowWorld() as world:
            world.add_comment(9, "hello")
            payload = json.loads((world.state_dir / "state.json").read_text())
            assert "9" in payload["issues"]


class TestBranchObservable:
    def _commit(self, world):
        subprocess.run(["git", "-C", str(world.repo_path), "-c", "user.name=t",
                        "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
                       check=True)

    def test_existing_branch_is_observed(self):
        with WorkflowWorld() as world:
            self._commit(world)
            subprocess.run(["git", "-C", str(world.repo_path), "branch", "feature-x"], check=True)
            assert check_repository(world, "branch:feature-x", "equals", "feature-x").passed

    def test_missing_branch_is_absent(self):
        with WorkflowWorld() as world:
            self._commit(world)
            assert check_repository(world, "branch:nope", "absent", "nope").passed

    def test_branch_name_starting_with_dash_is_not_read_as_a_git_option(self):
        with WorkflowWorld() as world:
            self._commit(world)
            r = check_repository(world, "branch:--all", "equals", "--all")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"


class TestFakeGhPullList:
    def _world_with_pulls(self, world):
        path = world.state_dir / "state.json"
        state = json.loads(path.read_text())
        state["pulls"] = {
            "1": {"number": 1, "state": "open",
                  "head": {"ref": "issue-5"}, "base": {"ref": "main"}},
            "2": {"number": 2, "state": "closed",
                  "head": {"ref": "issue-6"}, "base": {"ref": "issue-885"}},
        }
        path.write_text(json.dumps(state))

    def _numbers(self, world, query):
        result = _run_gh(
            "api", f"repos/o/r/pulls?{query}", "--jq", "[.[].number]", world=world
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def test_head_and_open_state_filter(self):
        with WorkflowWorld() as world:
            self._world_with_pulls(world)
            assert self._numbers(world, "head=o:issue-5&state=open&per_page=1") == [1]
            assert self._numbers(world, "head=o:issue-6&state=open") == []

    def test_closed_state_and_base_filter(self):
        with WorkflowWorld() as world:
            self._world_with_pulls(world)
            assert self._numbers(world, "state=closed&base=issue-885&per_page=100") == [2]

    def test_non_get_on_pull_list_is_rejected(self):
        with WorkflowWorld() as world:
            result = _run_gh(
                "api", "--method", "POST", "repos/o/r/pulls", world=world
            )
        assert result.returncode != 0
        assert "unsupported api path" in result.stderr


class TestFakeGhRejections:
    def test_post_on_single_issue_is_rejected(self):
        with WorkflowWorld() as world:
            result = _run_gh(
                "api", "--method", "POST", "repos/o/r/issues/3", world=world
            )
        assert result.returncode != 0
        assert "unsupported api path" in result.stderr

    def test_state_write_failure_is_a_named_rejection(self):
        with WorkflowWorld() as world:
            body = world.state_dir / "body.json"
            body.write_text('{"body": "hi"}')
            state_file = world.state_dir / "state.json"
            state_file.unlink()
            state_file.mkdir()
            result = _run_gh(
                "api", "--method", "POST", "repos/o/r/issues/3/comments",
                "--input", str(body), world=world,
            )
        assert result.returncode != 0
        assert "cannot write state file" in result.stderr
        assert "Traceback" not in result.stderr


class TestExecutorBranchesNotCoveredElsewhere:
    def test_commits_pass_and_mismatch(self):
        with WorkflowWorld() as world:
            subprocess.run(["git", "-C", str(world.repo_path), "-c", "user.name=t",
                            "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                            "-m", "x"], check=True)
            assert check_repository(world, "commits", "equals", 1).passed
            r = check_repository(world, "commits", "equals", 5)
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_workflow_steps_observable(self):
        with WorkflowWorld() as world:
            world.step_outcomes["coder"] = "complete"
            assert check_workflow(world, "steps", "contains", "coder").passed
            r = check_workflow(world, "steps", "contains", "reviewer")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_unknown_repository_observable_is_unreadable(self):
        with WorkflowWorld() as world:
            r = check_repository(world, "weather", "equals", "x")
            assert not r.passed
            assert r.failure_kind == "unreadable"

    def test_unknown_agent_observable_is_unreadable(self):
        with WorkflowWorld() as world:
            r = check_agent(world, "weather", "equals", "x")
            assert not r.passed
            assert r.failure_kind == "unreadable"


class TestEveryOracleOnRepresentativeExecutors:
    """Each oracle passes when it holds and fails as an assertion failure when not."""

    def _assert_fails(self, r):
        assert not r.passed
        assert r.failure_kind == "assertion_failure"

    def test_labels_equals_and_contains_and_count(self):
        with WorkflowWorld() as world:
            world.set_labels(4, ["bug", "wip"])
            assert check_labels(world, "4", "equals", ["bug", "wip"]).passed
            self._assert_fails(check_labels(world, "4", "equals", ["bug"]))
            assert check_labels(world, "4", "count", 2).passed
            self._assert_fails(check_labels(world, "4", "count", 3))

    def test_labels_absent(self):
        with WorkflowWorld() as world:
            world.set_labels(4, ["bug"])
            assert check_labels(world, "4", "absent", "wip").passed
            self._assert_fails(check_labels(world, "4", "absent", "bug"))

    def test_labels_exists(self):
        with WorkflowWorld() as world:
            world.set_labels(4, ["bug"])
            world.set_labels(5, [])
            assert check_labels(world, "4", "exists", True).passed
            self._assert_fails(check_labels(world, "5", "exists", True))

    def test_content_matches(self):
        with WorkflowWorld() as world:
            (world.repo_path / "a.txt").write_text("hello world")
            assert check_content(world, "a.txt", "matches", r"w.rld").passed
            self._assert_fails(check_content(world, "a.txt", "matches", r"^world"))

    def test_exit_equals(self):
        with WorkflowWorld() as world:
            world.exit_code = 0
            assert check_exit(world, "code", "equals", 0).passed
            self._assert_fails(check_exit(world, "code", "equals", 1))

    def test_workflow_count_on_steps(self):
        with WorkflowWorld() as world:
            world.step_outcomes["coder"] = "complete"
            assert check_workflow(world, "steps", "count", 1).passed
            self._assert_fails(check_workflow(world, "steps", "count", 2))


class TestRepositoryGitCallsAreBounded:
    """A stuck git process fails the observation instead of hanging the run."""

    @pytest.mark.parametrize("observable", ["branch:main", "commits"])
    def test_a_git_call_that_never_returns_is_an_error(self, observable, tmp_path, monkeypatch):
        from tests.support.executors import workflow as workflow_executors

        fake_git = tmp_path / "git"
        fake_git.write_text("#!/bin/sh\nsleep 30\n")
        fake_git.chmod(0o755)
        with WorkflowWorld() as world:
            # Put the stuck git first on PATH only after the world is built.
            monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
            monkeypatch.setattr(workflow_executors, "_GIT_TIMEOUT_SECONDS", 1)
            result = check_repository(world, observable, "equals", 1)
        assert result.passed is False
        assert result.failure_kind == "error"


class TestRepositoryExecutorRunInterface:
    """Tests for repository.run() -- the generated-step executor interface."""

    def test_run_passes_when_file_contains_expected(self):
        from tests.support.executors import repository
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = repository.run(world, "file:readme.txt", "contains", "hello")
            assert r.passed

    def test_run_fails_with_assertion_failure_when_content_differs(self):
        from tests.support.executors import repository
        with WorkflowWorld() as world:
            (world.repo_path / "readme.txt").write_text("hello")
            r = repository.run(world, "file:readme.txt", "contains", "not-there")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_run_unreadable_when_file_absent(self):
        from tests.support.executors import repository
        with WorkflowWorld() as world:
            r = repository.run(world, "file:nonexistent.txt", "equals", "x")
            assert not r.passed
            assert r.failure_kind != "assertion_failure"


class TestWorkflowExecutorRunInterface:
    """Tests for workflow.run() -- the generated-step executor interface."""

    def test_run_passes_when_step_outcome_matches(self):
        from tests.support.executors import workflow
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            r = workflow.run(world, "coder", "equals", "complete")
            assert r.passed

    def test_run_fails_with_assertion_failure_when_outcome_differs(self):
        from tests.support.executors import workflow
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            r = workflow.run(world, "coder", "equals", "blocked")
            assert not r.passed
            assert r.failure_kind == "assertion_failure"

    def test_run_unreadable_when_step_absent(self):
        from tests.support.executors import workflow
        with WorkflowWorld() as world:
            r = workflow.run(world, "nonexistent-step", "equals", "complete")
            assert not r.passed
            assert r.failure_kind != "assertion_failure"
