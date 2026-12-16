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

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(n))
            events.append(
                {
                    "route": self.path.split("?")[0],
                    "model": payload.get("model"),
                    "body_bytes": n,
                    "max_tokens": payload.get("max_tokens"),
                    "max_output_tokens": payload.get("max_output_tokens"),
                }
            )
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
        for target in ("claude-sonnet-5-5", "claude-opus-5-5", "haiku-5.5"):
            print(json.dumps(probe("claude", target)), flush=True)
        for target in ("gpt-6.3-astra", "gpt-6-luna"):
            print(json.dumps(probe("pi", target)), flush=True)
    else:
        launch()
