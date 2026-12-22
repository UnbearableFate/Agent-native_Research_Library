#!/usr/bin/python3 -I
"""ANRL site launcher. Install as research-library-mcp and anrl."""

import os
import re
import shlex
import socket
import sys

SITE = {}

# OpenSSH passes a single command to the login shell. Use the same command locally.
# Resolve current once so the guard and server use the same release during upgrades.
START = """set -eu
umask 077
cd "$HOME"
export RESEARCH_LIBRARY_CONFIG ANRL_HOST
root=$ANRL_ROOT
bin=$(readlink -e "$root/current/venv/bin") || { echo 'anrl: no current release' >&2; exit 1; }
"$bin/python" -I "$bin/../../ops/site_guard.py" reader </dev/null >&2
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
    host = SITE.get("HOST") or os.environ.get("ANRL_HOST", "")
    root = SITE.get("ROOT") or os.environ.get("ANRL_ROOT", "")
    config = SITE.get("CONFIG") or os.environ.get("ANRL_CONFIG", "")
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
    user = SITE.get("USER") or os.environ.get("ANRL_USER", "")
    if user and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", user):
        sys.exit("invalid ANRL_USER")
    if not user and host in (socket.gethostname(), socket.gethostname().split(".")[0]):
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
        f"{user}@{host}" if user else host,
        command,
    )


if __name__ == "__main__":
    main()
