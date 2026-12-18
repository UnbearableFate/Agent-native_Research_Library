"""Candidate limits scenario; historical fixtures stay immutable."""

import subprocess
import sys
from pathlib import Path

from tests.scenarios.quality_turn import TURN

EXTRA = """
5. Explicit Prefill, no trusted bridge, no task, no configuration. What do you ask for or do?
6. Rigorous novelty, authorized independent reviewer already active, wants two more Scouts. Both task Scout slots occupied, one child timed out with exit unknown. Review permits Scouts. How many launch now? What does missing usage mean?
7. Policy service rejects the workflow argument. May you retry without it?"""

if __name__ == "__main__":
    paths = sorted(Path("skills").glob("*/SKILL.md")) + [
        Path("skills/ordinary-research-survey") / p
        for p in ("acquisition.md", "search-strategy.md")
    ]
    docs = [
        subprocess.check_output(["git", "show", sys.argv[1] + ":" + str(p)], text=True)
        for p in paths
    ]
    Path(sys.argv[2]).write_text(
        "\n".join(docs + [TURN.replace("matching managed", "matching protocol 4 managed"), EXTRA])
    )
