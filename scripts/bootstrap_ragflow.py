#!/usr/bin/env python3
"""One-time, idempotent RAGFlow bootstrap: library user, API key, model providers.

    LIB_ENABLE_REGISTER=1 scripts/stack.sh up      # registration is closed by default
    uv run python scripts/bootstrap_ragflow.py
    # then set LIB_ENABLE_REGISTER=0 in compose/ragflow.env and `scripts/stack.sh up` again.

What it does (each step is skipped when already done; ``--check`` only verifies):
  1. registers the service user (random password, stored 0600 in secrets.env)
  2. creates an API key        -> RAGFLOW_API_KEY in secrets.env
  3. adds the SPECTER3 embedding provider instance (OpenAI-API-Compatible -> embedding adapter)
  4. adds the MinerU provider instance

Secrets are read from / written to ~/.config/research-library/secrets.env only; nothing secret
is printed. Requires EMBED_API_KEY and MINERU_API_KEY to exist there already (stack.sh creates
them on first `up`).
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

import httpx

SECRETS = Path(
    os.environ.get("RESEARCH_LIBRARY_SECRETS", "~/.config/research-library/secrets.env")
).expanduser()
API = os.environ.get("LIB_RAGFLOW_API", "http://127.0.0.1:19380/api/v1")
EMAIL = os.environ.get("LIB_RAGFLOW_EMAIL", "library@research-library.local")
EMBED_URL = os.environ.get("LIB_EMBED_URL_FROM_RAGFLOW", "http://embedding:8610/v1")
MINERU_URL = os.environ.get("LIB_MINERU_URL_FROM_RAGFLOW", "http://mineru:8000")
MODEL = "allenai/specter3-base"


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if SECRETS.is_file():
        for line in SECRETS.read_text().splitlines():
            if line.strip() and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
    return out


def save_env(key: str, value: str) -> None:
    SECRETS.parent.mkdir(parents=True, exist_ok=True)
    lines = SECRETS.read_text().splitlines() if SECRETS.is_file() else []
    lines = [ln for ln in lines if not ln.startswith(f"{key}=")] + [f"{key}={value}"]
    tmp = SECRETS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, SECRETS)


def check(r: httpx.Response, what: str) -> dict:
    r.raise_for_status()
    body = r.json()
    if body.get("code") not in (0, None):
        raise SystemExit(f"{what}: RAGFlow error code {body.get('code')}: {body.get('message')}")
    return body


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--check", action="store_true", help="verify only; change nothing")
    args = ap.parse_args()
    env = load_env()
    http = httpx.Client(timeout=30, trust_env=False)  # a proxy would see the credentials
    todo: list[str] = []

    key = env.get("RAGFLOW_API_KEY")
    if not key:
        todo.append("register user + create API key")
        if args.check:
            print("MISSING: RAGFLOW_API_KEY")
            return 1
        pw = secrets.token_urlsafe(24)
        r = http.post(f"{API}/users", json={"email": EMAIL, "password": pw, "nickname": "library"})
        if r.status_code >= 400 or r.json().get("code") not in (0, None):
            print(
                "registration failed (is LIB_ENABLE_REGISTER=1 and the stack restarted?)",
                file=sys.stderr,
            )
            return 2
        token = r.headers.get("Authorization")
        if not token:
            print("registration returned no Authorization header", file=sys.stderr)
            return 2
        save_env("RAGFLOW_USER_PASSWORD", pw)  # lets an operator log in to the web UI
        t = check(
            http.post(
                f"{API}/system/tokens",
                headers={"Authorization": token},
                json={"name": "research-library"},
            ),
            "create token",
        )
        key = t["data"]["token"]
        save_env("RAGFLOW_API_KEY", key)
        print("created API key (stored in secrets.env)")
    auth = {"Authorization": f"Bearer {key}"}

    def instances(provider: str) -> list[str]:
        r = http.get(f"{API}/providers/{provider}/instances", headers=auth)
        if r.status_code >= 400:
            return []
        return [i["instance_name"] for i in r.json().get("data") or []]

    plan = [
        (
            "OpenAI-API-Compatible",
            "specter3",
            {
                "api_key": env.get("EMBED_API_KEY", ""),
                "base_url": EMBED_URL,
                "model_info": [
                    {"model_name": MODEL, "model_type": ["embedding"], "max_tokens": 4096}
                ],
            },
        ),
        (
            "MinerU",
            "local",
            {
                "api_key": env.get("MINERU_API_KEY", ""),
                "base_url": MINERU_URL,
                "model_info": [
                    {"model_name": "MinerU-model", "model_type": ["ocr"], "max_tokens": 8192}
                ],
            },
        ),
    ]
    rc = 0
    for provider, name, body in plan:
        if name in instances(provider):
            print(f"ok: {provider}/{name}")
            continue
        if args.check:
            print(f"MISSING: {provider}/{name}")
            rc = 1
            continue
        if not body["api_key"]:
            print(f"cannot add {provider}/{name}: API key missing in secrets.env", file=sys.stderr)
            return 2
        check(
            http.put(f"{API}/providers", headers=auth, json={"provider_name": provider}),
            f"enable {provider}",
        )
        check(
            http.post(
                f"{API}/providers/{provider}/instances",
                headers=auth,
                json={"instance_name": name, **body},
            ),
            f"add {provider}/{name}",
        )
        print(f"added: {provider}/{name}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
