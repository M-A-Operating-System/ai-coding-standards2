"""pr-reviewer is read only (issue #845): its tool config must match the prompt.

The prompt says the step never posts comments or edits PR, issue, label or
review state. The step's resolved allow and deny lists (after permission groups
are expanded) must not contradict that, and the prompt's own `gh api` calls
must stay permitted.
"""
import fnmatch
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as po

PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
PROMPT = REPO_ROOT / ".claude" / "agents" / "03_execute" / "pr-reviewer.md"
WRITE_FLAGS = ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input")


def _step():
    agents, _ = po.load_pipeline(PIPELINE)
    found = [a for a in agents if a.agent == "03_execute/pr-reviewer"]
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


def test_review_and_ready_are_not_allowed_and_are_denied():
    step = _step()
    for pattern in ("Bash(gh pr review *)", "Bash(gh pr ready *)"):
        assert pattern not in step.extra_allowedTools
        assert pattern in step.denied_tools


def test_write_forms_of_gh_api_are_denied():
    denied = {_inner(p) for p in _step().denied_tools}
    for flag in WRITE_FLAGS:
        assert f"gh api * {flag} *" in denied, flag


def test_prompt_gh_api_commands_are_found_and_still_permitted():
    commands = _prompt_gh_api_commands()
    assert len(commands) >= 5
    step = _step()
    allowed = [_inner(p) for p in step.extra_allowedTools]
    denied = [_inner(p) for p in step.denied_tools]
    for command in commands:
        assert any(fnmatch.fnmatchcase(command, p) for p in allowed), command
        assert not any(fnmatch.fnmatchcase(command, p) for p in denied), command
