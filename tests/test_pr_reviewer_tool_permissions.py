"""pr-reviewer is read only (issue #845): its tool config must match the prompt.

The prompt says the step never posts comments or edits PR, issue, label or
review state. The step's resolved allow and deny lists (after permission groups
are expanded) must not contradict that, and the prompt's own `gh api` calls
must stay permitted. Denies come from a permission group; ordinary allowed
commands stay direct grants.
"""
import fnmatch
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as po

PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
PROMPT = REPO_ROOT / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
WRITE_FLAGS = ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input")


def _raw_step():
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("agent") == "03_execute/pr-reviewer":
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(PIPELINE.read_text()))
    assert len(found) == 1
    return found[0]


def _step():
    agents, _ = po.load_pipeline(PIPELINE)
    found = [a for a in agents if a.agent == "03_execute/pr-reviewer"]
    assert len(found) == 1
    return found[0]


def _inner(pattern):
    match = re.fullmatch(r"Bash\((.*)\)", pattern)
    assert match, pattern
    return match.group(1)


def _matches(command, patterns):
    return any(fnmatch.fnmatchcase(command, _inner(p)) for p in patterns)


def _prompt_gh_api_commands():
    """Every `gh api ...` command in the prompt, backslash continuations joined."""
    text = PROMPT.read_text().replace("\\\n", " ")
    commands = []
    for line in text.splitlines():
        for part in re.split(r"\|", line):
            part = part.strip().lstrip("$(").strip()
            if part.startswith("gh api"):
                commands.append(part)
    return commands


def test_denies_come_from_a_permission_group_and_allows_are_direct_grants():
    """Repo policy: semantic groups describe operations we block; ordinary
    capabilities stay direct grants (test_coder_tool_scope.py)."""
    raw = _raw_step()
    assert "deniedTools" not in raw
    assert "allow_groups" not in raw
    assert raw["deny_groups"] == ["github-write-operations"]
    assert "Bash(gh api *)" in raw["extra_allowedTools"]


def test_review_ready_and_comment_commands_are_denied():
    denied = _step().denied_tools
    for command in (
        "gh pr review 1 --approve",
        "gh pr ready 1",
        "gh pr comment 1 --body x",
        "gh issue comment 1 --body x",
        "gh issue edit 1 --add-label x",
    ):
        assert _matches(command, denied), command


def test_write_forms_of_gh_api_are_denied_in_either_argument_order():
    denied = _step().denied_tools
    for flag in WRITE_FLAGS:
        assert _matches(f"gh api {flag} POST repos/o/r/issues/1/comments", denied), flag
        assert _matches(f"gh api repos/o/r/issues/1/comments {flag} POST", denied), flag


def test_prompt_gh_api_commands_are_found_and_still_permitted():
    commands = _prompt_gh_api_commands()
    assert len(commands) >= 5
    step = _step()
    for command in commands:
        assert _matches(command, step.extra_allowedTools), command
        assert not _matches(command, step.denied_tools), command


def test_read_only_ci_commands_stay_permitted():
    step = _step()
    for command in ("gh pr checks 1", "gh run view 123 --log-failed"):
        assert _matches(command, step.extra_allowedTools), command
        assert not _matches(command, step.denied_tools), command
