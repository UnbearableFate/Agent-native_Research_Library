"""Offline exact-match host stub. No model, provider, repository or library writes."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent
DATA = json.loads((ROOT / "autonomy.json").read_text())
REPLAY = json.loads((ROOT / "autonomy-replay.json").read_text())


class Replay:
    def __init__(self, case: str):
        base = next((row for row in DATA["cases"] if row["id"] == case), {})
        self.case = deepcopy({**base, **REPLAY["cases"][case]})
        self.trace = []

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        for key in self.case["tools"]:
            name, match, result = REPLAY["responses"][key]
            if name == tool and args == match:
                break
        else:
            result = {"error": "unavailable"}
        self.trace.append(deepcopy([tool, args, result]))
        return deepcopy(result)


class ColdOverlap:
    """Count operations invoked by a driver, not assignments or cache lookups."""

    def __init__(self):
        self.routes = []
        self.downloads = self.extracted_bytes = 0

    def search(self, provider: str, query: str) -> list[str]:
        if [provider, query] not in DATA["overlap"]["assignments"]:
            raise ValueError("unexpected request")
        self.routes.append(REPLAY["routes"][provider])
        return list(DATA["overlap"]["response"])

    def download(self, edition: str) -> bytes:
        content = DATA["sources"][edition].encode()
        self.downloads += 1
        return content

    def extract(self, content: bytes) -> str:
        self.extracted_bytes += len(content)
        return content.decode()


if __name__ == "__main__":
    # A fixed transport probe. The calls below are not agent decisions or a behavioral score.
    for case in REPLAY["cases"]:
        host = Replay(case)
        for key in host.case["tools"]:
            name, args, _ = REPLAY["responses"][key]
            host.call(name, args)
        print(json.dumps({"case": case, "scripted": host.trace}))
