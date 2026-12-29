"""Tests for the deniedTools pipeline feature (#457).

Gherkin scenarios traced (docs/features/add-deniedtools-to-pipeline-agent-permissions-so-coder-s-allowlist-can-open-up.md):

  Scenario: Deny rule fires when command matches and allow also matches
  Scenario: Default and step deny lists are merged without duplication
  Scenario: Deny rule does not fire for a command reached through an interpreter wrapper

Also covers acceptance criteria:
  - deniedTools supported in defaults and step definitions (schema + pipeline.json)
  - Effective list = defaults.deniedTools + step.deniedTools, deduplicated, deterministic order
  - A step cannot remove a default deny rule
  - Deny takes precedence over allow in the matcher (passed as --disallowedTools)
  - Resolve-only output exposes denied_tools
  - Steps without deniedTools behave exactly as today
  - Schema accepts deniedTools in both positions and rejects a non-array
"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "pipeline"))
import pipeline_orchestrator as po

PIPELINE = REPO_ROOT / "pipeline" / "pipeline.json"
SCHEMA_PATH = REPO_ROOT / "pipeline" / "schemas" / "pipeline.schema.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent_def(**overrides):
    """Minimal AgentDef with sensible defaults for the fields under test."""
    base = dict(
        agent="03_execute/coder",
        phase="03_execute",
        objects=["issue"],
        trigger={"label": "create-pr:complete"},
        dependencies=[],
        human_gate_after=False,
        human_gate_label=None,
        description="test",
    )
    base.update(overrides)
    return po.AgentDef(**base)


def _work_item():
    return po.WorkItem(
        number=1,
        kind="issue",
        title="test",
        labels=set(),
        url="https://github.com/test/repo/issues/1",
    )


def _resolve(agent_def):
    """Run _resolve_agent_invocation with a stub agent file."""
    agent_text = "---\nname: test\n---\n# Test agent body"
    return po._resolve_agent_invocation(
        agent_def, _work_item(), "test/repo",
        agent_text_override=agent_text,
        default_extra_tools=[],
    )


def _print_prompt_output(capsys, agent="03_execute/coder"):
    """Run _run_print_prompt and return the parsed JSON output."""
    gh = MagicMock()
    gh._get.return_value = {
        "number": 1, "title": "t", "labels": [],
        "html_url": "https://github.com/test/repo/issues/1",
    }
    gh.find_pr_by_branch.return_value = None
    gh.find_pr_by_label.return_value = None

    args = MagicMock()
    args.repo = "test/repo"
    args.issue = 1
    args.kind = None
    args.agent = agent
    args.pipeline = PIPELINE
    args.print_prompt = True

    with patch.object(po, "GitHubClient", return_value=gh), \
         patch.object(po, "_discover_github_token", return_value="t"):
        po._run_print_prompt(args)
    return json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------------------
# Scenario: Deny rule fires when command matches and allow also matches
# (AC-6: deny takes precedence over allow in the matcher)
# ---------------------------------------------------------------------------

def test_deny_rule_fires_when_command_matches_and_allow_also_matches():
    """When --disallowedTools contains a deny pattern, the CLI matcher refuses
    that command even if --allowedTools also matches it. This test verifies that
    the orchestrator passes both lists correctly so the CLI can apply that rule.

    Given a step with extra_allowedTools containing "Bash(git *)" and
    deniedTools containing "Bash(git reset --hard*)",
    the resolved invocation must include the deny pattern in denied_tools
    so --disallowedTools carries it to the CLI.
    """
    agent_def = _make_agent_def(
        extra_allowedTools=["Bash(git *)"],
        denied_tools=["Bash(git reset --hard*)"],
    )
    resolved = _resolve(agent_def)
    assert resolved is not None
    assert "Bash(git reset --hard*)" in resolved.denied_tools
    assert "Bash(git *)" in resolved.allowed_tools


def test_deny_rule_appears_in_disallowed_tools_cli_arg():
    """The deny pattern must reach the --disallowedTools flag passed to the CLI.

    When the orchestrator builds the command for subprocess.Popen, denied_tools
    are appended to the fixed Task,Agent,Skill set.  We verify by inspecting the
    command list built inside invoke_agent's subprocess call.
    """
    agent_def = _make_agent_def(
        extra_allowedTools=["Bash(git *)"],
        denied_tools=["Bash(git reset --hard*)"],
    )
    agent_text = "---\nname: test\n---\n# body"
    work_item = _work_item()

    captured_cmd = []

    class _FakePopen:
        def __init__(self, cmd, **_kw):
            captured_cmd.extend(cmd)
            raise RuntimeError("stop-after-capture")

    with patch("subprocess.Popen", _FakePopen), \
         patch.object(po, "_claude_cli_usable", return_value=True):
        try:
            po.invoke_agent(
                agent_def, work_item, dry_run=False, repo="test/repo",
                agent_text_override=agent_text,
                default_extra_tools=[],
            )
        except RuntimeError:
            pass

    disallowed_idx = captured_cmd.index("--disallowedTools") if "--disallowedTools" in captured_cmd else -1
    assert disallowed_idx >= 0, "--disallowedTools flag not found in command"
    disallowed_value = captured_cmd[disallowed_idx + 1]
    assert "Bash(git reset --hard*)" in disallowed_value
    assert "Task" in disallowed_value
    assert "Agent" in disallowed_value
    assert "Skill" in disallowed_value


# ---------------------------------------------------------------------------
# Scenario: Default and step deny lists are merged without duplication
# (AC-4: merge deduped; AC-5: step cannot remove default rule)
# ---------------------------------------------------------------------------

def test_default_and_step_deny_lists_are_merged_without_duplication():
    """Effective deny list = defaults.deniedTools + step.deniedTools, deduplicated.

    Given defaults.deniedTools = ["Bash(git push --force*)"] and a step's
    deniedTools = ["Bash(git reset --hard*)"],
    the resolved list must contain both exactly once in deterministic order.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "deniedTools": ["Bash(git push --force*)"],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "deniedTools": ["Bash(git reset --hard*)"],
                    }
                ],
            }
        },
    }
    agents, _ = po.load_pipeline.__wrapped__(raw) if hasattr(po.load_pipeline, "__wrapped__") else _load_from_raw(raw)

    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert "Bash(git push --force*)" in coder.denied_tools
    assert "Bash(git reset --hard*)" in coder.denied_tools
    assert coder.denied_tools.count("Bash(git push --force*)") == 1
    assert coder.denied_tools.count("Bash(git reset --hard*)") == 1
    # Order: default first, then step
    assert coder.denied_tools.index("Bash(git push --force*)") < \
           coder.denied_tools.index("Bash(git reset --hard*)")


def _load_from_raw(raw):
    """Call the internal pipeline loader directly on a dict, bypassing file I/O.

    Mirrors load_pipeline's defaults-merge exactly (issue #523): both allow
    and deny sides resolve defaults.allow_groups/deny_groups against the
    top-level entitlement_groups catalog before merging with the step's own
    (already-resolved) lists.
    """
    agents = po._steps_from_flows(raw)
    entitlement_groups = raw.get("entitlement_groups") or {}
    defaults = raw.get("defaults", {})
    default_extra_tools = list(dict.fromkeys(
        po._coerce_tools(defaults.get("extra_allowedTools"))
        + po._resolve_pattern_groups(defaults.get("allow_groups"), entitlement_groups, "defaults.allow_groups")
    ))
    _default_denied = list(dict.fromkeys(
        po._coerce_tools(defaults.get("deniedTools"))
        + po._resolve_pattern_groups(defaults.get("deny_groups"), entitlement_groups, "defaults.deny_groups")
        + po._deny_patterns_for_path_rules(defaults.get("path_rules") or [])
    ))
    for _agent in agents:
        _agent.denied_tools = list(dict.fromkeys(_default_denied + _agent.denied_tools))
    _defaults_path_rules = list(defaults.get("path_rules") or [])
    if _defaults_path_rules:
        for _agent in agents:
            _step_globs = {
                r["glob"] for r in _agent.path_rules
                if isinstance(r, dict) and "glob" in r
            }
            _agent.path_rules = _agent.path_rules + [
                r for r in _defaults_path_rules
                if isinstance(r, dict) and r.get("glob") not in _step_globs
            ]
    return agents, default_extra_tools


def test_step_cannot_remove_default_deny_rule():
    """A step's deniedTools adds to the effective list; it cannot subtract.

    A step that declares no deniedTools still inherits defaults.deniedTools.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "deniedTools": ["Bash(git push --force*)"],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        # No deniedTools declared -- defaults must still apply
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert "Bash(git push --force*)" in coder.denied_tools, \
        "default deny rule must survive even when the step declares no deniedTools"


def test_deduplication_when_step_repeats_a_default_rule():
    """When a step repeats a rule from defaults, the merged list has it once."""
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "deniedTools": ["Bash(git push --force*)"],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "deniedTools": ["Bash(git push --force*)"],  # duplicate
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert coder.denied_tools.count("Bash(git push --force*)") == 1


# ---------------------------------------------------------------------------
# _denied_tools_from_entry: deniedTools and deny_groups are additive (#523)
# ---------------------------------------------------------------------------

def test_denied_tools_from_entry_merges_declared_denied_tools_with_deny_groups():
    """When a step entry declares both deniedTools and deny_groups, both
    contribute to the effective deny list (issue #523) -- symmetric with how
    allow_groups adds to extra_allowedTools, not an alternative to deniedTools.
    """
    entry = {
        "deniedTools": ["Bash(git push --force*)"],
        "deny_groups": [
            {"name": "g", "purpose": "p", "patterns": ["Bash(git reset --hard*)"]}
        ],
    }
    assert po._denied_tools_from_entry(entry) == [
        "Bash(git push --force*)", "Bash(git reset --hard*)",
    ]


def test_denied_tools_from_entry_flattens_deny_groups_when_no_denied_tools():
    """Without a declared deniedTools, the effective list is deny_groups flattened."""
    entry = {
        "deny_groups": [
            {"name": "g1", "purpose": "p1", "patterns": ["Bash(a*)", "Bash(b*)"]},
            {"name": "g2", "purpose": "p2", "patterns": ["Bash(c*)"]},
        ],
    }
    assert po._denied_tools_from_entry(entry) == ["Bash(a*)", "Bash(b*)", "Bash(c*)"]


# ---------------------------------------------------------------------------
# Issue #523: reusable entitlement groups usable from either allow or deny,
# at defaults level and step level, additive and deterministic.
# ---------------------------------------------------------------------------

_CATALOG = {
    "example-group": {
        "purpose": "Example reusable capability.",
        "patterns": ["Bash(example *)"],
    },
    "other-group": {
        "purpose": "Another reusable capability.",
        "patterns": ["Bash(other *)"],
    },
}


def _raw_with_defaults(**defaults_overrides):
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "entitlement_groups": _CATALOG,
        "defaults": {"extra_allowedTools": [], **defaults_overrides},
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                    }
                ],
            }
        },
    }
    return raw


def test_defaults_level_allow_group_grants_every_step():
    """defaults.allow_groups resolves through entitlement_groups and is
    granted to every step, same as defaults.extra_allowedTools."""
    raw = _raw_with_defaults(allow_groups=["example-group"])
    agents, default_extra_tools = _load_from_raw(raw)
    assert "Bash(example *)" in default_extra_tools


def test_defaults_level_deny_group_denies_every_step():
    """defaults.deny_groups resolves through entitlement_groups and is
    denied to every step, same as defaults.deniedTools."""
    raw = _raw_with_defaults(deny_groups=["example-group"])
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert "Bash(example *)" in coder.denied_tools


def test_direct_and_grouped_allow_compose():
    """A step's literal extra_allowedTools and its allow_groups both
    contribute to the effective allow list."""
    entry = {
        "extra_allowedTools": ["Bash(direct *)"],
        "allow_groups": ["example-group"],
    }
    assert po._allowed_tools_from_entry(entry, _CATALOG) == [
        "Bash(direct *)", "Bash(example *)",
    ]


def test_direct_and_grouped_deny_compose():
    """A step's literal deniedTools and its deny_groups both contribute to
    the effective deny list (issue #523: additive, not alternative)."""
    entry = {
        "deniedTools": ["Bash(direct *)"],
        "deny_groups": ["example-group"],
    }
    assert po._denied_tools_from_entry(entry, _CATALOG) == [
        "Bash(direct *)", "Bash(example *)",
    ]


def test_unknown_group_reference_fails_clearly():
    """A deny_groups/allow_groups reference naming an undeclared catalog
    entry must fail loudly at load time, not silently resolve to nothing."""
    with pytest.raises(ValueError, match="unknown entitlement group"):
        po._denied_tools_from_entry({"deny_groups": ["does-not-exist"]}, _CATALOG)
    with pytest.raises(ValueError, match="unknown entitlement group"):
        po._allowed_tools_from_entry({"allow_groups": ["does-not-exist"]}, _CATALOG)


def test_inline_group_missing_patterns_key_fails_clearly():
    """A legacy inline group object with no 'patterns' key (a likely typo,
    e.g. singular 'pattern') must fail loudly rather than silently
    contributing zero patterns to the effective deny/allow list -- the
    shipped pipeline.json is never schema-validated at load time, so this
    is the only guard against that specific typo going unnoticed."""
    malformed = {"name": "g", "purpose": "p"}
    with pytest.raises(ValueError, match="missing 'patterns'"):
        po._denied_tools_from_entry({"deny_groups": [malformed]})
    with pytest.raises(ValueError, match="missing 'patterns'"):
        po._allowed_tools_from_entry({"allow_groups": [malformed]})


def test_duplicate_group_and_pattern_resolution_preserves_first_seen_order():
    """Repeated groups/patterns collapse to one occurrence at their first
    position -- deterministic, and a duplicate must not change behavior."""
    entry = {
        "extra_allowedTools": ["Bash(example *)"],
        "allow_groups": ["example-group", "other-group", "example-group"],
    }
    assert po._allowed_tools_from_entry(entry, _CATALOG) == [
        "Bash(example *)", "Bash(other *)",
    ]


def test_deny_precedence_when_command_reachable_from_both_allow_and_deny():
    """The same underlying command allowed via one group and denied via
    another: deny still wins, since deny is passed separately and the CLI
    matcher applies deny precedence over allow regardless of list overlap."""
    entry_allow = {"allow_groups": ["example-group"]}
    entry_deny = {"deny_groups": ["example-group"]}
    allowed = po._allowed_tools_from_entry(entry_allow, _CATALOG)
    denied = po._denied_tools_from_entry(entry_deny, _CATALOG)
    assert "Bash(example *)" in allowed
    assert "Bash(example *)" in denied
    agent_def = _make_agent_def(
        extra_allowedTools=allowed,
        denied_tools=denied,
    )
    resolved = _resolve(agent_def)
    assert resolved is not None
    assert "Bash(example *)" in resolved.allowed_tools
    assert "Bash(example *)" in resolved.denied_tools, (
        "deny must be passed through even when the same pattern is also allowed "
        "-- the CLI's own matcher applies deny precedence, not the orchestrator"
    )


def test_generated_docs_show_defaults_level_group_references():
    """Generated docs must expose defaults-level allow_groups/deny_groups,
    not just defaults.extra_allowedTools/deniedTools."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "generate_docs", REPO_ROOT / "pipeline" / "generators" / "generate_docs.py"
    )
    generate_docs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generate_docs)

    pipeline = {
        "entitlement_groups": _CATALOG,
        "defaults": {
            "extra_allowedTools": [],
            "allow_groups": ["example-group"],
            "deny_groups": ["other-group"],
        },
        "flows": {},
    }
    text = generate_docs.render_steps(pipeline)
    assert "example-group" in text
    assert "Bash(example *)" in text
    assert "other-group" in text
    assert "Bash(other *)" in text


# ---------------------------------------------------------------------------
# Scenario: Deny rule does not fire for a command reached through an interpreter wrapper
# (AC-13: documents the limitation; tests the boundary)
# ---------------------------------------------------------------------------

def test_deny_rule_does_not_fire_for_a_command_reached_through_an_interpreter_wrapper():
    """Documents the known limitation: the deny matcher sees the command as written.

    Given deniedTools = ["Bash(echo DENIED*)"] and allowedTools containing
    "Bash(bash *)" and "Bash(echo *)", when the step runs
    `bash -c 'echo DENIED_PATH_REACHED'`, the CLI sees the command string
    `bash -c '...'` which does NOT match `Bash(echo DENIED*)`.  The deny rule
    does not fire.

    This test verifies that the orchestrator passes the deny pattern
    as-written to --disallowedTools without any server-side inspection of
    interpreter arguments.  What pattern we pass is what the CLI matches against
    the top-level command string -- nothing more.
    """
    agent_def = _make_agent_def(
        extra_allowedTools=["Bash(bash *)", "Bash(echo *)"],
        denied_tools=["Bash(echo DENIED*)"],
    )
    resolved = _resolve(agent_def)
    assert resolved is not None
    # The deny list is passed verbatim -- no pattern expansion or arg inspection.
    assert resolved.denied_tools == ["Bash(echo DENIED*)"]
    # "Bash(bash *)" is in the allow list, so `bash -c '...'` is allowed by the
    # CLI's allowedTools matcher; only the top-level command "bash" is tested
    # against denied patterns, and "bash ..." does not match "echo DENIED*".
    assert "Bash(bash *)" in resolved.allowed_tools


# ---------------------------------------------------------------------------
# Backward compatibility: steps without deniedTools behave as today (AC-11)
# ---------------------------------------------------------------------------

def test_steps_without_denied_tools_behave_as_today():
    """A step with no deniedTools must produce the same --disallowedTools as before.

    Before this feature, --disallowedTools was always "Task,Agent,Skill".
    A step that declares no deniedTools must still produce exactly that.
    """
    agent_def = _make_agent_def(
        extra_allowedTools=["Bash(git status *)"],
        denied_tools=[],
    )
    agent_text = "---\nname: test\n---\n# body"
    work_item = _work_item()

    captured_cmd = []

    class _FakePopen:
        def __init__(self, cmd, **_kw):
            captured_cmd.extend(cmd)
            raise RuntimeError("stop")

    with patch("subprocess.Popen", _FakePopen), \
         patch.object(po, "_claude_cli_usable", return_value=True):
        try:
            po.invoke_agent(
                agent_def, work_item, dry_run=False, repo="test/repo",
                agent_text_override=agent_text,
                default_extra_tools=[],
            )
        except RuntimeError:
            pass

    disallowed_idx = captured_cmd.index("--disallowedTools") if "--disallowedTools" in captured_cmd else -1
    assert disallowed_idx >= 0
    assert captured_cmd[disallowed_idx + 1] == "Task,Agent,Skill"


# ---------------------------------------------------------------------------
# Resolve-only output exposes denied_tools (AC-8)
# ---------------------------------------------------------------------------

def test_resolve_only_output_exposes_denied_tools(capsys):
    """--print-prompt output must include a denied_tools key."""
    payload = _print_prompt_output(capsys)
    assert "denied_tools" in payload, "--print-prompt output must include denied_tools"


def test_resolve_only_denied_tools_matches_coder_pipeline_json(capsys):
    """The denied_tools in --print-prompt output must include the coder's declared deny patterns."""
    payload = _print_prompt_output(capsys, agent="03_execute/coder")
    # Core deny patterns from all seven deny groups (issue #463)
    for pattern in (
        "Bash(git reset --hard*)",
        "Bash(git commit --amend*)",
        "Bash(git push --force*)",
        "Bash(git branch -D *)",
        "Bash(git config *)",
        "Bash(ssh *)",
        "Bash(env)",
        "Bash(printenv)",
    ):
        assert pattern in payload["denied_tools"], (
            f"denied_tools must contain {pattern!r}"
        )


# ---------------------------------------------------------------------------
# Schema validation accepts deniedTools in both positions; rejects non-array (AC-3)
# ---------------------------------------------------------------------------

def _validate_against_schema(raw):
    """Return a list of jsonschema error messages; empty if valid."""
    import jsonschema
    with open(SCHEMA_PATH) as f:
        schema = json.load(f)
    validator = jsonschema.Draft7Validator(schema)
    return [e.message for e in validator.iter_errors(raw)]


def _minimal_pipeline(**defaults_extra):
    """Build a minimal valid pipeline dict for schema tests."""
    return {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {"extra_allowedTools": [], **defaults_extra},
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                    }
                ],
            }
        },
    }


def test_schema_accepts_denied_tools_in_defaults():
    raw = _minimal_pipeline(deniedTools=["Bash(git push --force*)"])
    errors = _validate_against_schema(raw)
    assert not errors, f"schema rejected valid defaults.deniedTools: {errors}"


def test_schema_accepts_allow_groups_in_defaults():
    """Issue #523: defaults.allow_groups accepts a catalog-name string."""
    raw = _minimal_pipeline(allow_groups=["example-group"])
    raw["entitlement_groups"] = {
        "example-group": {"purpose": "p", "patterns": ["Bash(example *)"]}
    }
    errors = _validate_against_schema(raw)
    assert not errors, f"schema rejected valid defaults.allow_groups: {errors}"


def test_schema_accepts_deny_groups_in_defaults():
    """Issue #523: defaults.deny_groups accepts a catalog-name string."""
    raw = _minimal_pipeline(deny_groups=["example-group"])
    raw["entitlement_groups"] = {
        "example-group": {"purpose": "p", "patterns": ["Bash(example *)"]}
    }
    errors = _validate_against_schema(raw)
    assert not errors, f"schema rejected valid defaults.deny_groups: {errors}"


def test_schema_accepts_denied_tools_in_step():
    raw = _minimal_pipeline()
    raw["flows"]["test-flow"]["steps"][0]["deniedTools"] = ["Bash(git reset --hard*)"]
    errors = _validate_against_schema(raw)
    assert not errors, f"schema rejected valid step.deniedTools: {errors}"


def test_schema_rejects_denied_tools_as_non_array_in_defaults():
    raw = _minimal_pipeline(deniedTools="Bash(git push --force*)")
    errors = _validate_against_schema(raw)
    assert errors, "schema must reject a non-array deniedTools in defaults"


def test_schema_rejects_denied_tools_as_non_array_in_step():
    raw = _minimal_pipeline()
    raw["flows"]["test-flow"]["steps"][0]["deniedTools"] = "Bash(git reset --hard*)"
    errors = _validate_against_schema(raw)
    assert errors, "schema must reject a non-array deniedTools in step"


# ---------------------------------------------------------------------------
# pipeline.json: coder step declares the initial use-case rules (AC-1, AC-2)
# ---------------------------------------------------------------------------

def test_shipped_pipeline_has_denied_tools_on_coder():
    """The 03_execute/coder step's effective deny list (declared via
    deny_groups, flattened at load time) must resolve correctly.

    After issue #463 the full deny list covers seven groups; verify a
    representative pattern from each group is present.
    """
    agents, _ = po.load_pipeline(PIPELINE)
    coder = next((a for a in agents if a.agent == "03_execute/coder"), None)
    assert coder is not None, "coder step not found in pipeline"
    # Group 1: git history destruction
    assert "Bash(git reset --hard*)" in coder.denied_tools
    assert "Bash(git commit --amend*)" in coder.denied_tools
    # Group 2: destructive remote ops
    assert "Bash(git push --force*)" in coder.denied_tools
    # Group 3: branch/reference destruction
    assert "Bash(git branch -D *)" in coder.denied_tools
    # Group 4: validation bypass
    assert "Bash(git commit --no-verify*)" in coder.denied_tools
    # Group 5: control-plane
    assert "Bash(git config *)" in coder.denied_tools
    # Group 6: credential disclosure
    assert "Bash(env)" in coder.denied_tools
    assert "Bash(printenv)" in coder.denied_tools
    # Group 7: external shell
    assert "Bash(ssh *)" in coder.denied_tools


# ---------------------------------------------------------------------------
# Generated docs show both columns (AC-12)
# ---------------------------------------------------------------------------

def test_generated_docs_show_declared_prohibitions_column():
    """The pipeline-steps.md generated doc must include a Declared prohibitions column."""
    steps_md = REPO_ROOT / "docs" / "product" / "orchestrator" / "generated" / "pipeline-steps.md"
    assert steps_md.exists(), "pipeline-steps.md must exist"
    text = steps_md.read_text()
    assert "Declared prohibitions" in text, \
        "pipeline-steps.md must include a Declared prohibitions column"


def test_generated_docs_show_coder_prohibitions():
    """The pipeline-steps.md must list coder's deny rules."""
    steps_md = REPO_ROOT / "docs" / "product" / "orchestrator" / "generated" / "pipeline-steps.md"
    text = steps_md.read_text()
    assert "git reset --hard" in text, \
        "pipeline-steps.md must show coder's git reset --hard deny rule"
    assert "git branch -D" in text, \
        "pipeline-steps.md must show coder's git branch -D deny rule"


def test_generated_docs_include_interpreter_wrapper_note():
    """Docs must note the interpreter-wrapper limitation per amendment 2."""
    steps_md = REPO_ROOT / "docs" / "product" / "orchestrator" / "generated" / "pipeline-steps.md"
    text = steps_md.read_text()
    assert "interpreter" in text.lower(), \
        "pipeline-steps.md must mention the interpreter-wrapper limitation"
    assert "command string as written" in text or "as written" in text, \
        "pipeline-steps.md must say the deny list is matched against the command as written"


# ---------------------------------------------------------------------------
# generate_docs.py --check must pass with the regenerated docs (idempotency)
# ---------------------------------------------------------------------------

def test_generate_docs_check_passes():
    """Running generate_docs.py --check must exit 0 with the current committed files."""
    import subprocess
    result = subprocess.run(
        ["python3", "pipeline/generators/generate_docs.py", "--check"],
        capture_output=True, text=True,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, (
        f"generate_docs.py --check failed; regenerate with "
        f"`python3 pipeline/generators/generate_docs.py`\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


# ---------------------------------------------------------------------------
# render_steps: deny-groups banner text depends on whether deniedTools is
# declared directly (currently only exercised by the shipped pipeline's
# deniedTools-absent case; this covers the deniedTools-present branch)
# ---------------------------------------------------------------------------

def test_render_steps_banner_is_additive_when_denied_tools_declared():
    """A step with both deniedTools and deny_groups gets the 'additive' banner
    (issue #523) -- both are authoritative and merged, not deny_groups being
    explanatory-only in deniedTools' shadow."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "generate_docs", REPO_ROOT / "pipeline" / "generators" / "generate_docs.py"
    )
    generate_docs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generate_docs)

    pipeline = {
        "flows": {
            "test-flow": {
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "deniedTools": ["Bash(git push --force*)"],
                        "deny_groups": [
                            {"name": "g", "purpose": "p", "patterns": ["Bash(git reset --hard*)"]}
                        ],
                    }
                ],
            }
        }
    }
    text = generate_docs.render_steps(pipeline)
    assert "additive" in text, (
        "when a step declares deniedTools directly, its deny_groups banner "
        "must say the groups are additive and both are authoritative"
    )
    # And the "Declared prohibitions" column must show both, not just deniedTools.
    assert "Bash(git push --force*)" in text
    assert "Bash(git reset --hard*)" in text


# ---------------------------------------------------------------------------
# path_rules -> deny list injection (issue #996)
# Scenario: read path rule injects editing and writing deny patterns (R1)
# Scenario: none path rule injects reading and searching deny patterns too (R2)
# Scenario: steps without path_rules have an unaffected effective deny list (R5)
# ---------------------------------------------------------------------------

def test_deny_patterns_for_path_rules_read_access():
    """A read path rule injects Edit and Write deny patterns for the governed glob.

    Given path_rules = [{"glob": "standards/**", "access": "read"}],
    _deny_patterns_for_path_rules must return Edit and Write deny patterns
    but no Read, Glob, or Grep patterns.
    """
    rules = [{"glob": "standards/**", "access": "read"}]
    patterns = po._deny_patterns_for_path_rules(rules)
    assert "Edit(*standards/**)" in patterns
    assert "Write(*standards/**)" in patterns
    assert not any(p.startswith("Read(") for p in patterns)
    assert not any(p.startswith("Glob(") for p in patterns)
    assert not any(p.startswith("Grep(") for p in patterns)


def test_deny_patterns_for_path_rules_none_access():
    """A none path rule injects Edit, Write, Read, Glob, and Grep deny patterns.

    Given path_rules = [{"glob": "docs/**", "access": "none"}],
    _deny_patterns_for_path_rules must return all five deny patterns.
    """
    rules = [{"glob": "docs/**", "access": "none"}]
    patterns = po._deny_patterns_for_path_rules(rules)
    assert "Edit(*docs/**)" in patterns
    assert "Write(*docs/**)" in patterns
    assert "Read(*docs/**)" in patterns
    assert "Glob(*docs/**)" in patterns
    assert "Grep(*docs/**)" in patterns


def test_deny_patterns_for_path_rules_write_access_adds_no_patterns():
    """A write path rule adds no deny patterns -- full access, no restriction."""
    rules = [{"glob": "pipeline/**", "access": "write"}]
    assert po._deny_patterns_for_path_rules(rules) == []


def test_deny_patterns_for_path_rules_empty_rules():
    """An empty path_rules list produces an empty deny pattern list."""
    assert po._deny_patterns_for_path_rules([]) == []


def test_deny_patterns_for_path_rules_non_dict_entry_skipped():
    """Non-dict entries in path_rules are skipped without raising."""
    rules = ["not-a-dict", {"glob": "docs/**", "access": "read"}]
    patterns = po._deny_patterns_for_path_rules(rules)
    assert "Edit(*docs/**)" in patterns
    assert "Write(*docs/**)" in patterns


def test_path_rules_read_patterns_injected_into_step_denied_tools():
    """path_rules read rules are injected into the step's denied_tools at load time.

    Scenario: read path rule injects editing and writing deny patterns at step execution time (R1).
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {"extra_allowedTools": []},
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "path_rules": [{"glob": "standards/**", "access": "read"}],
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert "Edit(*standards/**)" in coder.denied_tools
    assert "Write(*standards/**)" in coder.denied_tools
    assert not any(p.startswith("Read(") for p in coder.denied_tools)


def test_path_rules_none_patterns_injected_into_step_denied_tools():
    """path_rules none rules inject all five deny patterns at load time.

    Scenario: none path rule injects reading and searching deny patterns in addition (R2).
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {"extra_allowedTools": []},
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "path_rules": [{"glob": "docs/**", "access": "none"}],
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    for pattern in ("Edit(*docs/**)", "Write(*docs/**)", "Read(*docs/**)", "Glob(*docs/**)", "Grep(*docs/**)"):
        assert pattern in coder.denied_tools, f"expected {pattern!r} in denied_tools"


def test_step_without_path_rules_has_unaffected_deny_list():
    """A step with no path_rules has the same deny list as before this change.

    Scenario: steps without path_rules have an unaffected effective deny list (R5).
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "deniedTools": ["Bash(git push --force*)"],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        # No path_rules declared
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert coder.denied_tools == ["Bash(git push --force*)"], (
        "a step with no path_rules must have the same deny list as before this change"
    )
    assert not any("Edit(" in p or "Write(" in p or "Read(" in p for p in coder.denied_tools)


def test_deny_patterns_for_path_rules_mixed_access_no_duplicates():
    """Mixed-access path_rules in a single step produce correct per-glob patterns with no duplicates.

    Given a list with read, none, and write rules (and a duplicate glob),
    the helper must yield Edit/Write for the read glob, all five for the none
    glob, nothing for the write glob, and deduplicated output overall.
    """
    rules = [
        {"glob": "standards/**", "access": "read"},
        {"glob": "docs/**", "access": "none"},
        {"glob": "pipeline/**", "access": "write"},
        {"glob": "standards/**", "access": "read"},  # duplicate -- must collapse
    ]
    patterns = po._deny_patterns_for_path_rules(rules)

    # read glob: Edit and Write only
    assert "Edit(*standards/**)" in patterns
    assert "Write(*standards/**)" in patterns
    assert "Read(*standards/**)" not in patterns
    assert "Glob(*standards/**)" not in patterns
    assert "Grep(*standards/**)" not in patterns

    # none glob: all five
    assert "Edit(*docs/**)" in patterns
    assert "Write(*docs/**)" in patterns
    assert "Read(*docs/**)" in patterns
    assert "Glob(*docs/**)" in patterns
    assert "Grep(*docs/**)" in patterns

    # write glob: nothing
    assert not any("pipeline/**" in p for p in patterns)

    # no duplicates
    assert len(patterns) == len(set(patterns))


def test_step_with_both_denied_tools_and_path_rules_produces_union():
    """A step that declares both deniedTools and path_rules gets the deduplicated union.

    RV-003: verifies that the _steps_from_flows integration correctly merges
    path_rules-derived patterns with literal deniedTools in a single step.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {"extra_allowedTools": []},
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "deniedTools": ["Bash(git push --force*)"],
                        "path_rules": [{"glob": "standards/**", "access": "read"}],
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert "Bash(git push --force*)" in coder.denied_tools
    assert "Edit(*standards/**)" in coder.denied_tools
    assert "Write(*standards/**)" in coder.denied_tools
    assert coder.denied_tools.count("Bash(git push --force*)") == 1
    assert coder.denied_tools.count("Edit(*standards/**)") == 1


def test_defaults_path_rules_applied_to_step_without_step_level_path_rules():
    """defaults.path_rules patterns are injected into every step, same as defaults.deniedTools.

    RV-001: a step with no step-level path_rules must still receive deny patterns
    from defaults.path_rules.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "path_rules": [{"glob": "docs/**", "access": "none"}],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        # No step-level path_rules
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    for pattern in ("Edit(*docs/**)", "Write(*docs/**)", "Read(*docs/**)", "Glob(*docs/**)", "Grep(*docs/**)"):
        assert pattern in coder.denied_tools, (
            f"defaults.path_rules must inject {pattern!r} even when the step declares no path_rules"
        )


def test_defaults_path_rules_merged_into_agent_path_rules_for_supervision():
    """defaults.path_rules entries are merged into AgentDef.path_rules for supervision.

    RV-001: commit supervision is guarded by agent_def.path_rules; a step with
    no step-level path_rules but with defaults.path_rules must have those rules
    in its path_rules so that supervision is not skipped.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "path_rules": [{"glob": "docs/**", "access": "read"}],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        # No step-level path_rules
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    assert any(
        isinstance(r, dict) and r.get("glob") == "docs/**" and r.get("access") == "read"
        for r in coder.path_rules
    ), "defaults.path_rules entry must be present in AgentDef.path_rules for supervision"


def test_step_level_path_rules_override_defaults_for_same_glob():
    """A step-level path_rules entry for a glob takes precedence over defaults.

    RV-001: when a defaults rule and a step rule share the same glob, the step
    rule wins -- the defaults entry must not be appended, so the step is not
    incorrectly blocked by the more-restrictive defaults access level.
    """
    raw = {
        "budgets": {"max_turns": 10, "max_wall_seconds": 60},
        "defaults": {
            "extra_allowedTools": [],
            "path_rules": [{"glob": "docs/**", "access": "read"}],
        },
        "flows": {
            "test-flow": {
                "description": "d",
                "trigger": {"kind": "issue"},
                "steps": [
                    {
                        "agent": "03_execute/coder",
                        "phase": "03_execute",
                        "trigger": {"label": "create-pr:complete"},
                        "dependencies": [],
                        "human_gate_after": False,
                        "description": "d",
                        "expected_effect": {"commits": True},
                        "path_rules": [{"glob": "docs/**", "access": "write"}],
                    }
                ],
            }
        },
    }
    agents, _ = _load_from_raw(raw)
    coder = next(a for a in agents if a.agent == "03_execute/coder")
    docs_rules = [r for r in coder.path_rules if isinstance(r, dict) and r.get("glob") == "docs/**"]
    assert len(docs_rules) == 1, (
        "step-level rule for 'docs/**' must not be duplicated by defaults entry"
    )
    assert docs_rules[0]["access"] == "write", (
        "step-level write rule for 'docs/**' must take precedence over defaults read"
    )


def test_read_rule_denies_notebook_edit_too():
    """A read or none rule also denies NotebookEdit on the governed path."""
    for access in ("read", "none"):
        patterns = po._deny_patterns_for_path_rules([{"glob": "docs/**", "access": access}])
        assert "NotebookEdit(*docs/**)" in patterns
