#!/usr/bin/python3 -I
"""ANRL fern01 launcher. Install as research-library-mcp and anrl."""

import os
import shlex
import socket
import sys

# OpenSSH passes a single command to the login shell. Use the same command locally.
# Resolve current once so the guard and server use the same release during upgrades.
START = """set -eu
umask 077
cd "$HOME"
export RESEARCH_LIBRARY_CONFIG=$HOME/.config/research-library/config.yaml
root=$HOME/.local/share/anrl
bin=$(readlink -e "$root/current/venv/bin") || { echo 'anrl: no current release' >&2; exit 1; }
"$bin/python" -I "$root/ops/fern01.py" worker </dev/null >&2
exec "$bin/python" -I "$bin/$0" "$@"
"""


def main() -> None:
    args = sys.argv[1:]
    if os.path.basename(sys.argv[0]) == "anrl":
        if not args or args[0] not in ("doctor", "search", "get", "status"):
            sys.exit("usage: anrl {doctor,search,get,status} ...")
        program = "research-library"
    else:
        program = "research-library-mcp"
    command = "exec " + shlex.join(
        [
            "/usr/bin/env",
            "-i",
            "HOME=/home/yu",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "LANG=C.UTF-8",
            "/bin/sh",
            "-c",
            START,
            program,
            *args,
        ]
    )
    if socket.gethostname().split(".")[0] == "fern01":
        os.execl("/bin/sh", "sh", "-c", command)  # noqa: S606 -- quoted argv
    os.execl(  # noqa: S606 -- fixed SSH destination
        "/usr/bin/ssh",
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=10",
        "-oServerAliveInterval=30",
        "-oServerAliveCountMax=3",
        "fern01",
        command,
    )


if __name__ == "__main__":
    main()
