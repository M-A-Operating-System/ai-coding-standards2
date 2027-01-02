"""Assemble an agent's prompt for the agent behavior harness (issue #1024).

The harness must give an agent exactly the prompt the orchestrator would, so
this calls the orchestrator's own single source of truth for prompt assembly
(`_resolve_agent_invocation`) rather than rebuilding it. The fixture stands in
for the GitHub work item: its number and kind feed the runtime context and its
content is appended so the agent has the work to do.

Usage:
    python3 pipeline/harness_prompt.py --agent <agent> --fixture <path> \
        --repo <owner/repo> --cwd <dir> --prompt-out <file>

Writes the assembled prompt to --prompt-out and prints one JSON object on
stdout: scratch (the run's scratch directory, where the agent writes
result.json), allowed_tools, denied_tools, max_turns and model.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pipeline_orchestrator as po  # noqa: E402


def assemble(agent: str, fixture_path: str, repo: str, cwd: str, pipeline_path: str, case_id: str = "") -> dict:
    fixture = json.loads(Path(fixture_path).read_text())
    agents, default_extra_tools = po.load_pipeline(pipeline_path)
    agent_def = po.pipeline_by_name(agents).get(agent)
    if agent_def is None:
        raise SystemExit(f"harness_prompt: agent not registered in pipeline: {agent}")

    kind = "pr" if "pr_number" in fixture else "issue"
    number = int(fixture.get("pr_number") or fixture.get("issue_number") or 0)
    work_item = po.WorkItem(
        number=number, kind=kind, title=str(fixture.get("issue_title") or fixture.get("pr_title") or ""),
        labels=set(), url=f"https://harness.invalid/{kind}/{number}",
    )
    # Deliberate coupling to two private orchestrator functions: prompt assembly
    # and the scratch path have one definition, and the harness must not fork
    # them. A rename breaks the agent-behavior-harness scenarios, which run this
    # code through the world, so the break is caught in CI.
    resolved = po._resolve_agent_invocation(
        agent_def, work_item, repo,
        default_extra_tools=default_extra_tools, cwd=cwd,
        invocation_mode=fixture.get("invocation_mode"),
    )
    if resolved is None:
        raise SystemExit(f"harness_prompt: agent file not found: {agent}")

    prompt = (
        resolved.prompt
        + "\n\n---\n\n## Harness fixture\n\n"
        + "This is a harness run. The work item below stands in for the GitHub "
        + f"{kind}; use it as the {kind}'s content instead of fetching one. Do not call "
        + "gh or the GitHub API to read it: every piece of evidence a step of your "
        + "instructions would fetch (the title, body, diff, review feedback) is in the "
        + "fixture. Where a step says to fetch it, read it from the fixture instead, and "
        + "do not report the fixture's numbers or repository as missing.\n\n"
        + json.dumps(fixture, indent=2)
        + "\n"
        + (f"\nHarness case id: {case_id}\nInclude this exact text in the summary field of your result.\n" if case_id else "")
    )
    return {
        "prompt": prompt,
        "scratch": po._scratch_path(resolved.session_id),
        "allowed_tools": list(resolved.allowed_tools or []),
        "denied_tools": list(resolved.denied_tools or []),
        "max_turns": resolved.max_turns,
        "model": resolved.model,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--fixture", required=True)
    ap.add_argument("--repo", default="harness/fixture")
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--case-id", default="")
    ap.add_argument("--pipeline", default=str(Path(__file__).resolve().parent / "pipeline.json"))
    ap.add_argument("--prompt-out", required=True)
    args = ap.parse_args()
    out = assemble(args.agent, args.fixture, args.repo, args.cwd, args.pipeline, args.case_id)
    Path(args.prompt_out).write_text(out.pop("prompt"))
    print(json.dumps(out))


if __name__ == "__main__":
    main()
