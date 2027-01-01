#!/usr/bin/env python
"""Record the golden probe vectors from a *running, trusted* embedding service.

Run this once against the build the index was created with (before swapping runtimes); the
service then compares every later start (and ``research-library doctor``) against the file.
Never overwrites an existing file unless --force: a changed golden file means "the vector
space changed on purpose", which also needs a new index.

    scripts/embedding_golden.py [--url http://127.0.0.1:8610] [--out PATH] [--force]
Reads EMBED_API_KEY from the environment or ~/.config/research-library/secrets.env.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

from agent_native_research_library.config import DEFAULT_SECRETS, load_env_file
from agent_native_research_library.embedding.model import GOLDEN_INPUTS


def main() -> int:
    # Where this host keeps the stack; the same file selection as scripts/site.sh.
    given = os.environ.pop("RAGFLOW_STACK_DIR", None)
    load_env_file(Path(os.environ.get("ANRL_STACK_ENV") or "/etc/anrl/stack.env"))
    site = os.environ.get("RAGFLOW_STACK_DIR")
    if given and site and given != site:
        print("RAGFLOW_STACK_DIR differs from the host's stack file", file=sys.stderr)
        return 2
    stack = site or given or "~/research-library-stack"
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8610")
    ap.add_argument(
        "--out",
        default=f"{stack}/embedding-golden/specter3-golden.json",
    )
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    out = Path(a.out).expanduser()
    if out.exists() and not a.force:
        print(f"{out} exists; refusing to overwrite without --force", file=sys.stderr)
        return 2
    load_env_file(Path(os.environ.get("RESEARCH_LIBRARY_SECRETS", DEFAULT_SECRETS)))
    key = os.environ.get("EMBED_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    http = httpx.Client(timeout=60, trust_env=False)  # a proxy would see the key
    h = http.get(a.url.rstrip("/") + "/healthz").json()
    if h.get("status") not in ("ok",):
        print(f"service not healthy: {h.get('status')}", file=sys.stderr)
        return 3
    items = []
    for role, text in GOLDEN_INPUTS:
        r = http.post(
            a.url.rstrip("/") + "/internal/encode",
            json={"role": role.value, "texts": [text]},
            headers=headers,
        )
        r.raise_for_status()
        vec = r.json()["vectors"][0]
        items.append(
            {"role": role.value, "text": text, "vector": [round(float(x), 6) for x in vec]}
        )
    fp = h["fingerprint"]
    rec = {
        "fingerprint_id": h["fingerprint_id"],
        "model_id": fp["model_id"],
        "revision": fp["revision"],
        "dtype": fp["dtype"],
        "runtime_at_recording": h.get("runtime"),
        "inputs": items,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1))
    out.chmod(0o644)
    print(f"wrote {out} ({len(items)} probes, fingerprint {h['fingerprint_id']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
