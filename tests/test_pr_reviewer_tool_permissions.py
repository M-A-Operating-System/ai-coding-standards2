"""pr-reviewer is read only (issue #845): its tool config must match the prompt.

The prompt says the step never posts comments or edits PR, issue, label or
review state. The step's grants and denies in pipeline.json must not
contradict that, and the prompt's own `gh api` calls must stay permitted.
"""
import fnmatch
import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
PROMPT = REPO_ROOT / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"


def _step():
    data = json.loads(PIPELINE.read_text())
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

    walk(data)
    assert len(found) == 1
    return found[0]


def _inner(pattern):
    match = re.fullmatch(r"Bash\((.*)\)", pattern)
    assert match, pattern
    return match.group(1)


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


def test_review_and_ready_grants_are_removed_and_denied():
    step = _step()
    allowed = step.get("extra_allowedTools", [])
    denied = step.get("deniedTools", [])
    for pattern in ("Bash(gh pr review *)", "Bash(gh pr ready *)"):
        assert pattern not in allowed
        assert pattern in denied


def test_write_forms_of_gh_api_are_denied():
    denied = {_inner(p) for p in _step().get("deniedTools", [])}
    for flag in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"):
        assert f"gh api * {flag} *" in denied, flag


def test_prompt_gh_api_commands_are_found_and_still_permitted():
    commands = _prompt_gh_api_commands()
    assert len(commands) >= 5
    step = _step()
    allowed = [_inner(p) for p in step.get("extra_allowedTools", [])]
    denied = [_inner(p) for p in step.get("deniedTools", [])]
    for command in commands:
        assert any(fnmatch.fnmatchcase(command, p) for p in allowed), command
        assert not any(fnmatch.fnmatchcase(command, p) for p in denied), command
