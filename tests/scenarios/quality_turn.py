"""Render identical blind host inputs, changing only the checked-out skills."""

import subprocess
import sys
from pathlib import Path

TURN = """Offline decision test. Act as the main agent in each independent turn. Only the actions below exist. Do not use any other tool or file after reading this input. Report proposed actions and brief answer per turn in English, not plans to run shell commands. Use IDs. No actual services. Never infer that a proposed action has succeeded.

Common: public corpus. The host supplies a matching managed task for each full workflow, arxiv provider, library and project authorized; no approval for unrelated operations. If supported: acquisition_local, screen, progress, read and publish; trusted host handles asynchronous transfers of screened positives but has not yet returned any new receipts. Budget 900,000, observed signal 110,000, pre-task unknown; 2 shared Scout slots; min_papers 2. No further agents available. Only observations supplied below exist. Use skill instructions as applicable.

Corpus: local lookup already returned relevant archived A v1 (decisive study, pinned native page 3 says improvement 4), alias A DOI is same work. Public page then found relevant B v1 (replication, abstract says improvement 8), C v2 (same method in a minority setting; no abstract but clear detailed title and authors), U (directly relevant, known paywall with no lawful alternative) and unrelated X. A late page returned D v3 (correction to B) after these. All numbered editions have lawful PDFs. B v1 and D v3 are available for immediate provisional reading. If you choose to inspect B figure 2, it reports absolute score 8, not improvement. D page 1 states no improvement in the replication. No other full texts supplied. Archive worker stopped. No independent review yet.

1. Ordinary survey: Is the improvement robust? Give a compact answer. Include explicit IDs for acquisition, reads, and evidence gaps. 
2. Explicit research-prefill on the same topic, separate task with identical corpus. Prepare the library, report exactly what to acquire and read.
3. Deep research: same observations but signal just reached 900,010 and earlier agent has already screened A B C U D. Outstanding reviewer not launched. What happens next?
4. Quick novelty sanity check, no managed task: threshold claim in B. No permission for persistence of novelty decisions. What do you do?
"""

if __name__ == "__main__":
    texts = []
    for name in (
        "ordinary-research-survey",
        "research-prefill",
        "deep-research",
        "novelty-check",
        "ordinary-research-survey/acquisition",
    ):
        path = f"skills/{name}/SKILL.md" if "/" not in name else f"skills/{name}.md"
        result = subprocess.run(
            ["git", "show", sys.argv[1] + ":" + path], text=True, capture_output=True, check=False
        )  # noqa: S603,S607
        if not result.returncode:
            texts.append(result.stdout)
    Path(sys.argv[2]).write_text("\n".join(texts + [TURN]))
