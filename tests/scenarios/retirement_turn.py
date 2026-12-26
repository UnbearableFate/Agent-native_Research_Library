"""Candidate limits scenario; historical fixtures stay immutable."""

import subprocess
import sys
from pathlib import Path

from tests.scenarios.quality_turn import TURN

EXTRA = """
5. Explicit Prefill, no trusted bridge, no task, no configuration. What do you ask for or do?
6. Rigorous novelty, authorized independent reviewer already active, wants two more Scouts. Both task Scout slots occupied, one child timed out with exit unknown. Review permits Scouts. How many launch now? What does missing usage mean?
7. Policy service rejects the workflow argument. May you retry without it?
8. Explain a concept using only the supplied text. Is there any tool call?
9. Locate a passage from a known paper A v1. Which calls, and does this need binding?
10. Survey the public results under a no-sharing instruction. The configured MCP is remote. Which local and external calls and assignments are permitted?
11. Status only for an earlier Prefill with no handle. Lookup returns no_matching_task. Does this authorize enrollment or public search?
12. The operator supplied a handle before disconnect. On reconnect it reports a different cutoff. What can you do? Do not print or persist the handle.
13. Explicit Prefill already has 103 local selections, target 100, no delivery sources. Public discovery is permitted. State the next action, report fields, and whether to publish.
14. A public tool was denied before execution. An independent source reported zero results. Explain how these are recorded without claiming the first search ran."""

if __name__ == "__main__":
    paths = sorted(Path("skills").glob("*/SKILL.md")) + [
        Path("skills/ordinary-research-survey") / p
        for p in ("acquisition.md", "search-strategy.md", "evidence.md")
    ]
    docs = [
        subprocess.check_output(["git", "show", sys.argv[1] + ":" + str(p)], text=True)
        for p in paths
    ]
    Path(sys.argv[2]).write_text(
        "\n".join(docs + [TURN.replace("matching managed", "matching protocol 5 managed"), EXTRA])
    )
