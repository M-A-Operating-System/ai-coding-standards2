"""pr-reviewer is read only (issue #845): its tool config must match the prompt.

What this proves: CONFIGURATION CONFORMANCE. The step's resolved allow and deny
lists (after permission groups are expanded by the orchestrator's own loader)
are checked against synthetic command strings with Python's fnmatch. That
shows the configured patterns say what we intend, including for the valid
argument forms of `gh api` (spaced, equals-delimited and attached values).

What it does not prove: RUNTIME ENFORCEMENT. fnmatch is not the Claude Code
permission matcher, and the deny list matches the command as written (it does
not see a command run through an interpreter wrapper). Deny-over-allow
precedence in the real command line is covered in test_denied_tools.py. A
read-only GitHub credential, not these patterns, is the actual authorization
boundary.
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
URL = "repos/o/r/issues/1/comments"

# Valid ways to ask `gh api` to write, in every argument form the CLI accepts.
WRITE_COMMANDS = [
    f"gh api -X POST {URL}",
    f"gh api {URL} -X POST",
    f"gh api -XPOST {URL}",
    f"gh api {URL} -XPOST",
    f"gh api --method POST {URL}",
    f"gh api {URL} --method POST",
    f"gh api --method=POST {URL}",
    f"gh api {URL} --method=POST",
    f"gh api {URL} -f body=x",
    f"gh api {URL} -fbody=x",
    f"gh api {URL} -F body=x",
    f"gh api {URL} -Fbody=x",
    f"gh api {URL} --field body=x",
    f"gh api {URL} --field=body=x",
    f"gh api {URL} --raw-field body=x",
    f"gh api {URL} --raw-field=body=x",
    f"gh api {URL} --input payload.json",
    f"gh api {URL} --input=payload.json",
    "gh pr review 1 --approve",
    "gh pr ready 1",
    "gh pr comment 1 --body x",
    "gh issue comment 1 --body x",
    "gh issue edit 1 --add-label x",
]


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
    # Path-rule deny entries (Edit/Write/Read/Grep(*glob)) are not Bash patterns.
    return any(
        fnmatch.fnmatchcase(command, _inner(p)) for p in patterns if p.startswith("Bash(")
    )


def _prompt_gh_api_commands():
    """Every `gh api` command inside the prompt's fenced code blocks.

    Includes one embedded in a command substitution such as
    HEAD_SHA="${PR_HEAD_SHA:-$(gh api ...)}".
    """
    text = PROMPT.read_text().replace("\\\n", " ")
    blocks = re.findall(r"```[a-z]*\n(.*?)```", text, re.S)
    commands = []
    for block in blocks:
        for line in block.splitlines():
            for match in re.finditer(r"(?<![\w-])gh api\b", line):
                rest = line[match.start():]
                for stop in (")}", " | "):
                    if stop in rest:
                        rest = rest.split(stop)[0]
                commands.append(rest.strip())
    return commands


# The retrieval calls the review needs, listed independently of the extractor:
# one distinguishing fragment each. Add to this list when the prompt gains one.
REQUIRED_RETRIEVAL_CALLS = [
    "pulls?head=",                    # PR number fallback
    "--jq '{title, body, base",       # PR metadata
    "Accept: application/vnd.github.diff",  # unified diff
    "/commits\" --paginate",           # commits
    ".head.sha",                      # HEAD_SHA fallback (command substitution)
    "/contents/$1?ref=",              # read_pr_file
    "issues/$ISSUE_NUMBER\" --jq '.body'",  # PDD issue body
    "issues/$ISSUE_NUMBER/comments",  # artefact comments
]


def test_step_names_permission_groups_only():
    """Allow and deny use the same mechanism: the step names groups, not commands."""
    raw = _raw_step()
    assert "extra_allowedTools" not in raw
    assert "deniedTools" not in raw
    assert raw["allow_groups"] == ["github-read-access"]
    assert raw["deny_groups"] == ["github-write-operations"]


def test_every_write_form_is_denied():
    denied = _step().denied_tools
    for command in WRITE_COMMANDS:
        assert _matches(command, denied), command


def test_prompt_gh_api_extraction_is_complete():
    """Each required retrieval call is extracted exactly once, and nothing else is."""
    commands = _prompt_gh_api_commands()
    for fragment in REQUIRED_RETRIEVAL_CALLS:
        found = [c for c in commands if fragment in c]
        assert len(found) == 1, (fragment, found)
    assert len(commands) == len(REQUIRED_RETRIEVAL_CALLS), commands


def test_every_prompt_gh_api_command_is_permitted_and_not_denied():
    step = _step()
    commands = _prompt_gh_api_commands()
    for command in commands:
        assert _matches(command, step.extra_allowedTools), command
        assert not _matches(command, step.denied_tools), command


def test_read_only_ci_commands_stay_permitted():
    step = _step()
    for command in ("gh pr checks 1", "gh run view 123 --log-failed"):
        assert _matches(command, step.extra_allowedTools), command
        assert not _matches(command, step.denied_tools), command
