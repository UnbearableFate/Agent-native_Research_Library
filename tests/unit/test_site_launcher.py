import os
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest

INTEGRATIONS = Path(__file__).resolve().parents[2] / "integrations"
LAUNCH = INTEGRATIONS / "site_launcher.py"


def test_install(tmp_path):
    def install():
        subprocess.run(
            [INTEGRATIONS / "install-site.sh"],
            env={**os.environ, "HOME": str(tmp_path)},
            check=True,
        )

    target = tmp_path / "release"
    target.write_text("release")
    entry = tmp_path / ".local/bin/research-library-mcp"
    entry.parent.mkdir(parents=True)
    entry.symlink_to(target)
    with pytest.raises(subprocess.CalledProcessError):
        install()
    assert entry.is_symlink()
    entry.unlink()
    install()
    install()
    assert target.read_text() == "release"
    assert entry.read_bytes() == LAUNCH.read_bytes()
    cli = entry.with_name("anrl")
    for launcher in (cli, entry):
        assert launcher.read_bytes() == LAUNCH.read_bytes()
        assert launcher.stat().st_mode & 0o777 == 0o700
    cli.write_text("unmanaged")
    with pytest.raises(subprocess.CalledProcessError):
        install()
    assert cli.read_text() == "unmanaged"


@pytest.mark.parametrize("args", [[], ["worker"], ["--config", "x", "search"]])
def test_reject_cli(monkeypatch, args):
    main = runpy.run_path(str(LAUNCH))["main"]
    monkeypatch.setattr(sys, "argv", ["anrl", *args])
    monkeypatch.setattr(os, "execl", lambda *_: pytest.fail("unexpected launch"))
    with pytest.raises(SystemExit, match="usage"):
        main()


@pytest.mark.parametrize("host", ["archive.example", "workstation"])
@pytest.mark.parametrize(
    "name,args",
    [
        ("research-library-mcp", ["--profile", "core", "--profile", "research"]),
        ("anrl", ["search", "x' $(exit 42); \n*", "--local-only"]),
    ],
)
def test_route(tmp_path, monkeypatch, host, name, args):
    main = runpy.run_path(str(LAUNCH))["main"]
    monkeypatch.setenv("ANRL_HOST", "archive")
    monkeypatch.setenv("ANRL_CONFIG", "/etc/site/library.yaml")
    monkeypatch.setenv("ANRL_ROOT", "/srv/published")
    monkeypatch.setattr(socket, "gethostname", lambda: host)
    monkeypatch.setattr(sys, "argv", [name, *args])
    calls = []
    monkeypatch.setattr(os, "execl", lambda *cmd: calls.append(cmd) or sys.exit(255))
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 255 and len(calls) == 1
    cmd = calls[0]
    if host == "workstation":
        assert cmd[:3] == ("/usr/bin/ssh", "ssh", "-T") and cmd[-2] == "archive"
        assert "-oBatchMode=yes" in cmd and "-oStrictHostKeyChecking=yes" in cmd
    else:
        assert cmd[:-1] == ("/bin/sh", "sh", "-c")

    # Exercise the actual quoted command against a fake release and a failing guard.
    current = tmp_path / "published/current"
    root = current.with_name("release") / "venv/bin"
    root.mkdir(parents=True)
    current.symlink_to(root.parent.parent)
    python = root / "python"
    python.write_text("""#!/bin/sh
case "$2" in */site_guard.py) cat; echo guard; exit "$(cat guard-status)";; esac
printf '%s\\0' "$@" "$RESEARCH_LIBRARY_CONFIG" "${RESEARCH_LIBRARY_SECRETS-unset}"
cat
""")
    python.chmod(0o700)

    def execute(guard):
        (tmp_path / "guard-status").write_text(str(guard))
        assert 'HOME="${HOME:?}"' in cmd[-1]
        return subprocess.run(
            ["/bin/sh", "-c", cmd[-1].replace("/srv/published", str(current.parent))],
            input=b"stdio",
            capture_output=True,
            env={
                "HOME": str(tmp_path),
                "RESEARCH_LIBRARY_CONFIG": "bad",
                "RESEARCH_LIBRARY_SECRETS": "bad",
            },
        )

    failed = execute(9)
    assert failed.returncode == 9 and not failed.stdout
    ok = execute(0)
    assert ok.returncode == 0 and ok.stderr == b"guard\n"
    program = "research-library" if name == "anrl" else name
    assert ok.stdout.decode().split("\0") == [
        "-I",
        str(root / program),
        *args,
        "/etc/site/library.yaml",
        "unset",
        "stdio",
    ]
    current.unlink()
    missing = execute(0)
    assert missing.returncode and b"no current release" in missing.stderr
