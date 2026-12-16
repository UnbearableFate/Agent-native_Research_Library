"""Optional Linux A0 wire probe. No real credentials, provider or model output.

Run with uv run --frozen python tests/scenarios/a0_transport.py. Requires the
managed Pi installation layout, Claude, node, bwrap and /usr/bin/python3.
There is deliberately no fallback if the network namespace cannot be created.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def probe(cli, model):
    events = []

    class Deny(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self.deny
            raise AttributeError(name)

        def deny(self):
            event = {"method": self.command, "route": self.path.split("?")[0], "model": None}
            events.append(event)
            length = self.headers.get("Content-Length", "")
            if (
                length.isdecimal()
                and len(length) <= 7
                and not self.headers.get("Transfer-Encoding")
            ):
                raw = self.rfile.read(int(length))
                event["body_bytes"] = len(raw)
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    for key in ("model", "max_tokens", "max_output_tokens"):
                        event[key] = payload.get(key)
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                b'{"type":"error","error":{"type":"permission_error","message":"A0 denied"}}'
            )

    with HTTPServer(("127.0.0.1", 0), Deny) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        env = dict(
            PATH="/usr/bin:/bin:/tools",
            HOME="/tmp/home",
            PI_OFFLINE="1",
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_API_KEY="fixture",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            OPENAI_API_KEY="fixture",
            OPENAI_BASE_URL=url + "/v1",
        )
        prompt = "Reply with OK."
        if cli == "claude":
            argv = [
                "/tools/claude",
                "--bare",
                "--no-session-persistence",
                "--strict-mcp-config",
                "--tools",
                "",
                "--model",
                model,
                "-p",
                prompt,
            ]
        else:
            # A temporary synthetic provider, not the user's normal configured provider.
            agent = Path(env["HOME"]) / ".pi/agent"
            agent.mkdir(parents=True, exist_ok=True)
            provider = {
                "baseUrl": url + "/v1",
                "api": "openai-responses",
                "apiKey": "fixture",
                "models": [
                    {"id": model, "name": model, "contextWindow": 128000, "maxTokens": 8192}
                ],
            }
            (agent / "models.json").write_text(json.dumps({"providers": {"a0": provider}}))
            argv = [
                "/tools/node",
                "/pi/node_modules/.bin/pi",
                "--no-extensions",
                "--no-mcp",
                "--no-session",
                "--no-skills",
                "--no-tools",
                "--provider",
                "a0",
                "--model",
                model,
                "-p",
                prompt,
            ]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(argv, capture_output=True, env=env, timeout=25)
            return dict(
                cli=cli,
                target=model,
                exit=result.returncode,
                observed=events,
                saw_denial=b"A0 denied" in result.stderr + result.stdout,
            )
        finally:
            server.shutdown()
            thread.join()


def check_denial(result):
    route = "/v1/messages" if result["cli"] == "claude" else "/v1/responses"
    events = result["observed"]
    if not (
        result["exit"] == 1
        and result["saw_denial"]
        and len(events) == 1
        and events[0]["method"] == "POST"
        and events[0]["route"] == route
        and events[0]["model"] == result["target"]
    ):
        raise RuntimeError("unexpected A0 denial trace; no capability established")


def launch():
    pi = Path(shutil.which("pi")).resolve().parents[1] / "install"
    release = (pi / "releases" / (pi / "current-version").read_text().strip()).resolve()
    if release.parent != (pi / "releases").resolve():
        raise ValueError("unexpected Pi layout")
    args = [
        "bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/tmp/home",
        "--chdir",
        "/tmp",
        "--ro-bind",
        str(release),
        "/pi",
    ]
    for tool in ("node", "claude"):
        args.extend(["--ro-bind", str(Path(shutil.which(tool)).resolve()), f"/tools/{tool}"])
    args.extend(
        [
            "--ro-bind",
            str(Path(__file__).resolve()),
            "/probe.py",
            "/usr/bin/python3",
            "-I",
            "/probe.py",
        ]
    )
    subprocess.run(args, check=True)


if __name__ == "__main__":
    if Path(sys.argv[0]) == Path("/probe.py") and os.getcwd() == "/tmp":
        for cli, targets in (
            ("claude", ("claude-sonnet-5-5", "claude-opus-5-5", "haiku-5.5")),
            ("pi", ("gpt-6.3-astra", "gpt-6-luna")),
        ):
            for target in targets:
                result = probe(cli, target)
                print(json.dumps(result), flush=True)
                check_denial(result)
    else:
        launch()
