"""Host dispatch hints only. Never launch agents or transmit a review packet from MCP."""

import re
from typing import Any

from .config import AgentsConfig


def model_family(model: str) -> str:
    name = model.lower().rsplit("/", 1)[-1]
    if name.startswith(("claude", "opus", "sonnet", "haiku", "fable")):
        return "claude"
    if name.startswith(("gpt", "openai")) or re.match(r"^o\d", name):
        return "gpt"
    if name.startswith("gemini"):
        return "gemini"
    return "other"


def research_policy(agents: AgentsConfig, main_model: str) -> dict[str, Any]:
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
            }
        )
    return {
        "main_family": family,
        "scout": agents.scout.model_dump(),
        "review": {
            **review.model_dump(exclude={"models"}),
            "candidates": sorted(candidates, key=lambda x: not x["cross_family"]),
        },
    }
