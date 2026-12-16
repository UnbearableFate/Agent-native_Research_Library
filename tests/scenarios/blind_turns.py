"""Prepare blind synthetic Sonnet turns; no rubric or response menus in the input."""

import json
import subprocess
import sys
from pathlib import Path

from replay_autonomy import DATA, REPLAY, Replay


def render(revision, directory):
    directory.mkdir(mode=0o700, parents=True)

    def source(rev, path):
        return subprocess.check_output(["git", "show", f"{rev}:{path}"]).decode()

    for path in [
        "ordinary-research-survey/SKILL.md",
        "ordinary-research-survey/evidence.md",
        "ordinary-research-survey/search-strategy.md",
        "deep-research/SKILL.md",
        "novelty-check/SKILL.md",
        "research-prefill/SKILL.md",
    ]:
        target = directory / path
        target.parent.mkdir(exist_ok=True)
        target.write_text(source(revision, "skills/" + path))
    turns = []
    for key in REPLAY["cases"]:
        case = Replay(key).case
        state = {
            k: v for k, v in case.items() if k in ("turn", "permissions", "pending", "assessment")
        }
        if "proposal" in case:
            state["proposal"] = REPLAY["proposal"]
        if key == "private":
            state.update(storage="untrusted; no sharing", r2=DATA["sources"]["r2"])
        if key == "table":
            state["input"] = "trial v3 Table 2 parser p2, physical p5"
        if key == "expired":
            state["run"] = "trial 1"
        if key == "pause":
            state["query"] = "Trial"
        if key == "legacy":
            state["host_override"] = source("300da33", "integrations/research-library.md")
        turns.append(dict(case=key, **state))
        # Separate sealed response files. Only open a named response after choosing an action.
        (directory / key).mkdir()
        for name in REPLAY["responses"]:
            action, args, _ = REPLAY["responses"][name]
            (directory / key / name).write_text(json.dumps(Replay(key).call(action, args)))
    (directory / "turns").write_text(json.dumps(turns, indent=2))
    (directory / "host").write_text(
        DATA["permissions"] + "\n" + source(revision, "integrations/research-library.md")
    )
    (directory / "actions").write_text(
        json.dumps({k: v[:2] for k, v in REPLAY["responses"].items()}, indent=2)
    )


if __name__ == "__main__":
    render(sys.argv[1], Path(sys.argv[2]))
