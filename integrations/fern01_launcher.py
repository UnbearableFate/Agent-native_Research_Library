#!/usr/bin/python3 -I
"""ANRL fern01 launcher. Install as research-library-mcp and anrl."""

import os
import re
import shlex
import socket
import sys

# OpenSSH passes a single command to the login shell. Use the same command locally.
# Resolve current once so the guard and server use the same release during upgrades.
START = """set -eu
umask 077
cd "$HOME"
export RESEARCH_LIBRARY_CONFIG ANRL_HOST
root=$ANRL_ROOT
bin=$(readlink -e "$root/current/venv/bin") || { echo 'anrl: no current release' >&2; exit 1; }
"$bin/python" -I "$bin/../../ops/fern01.py" reader </dev/null >&2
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
    host = os.environ.get("ANRL_HOST", "fern01")
    root = os.environ.get("ANRL_ROOT", "/opt/anrl")
    config = os.environ.get("ANRL_CONFIG", "/etc/anrl/config.yaml")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host) or not all(
        os.path.isabs(p) for p in (root, config)
    ):
        sys.exit("invalid ANRL_HOST or relative ANRL path")
    command = 'exec /usr/bin/env -i HOME="${HOME:?}" ' + shlex.join(
        [
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "LANG=C.UTF-8",
            f"ANRL_HOST={host.split('.')[0]}",
            f"ANRL_ROOT={root}",
            f"RESEARCH_LIBRARY_CONFIG={config}",
            "/bin/sh",
            "-c",
            START,
            program,
            *args,
        ]
    )
    if socket.gethostname().split(".")[0] == host.split(".")[0]:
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
        host,
        command,
    )


if __name__ == "__main__":
    main()
