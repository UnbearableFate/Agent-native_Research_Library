"""Audit a host's ordered JSONL lifecycle log. Never dispatch or infer missing exits."""

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_native_research_library.config import AgentsConfig
from agent_native_research_library.research_policy import Workflow, research_policy


def audit(
    events: list[dict[str, Any]], workflow: Workflow, capacity: int, agents: AgentsConfig
) -> dict[str, Any]:
    policy = research_policy(agents, "unknown", workflow)
    limit = min(capacity, policy["scout"]["max_parallel"])
    if capacity < 0 or not events:
        raise ValueError("need a nonnegative host capacity and nonempty log")
    peak: Counter[str] = Counter()
    live: dict[str, str] = {}
    seen = set()
    reviewing = False
    waits = 0
    previous = None
    for n, event in enumerate(events, 1):
        at = datetime.fromisoformat(event["at"])
        if at.tzinfo is None or (previous and at < previous):
            raise ValueError(f"{n}: require ordered absolute timestamps")
        previous = at
        action, caller, key = event["action"], event["caller"], event["id"]
        if not isinstance(key, str) or not key.strip() or caller not in ("main", "reviewer"):
            raise ValueError(f"{n}: invalid assignment")
        if caller == "reviewer":
            if (
                "main" in live.values()
                or workflow in ("ordinary-research-survey", "research-prefill")
                or not policy["review"]["allow_scout"]
            ):
                raise ValueError(f"{n}: reviewer pool not permitted")
            reviewing = True
        elif reviewing:
            raise ValueError(f"{n}: main pool reopened during review")
        if action in ("launch", "wait"):
            if key in seen:
                raise ValueError(f"{n}: duplicate assignment")
            if action == "wait":
                waits += 1
                continue
            seen.add(key)
            live[key] = caller
            if len(live) > limit:
                raise ValueError(f"{n}: exceeds capacity {limit}")
            peak[caller] = max(peak[caller], len(live))
        elif live.get(key) != caller:
            raise ValueError(f"{n}: unknown owner")
        elif action in ("completed", "cancelled"):
            del live[key]
        elif action != "timeout":
            raise ValueError(f"{n}: unknown lifecycle event")
    return {
        "workflow": workflow,
        "limit": limit,
        "peak": dict(peak),
        "waits": waits,
        "launches": len(seen),
        "unresolved": sorted(live),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow")
    parser.add_argument("capacity", type=int)
    parser.add_argument("log", type=Path)
    parser.add_argument(
        "--override", type=int, help="Explicit agents.scout.max_parallel, if configured"
    )
    args = parser.parse_args()
    agents = AgentsConfig.model_validate(
        {} if args.override is None else {"scout": {"max_parallel": args.override}}
    )
    result = audit(
        [json.loads(line) for line in args.log.read_text().splitlines()],
        args.workflow,
        args.capacity,
        agents,
    )
    print(json.dumps(result))
    if result["unresolved"]:
        raise SystemExit(1)
