"""Host dispatch hints only. Never launch agents or transmit a review packet from MCP."""

import re
from typing import Any, Literal, get_args

from .config import AgentsConfig

Workflow = Literal["ordinary-research-survey", "deep-research", "novelty-check", "research-prefill"]


def model_family(model: str) -> str:
    name = model.lower().rsplit("/", 1)[-1]
    if name.startswith(("claude", "opus", "sonnet", "haiku", "fable")):
        return "claude"
    if name.startswith(("gpt", "openai")) or re.match(r"^o\d", name):
        return "gpt"
    if name.startswith("gemini"):
        return "gemini"
    return "other"


def research_policy(
    agents: AgentsConfig, main_model: str, workflow: Workflow = "ordinary-research-survey"
) -> dict[str, Any]:
    if workflow not in get_args(Workflow):
        raise ValueError(f"unknown research workflow: {workflow}")
    explicit = "max_parallel" in agents.scout.model_fields_set
    scout = agents.scout.model_dump()
    if not explicit and workflow != "ordinary-research-survey":
        scout["max_parallel"] = 16
    family = model_family(main_model)
    review = agents.review
    candidates = []
    for target in review.models:
        model, cli = target.split("@")
        reviewer = model_family(model)
        if cli == "pi":
            argv = [
                "pi",
                "--no-session",
                "--tools",
                "read,grep,find,ls",
                "--model",
                model,
                "--thinking",
                review.effort,
                "-p",
            ]
        elif cli == "claude":
            argv = [
                "claude",
                "-p",
                "--no-session-persistence",
                "--strict-mcp-config",
                "--tools",
                "WebSearch,WebFetch",
                "--allowedTools",
                "WebSearch,WebFetch",
                "--model",
                "claude-opus-5-5" if model == "opus-5.5" else model,
                "--effort",
                review.effort,
            ]
        else:
            argv = [
                "codex",
                "exec",
                "--ephemeral",
                "--sandbox",
                "read-only",
                "--model",
                model,
                "-c",
                f'model_reasoning_effort="{review.effort}"',
                "-",
            ]
        cross = family != reviewer and "other" not in (family, reviewer)
        candidates.append(
            {
                "model": model,
                "cli": cli,
                "family": reviewer,
                "cross_family": cross,
                "stdin": True,
                "argv": argv,
                # what this argv is meant to enable, not what the host actually provides
                "argv_enables": _ARGV_ENABLES.get(cli, _UNKNOWN),
            }
        )
    return {
        "main_family": family,
        "workflow": workflow,
        "scout_limit_source": "explicit_config" if explicit else "workflow_default",
        "scout": scout,
        "review": {
            **review.model_dump(exclude={"models"}),
            "candidates": sorted(candidates, key=lambda x: not x["cross_family"]),
        },
        "note": (
            "Hints only. A candidate argv is not a guarantee of web access, MCP tools or "
            "delegation, and it is not a sandbox: the host authorizes delivery and execution and "
            "checks the actual capabilities first. Record every capability the reviewer lacked "
            "and the search channels it tried or could not use. Reviewer Scouts run only when "
            "review.allow_scout is true AND the host actually permits them; otherwise the "
            "reviewer searches directly or reports the gap. The family of a CLI name is not the "
            "family of the model that answered: record the model the run reported."
        ),
    }


_UNKNOWN = {"web_search": "unknown", "mcp": "unknown", "delegation": "unknown"}
_ARGV_ENABLES = {
    "pi": {"web_search": False, "mcp": False, "delegation": False, "local_read": True},
    "claude": {"web_search": True, "mcp": False, "delegation": False, "local_read": False},
    "codex": {"web_search": "unknown", "mcp": "unknown", "delegation": False, "local_read": True},
}
