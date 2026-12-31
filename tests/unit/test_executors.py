"""Unit tests for the executor library (issue #893, plan step 2.3).

For each executor kind (http, file, process) and each oracle (equals,
contains, matches, absent, count, exists), one test shows it passes when
the expectation holds and one shows it fails when it does not.  Additional
tests cover empty observations and unreadable/setup-failure states.

Scenario mapping (docs/features/testing.md):
  Executor returns pass when oracle holds
    -> TestHttpExecutor.test_*_passes
  Executor returns fail when oracle does not hold
    -> TestHttpExecutor.test_*_fails
  Unreadable state fails with a named reason distinct from assertion failure
    -> TestHttpExecutor.test_unreadable_body
  Empty observation produces a fail result
    -> TestHttpExecutor.test_equals_fails_on_empty_body
  File executor passes/fails/unreadable
    -> TestFileExecutor
  Process executor passes/fails/no_shell
    -> TestProcessExecutor
  Failure kinds are distinct
    -> TestFailureKinds
"""
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock

import pytest
import requests

from tests.support.executors import ExecutorResult, apply_oracle
from tests.support.executors import http as http_executor
from tests.support.executors import file as file_executor
from tests.support.executors import process as process_executor
from tests.support.executors.workflow import check_repository, check_workflow
from tests.support.workflow_world import WorkflowWorld


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_session(status_code=200, text="hello world"):
    session = MagicMock()
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.text = text
    response.headers = {}
    session.request.return_value = response
    return session


def _session_connection_error():
    session = MagicMock()
    session.request.side_effect = requests.ConnectionError("connection refused")
    return session


def _session_unreadable_body():
    session = MagicMock()
    response = MagicMock(spec=requests.Response)
    response.status_code = 200
    type(response).text = PropertyMock(side_effect=IOError("encoding error"))
    session.request.return_value = response
    return session


def _session_unexpected_error():
    session = MagicMock()
    session.request.side_effect = RuntimeError("unexpected")
    return session


# ---------------------------------------------------------------------------
# Oracle unit tests (apply_oracle)
# ---------------------------------------------------------------------------

class TestApplyOracle:
    def test_unknown_oracle_is_an_error_not_a_pass_or_fail(self):
        with pytest.raises(ValueError, match="unknown oracle"):
            apply_oracle("approximately", "a", "a")

    def test_equals_passes(self):
        assert apply_oracle("equals", "hello", "hello") is True

    def test_equals_fails(self):
        assert apply_oracle("equals", "world", "hello") is False

    def test_contains_passes(self):
        assert apply_oracle("contains", "hello world", "world") is True

    def test_contains_fails(self):
        assert apply_oracle("contains", "hello", "xyz") is False

    def test_contains_on_empty_observed(self):
        assert apply_oracle("contains", "", "x") is False

    def test_matches_passes(self):
        assert apply_oracle("matches", "hello123", r"\d+") is True

    def test_matches_fails(self):
        assert apply_oracle("matches", "hello", r"^\d+$") is False

    def test_absent_passes(self):
        assert apply_oracle("absent", "hello world", "xyz") is True

    def test_absent_fails(self):
        assert apply_oracle("absent", "hello world", "world") is False

    def test_absent_on_empty_string(self):
        assert apply_oracle("absent", "", "hello") is True

    def test_count_passes(self):
        assert apply_oracle("count", [1, 2, 3], 3) is True

    def test_count_fails(self):
        assert apply_oracle("count", [1, 2], 3) is False

    def test_exists_passes(self):
        assert apply_oracle("exists", "value", None) is True

    def test_exists_fails_on_empty(self):
        assert apply_oracle("exists", "", None) is False

    def test_exists_fails_on_none(self):
        assert apply_oracle("exists", None, None) is False


# ---------------------------------------------------------------------------
# HTTP executor
# ---------------------------------------------------------------------------

class TestHttpExecutorEquals:
    def test_passes_when_body_equals_expected(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_mock_session(text="hello"),
        )
        assert result.passed is True
        assert result.observed == "hello"
        assert result.expected == "hello"

    def test_fails_when_body_differs(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_mock_session(text="world"),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"
        assert result.observed == "world"

    def test_fails_on_empty_body(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_mock_session(text=""),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"
        assert result.observed == ""
        assert result.expected == "hello"


class TestHttpExecutorContains:
    def test_passes_when_body_contains_expected(self):
        result = http_executor.run(
            "http://example.com", "response.body", "contains", "world",
            session=_mock_session(text="hello world"),
        )
        assert result.passed is True

    def test_fails_when_body_lacks_expected(self):
        result = http_executor.run(
            "http://example.com", "response.body", "contains", "xyz",
            session=_mock_session(text="hello world"),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestHttpExecutorMatches:
    def test_passes_when_body_matches_pattern(self):
        result = http_executor.run(
            "http://example.com", "response.body", "matches", r"\d+",
            session=_mock_session(text="abc123"),
        )
        assert result.passed is True

    def test_fails_when_body_does_not_match_pattern(self):
        result = http_executor.run(
            "http://example.com", "response.body", "matches", r"^\d+$",
            session=_mock_session(text="abc"),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestHttpExecutorAbsent:
    def test_passes_when_expected_not_in_body(self):
        result = http_executor.run(
            "http://example.com", "response.body", "absent", "deleted",
            session=_mock_session(text="active record"),
        )
        assert result.passed is True

    def test_fails_when_expected_present_in_body(self):
        result = http_executor.run(
            "http://example.com", "response.body", "absent", "active",
            session=_mock_session(text="active record"),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestHttpExecutorCount:
    def test_passes_when_count_matches(self):
        import json
        body = json.dumps(["a", "b", "c"])
        session = _mock_session(text=body)
        response = session.request.return_value
        response.json = MagicMock(return_value=["a", "b", "c"])
        result = http_executor.run(
            "http://example.com", "response.body", "count", 3,
            session=session,
        )
        assert result.passed is True

    def test_fails_when_item_count_differs(self):
        import json
        session = _mock_session(text=json.dumps(["a", "b", "c"]))
        result = http_executor.run(
            "http://example.com", "response.body", "count", 2,
            session=session,
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"

    def test_count_via_string_length(self):
        result = http_executor.run(
            "http://example.com", "response.body", "count", 5,
            session=_mock_session(text="hello"),
        )
        assert result.passed is True


class TestHttpExecutorExists:
    def test_passes_when_body_is_non_empty(self):
        result = http_executor.run(
            "http://example.com", "response.body", "exists", None,
            session=_mock_session(text="some content"),
        )
        assert result.passed is True

    def test_fails_when_body_is_empty(self):
        result = http_executor.run(
            "http://example.com", "response.body", "exists", None,
            session=_mock_session(text=""),
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


# ---------------------------------------------------------------------------
# HTTP executor failure kinds
# ---------------------------------------------------------------------------

class TestHttpFailureKinds:
    def test_read_timeout_classified_as_error_not_setup_failure(self):
        session = MagicMock()
        session.request.side_effect = requests.ReadTimeout("read timed out")
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=session,
        )
        assert result.passed is False
        assert result.failure_kind == "error"
        assert result.failure_kind != "setup_failure"

    def test_connect_timeout_classified_as_setup_failure(self):
        session = MagicMock()
        session.request.side_effect = requests.ConnectTimeout("connect timed out")
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=session,
        )
        assert result.passed is False
        assert result.failure_kind == "setup_failure"

    def test_setup_failure_on_connection_error(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_session_connection_error(),
        )
        assert result.passed is False
        assert result.failure_kind == "setup_failure"
        assert result.observed is None
        assert result.reason is not None

    def test_unreadable_state_distinct_from_assertion_failure(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_session_unreadable_body(),
        )
        assert result.passed is False
        assert result.failure_kind == "unreadable"
        assert result.failure_kind != "assertion_failure"

    def test_error_on_unexpected_exception(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "hello",
            session=_session_unexpected_error(),
        )
        assert result.passed is False
        assert result.failure_kind == "error"

    def test_assertion_failure_is_distinct_from_other_kinds(self):
        result = http_executor.run(
            "http://example.com", "response.body", "equals", "wrong",
            session=_mock_session(text="right"),
        )
        assert result.failure_kind == "assertion_failure"
        assert result.failure_kind not in {"unreadable", "setup_failure", "error"}


# ---------------------------------------------------------------------------
# File executor
# ---------------------------------------------------------------------------

class TestFileExecutorEquals:
    def test_passes_when_content_equals_expected(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("hello")
        result = file_executor.run(str(p), "content", "equals", "hello")
        assert result.passed is True
        assert result.observed == "hello"
        assert result.expected == "hello"

    def test_fails_when_content_differs(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("world")
        result = file_executor.run(str(p), "content", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"
        assert result.observed == "world"

    def test_fails_on_empty_content(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("")
        result = file_executor.run(str(p), "content", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"
        assert result.observed == ""


class TestFileExecutorContains:
    def test_passes(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("hello world")
        result = file_executor.run(str(p), "content", "contains", "world")
        assert result.passed is True

    def test_fails(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("hello")
        result = file_executor.run(str(p), "content", "contains", "xyz")
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestFileExecutorMatches:
    def test_passes(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("abc123")
        result = file_executor.run(str(p), "content", "matches", r"\d+")
        assert result.passed is True

    def test_fails(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("abc")
        result = file_executor.run(str(p), "content", "matches", r"^\d+$")
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestFileExecutorAbsent:
    def test_passes(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("active record")
        result = file_executor.run(str(p), "content", "absent", "deleted")
        assert result.passed is True

    def test_fails(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("deleted record")
        result = file_executor.run(str(p), "content", "absent", "deleted")
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestFileExecutorCount:
    def test_passes(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("hello")
        result = file_executor.run(str(p), "content", "count", 5)
        assert result.passed is True

    def test_fails(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("hello")
        result = file_executor.run(str(p), "content", "count", 99)
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestFileExecutorExists:
    def test_passes_when_file_has_content(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("content")
        result = file_executor.run(str(p), "content", "exists", None)
        assert result.passed is True

    def test_fails_when_file_is_empty(self, tmp_path):
        p = tmp_path / "data.txt"
        p.write_text("")
        result = file_executor.run(str(p), "content", "exists", None)
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestFileExecutorUnreadable:
    def test_unreadable_when_file_does_not_exist(self, tmp_path):
        result = file_executor.run(str(tmp_path / "missing.txt"), "content", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "unreadable"
        assert result.failure_kind != "assertion_failure"
        assert result.reason is not None

    def test_unreadable_when_path_is_directory(self, tmp_path):
        result = file_executor.run(str(tmp_path), "content", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "unreadable"


# ---------------------------------------------------------------------------
# Process executor
# ---------------------------------------------------------------------------

class TestProcessExecutorEquals:
    def test_passes_when_output_equals_expected(self):
        result = process_executor.run(
            ["echo", "-n", "hello"], "stdout", "equals", "hello"
        )
        assert result.passed is True
        assert result.observed == "hello"
        assert result.expected == "hello"

    def test_fails_when_output_differs(self):
        result = process_executor.run(
            ["echo", "-n", "world"], "stdout", "equals", "hello"
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"

    def test_fails_on_empty_output(self):
        result = process_executor.run(
            ["true"], "stdout", "equals", "hello"
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"
        assert result.observed == ""


class TestProcessExecutorContains:
    def test_passes(self):
        result = process_executor.run(
            ["echo", "-n", "hello world"], "stdout", "contains", "world"
        )
        assert result.passed is True

    def test_fails(self):
        result = process_executor.run(
            ["echo", "-n", "hello"], "stdout", "contains", "xyz"
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestProcessExecutorMatches:
    def test_passes(self):
        result = process_executor.run(
            ["echo", "-n", "abc123"], "stdout", "matches", r"\d+"
        )
        assert result.passed is True

    def test_fails(self):
        result = process_executor.run(
            ["echo", "-n", "abc"], "stdout", "matches", r"^\d+$"
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestProcessExecutorAbsent:
    def test_passes(self):
        result = process_executor.run(
            ["echo", "-n", "active"], "stdout", "absent", "deleted"
        )
        assert result.passed is True

    def test_fails(self):
        result = process_executor.run(
            ["echo", "-n", "deleted"], "stdout", "absent", "deleted"
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestProcessExecutorCount:
    def test_passes(self):
        result = process_executor.run(
            ["echo", "-n", "hello"], "stdout", "count", 5
        )
        assert result.passed is True

    def test_fails(self):
        result = process_executor.run(
            ["echo", "-n", "hello"], "stdout", "count", 99
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestProcessExecutorExists:
    def test_passes_when_output_non_empty(self):
        result = process_executor.run(
            ["echo", "-n", "output"], "stdout", "exists", None
        )
        assert result.passed is True

    def test_fails_when_output_empty(self):
        result = process_executor.run(
            ["true"], "stdout", "exists", None
        )
        assert result.passed is False
        assert result.failure_kind == "assertion_failure"


class TestProcessExecutorShellSafety:
    def test_shell_metacharacters_treated_as_literal(self):
        injected = "; echo injected"
        result = process_executor.run(
            ["echo", "-n", injected], "stdout", "equals", injected
        )
        assert result.passed is True
        assert "injected" not in result.observed or result.observed == injected

    def test_command_substitution_not_interpreted(self):
        injected = "$(echo injected)"
        result = process_executor.run(
            ["echo", "-n", injected], "stdout", "equals", injected
        )
        assert result.passed is True

    def test_rejects_string_command(self):
        result = process_executor.run("echo hello", "stdout", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "error"


class TestProcessFailureKinds:
    def test_setup_failure_when_command_not_found(self):
        result = process_executor.run(
            ["__nonexistent_command_xyz__"], "stdout", "equals", "x"
        )
        assert result.passed is False
        assert result.failure_kind == "setup_failure"

    def test_exit_code_observable(self):
        result = process_executor.run(
            ["false"], "exit_code", "equals", 1
        )
        assert result.passed is True


class TestProcessExecutorCheck:
    def test_reads_the_command_from_the_process_command_world_key(self):
        """check() uses the same world key the generator uses (process_command)."""
        result = process_executor.check(
            {"process_command": ["echo", "hello"]}, "stdout", "equals", "hello"
        )
        assert result.passed is True

    def test_missing_command_is_unreadable_not_a_crash(self):
        result = process_executor.check({}, "stdout", "equals", "hello")
        assert result.passed is False
        assert result.failure_kind == "unreadable"


# ---------------------------------------------------------------------------
# Repository executor
# ---------------------------------------------------------------------------

class TestRepositoryExecutor:
    def _commit(self, world):
        subprocess.run(
            ["git", "-C", str(world.repo_path), "-c", "user.name=t",
             "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
            check=True,
            capture_output=True,
        )

    def test_branch_exists(self):
        with WorkflowWorld() as world:
            self._commit(world)
            subprocess.run(
                ["git", "-C", str(world.repo_path), "branch", "feature-x"],
                check=True,
                capture_output=True,
            )
            result = check_repository(world, "branch:feature-x", "equals", "feature-x")
            assert result.passed

    def test_branch_absent_is_not_assertion_failure(self):
        with WorkflowWorld() as world:
            self._commit(world)
            result = check_repository(world, "branch:nope", "absent", "nope")
            assert result.passed

    def test_file_readable(self):
        with WorkflowWorld() as world:
            (world.repo_path / "data.txt").write_text("hello")
            result = check_repository(world, "file:data.txt", "equals", "hello")
            assert result.passed

    def test_file_missing_is_unreadable_not_assertion_failure(self):
        with WorkflowWorld() as world:
            result = check_repository(world, "file:missing.txt", "equals", "x")
            assert not result.passed
            assert result.failure_kind == "unreadable"

    def test_file_path_escapes_repo_is_unreadable(self):
        with WorkflowWorld() as world:
            result = check_repository(world, "file:../outside.txt", "equals", "x")
            assert not result.passed
            assert result.failure_kind == "unreadable"

    def test_commits(self):
        with WorkflowWorld() as world:
            self._commit(world)
            result = check_repository(world, "commits", "equals", 1)
            assert result.passed

    def test_setup_failure_when_repo_path_is_none(self):
        world = WorkflowWorld()
        world.repo_path = None
        result = check_repository(world, "file:data.txt", "equals", "x")
        assert not result.passed
        assert result.failure_kind == "setup_failure"


# ---------------------------------------------------------------------------
# Workflow executor
# ---------------------------------------------------------------------------

class TestWorkflowExecutor:
    def test_steps_aggregate_observable(self):
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            result = check_workflow(world, "steps", "contains", "coder")
            assert result.passed

    def test_named_step_present(self):
        with WorkflowWorld() as world:
            world.record_step_outcome("coder", "complete")
            result = check_workflow(world, "coder", "equals", "complete")
            assert result.passed

    def test_named_step_absent_is_unreadable_not_assertion_failure(self):
        with WorkflowWorld() as world:
            result = check_workflow(world, "nonexistent-step", "equals", "complete")
            assert not result.passed
            assert result.failure_kind == "unreadable"
            assert result.failure_kind != "assertion_failure"

    def test_list_valued_observable_contains_oracle(self):
        with WorkflowWorld() as world:
            world.step_outcomes["case_inventory"] = ["case-1", "case-2"]
            result = check_workflow(world, "case_inventory", "contains", "case-1")
            assert result.passed

    def test_integer_valued_observable_equals_passes(self):
        with WorkflowWorld() as world:
            world.step_outcomes["git.push.count"] = 0
            result = check_workflow(world, "git.push.count", "equals", 0)
            assert result.passed

    def test_integer_valued_observable_equals_fails_on_mismatch(self):
        with WorkflowWorld() as world:
            world.step_outcomes["git.push.count"] = 0
            result = check_workflow(world, "git.push.count", "equals", 1)
            assert not result.passed
            assert result.failure_kind == "assertion_failure"

