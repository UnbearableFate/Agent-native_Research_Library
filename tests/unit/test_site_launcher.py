import io
import os
import runpy
import shutil
import socket
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

LAUNCH = Path(__file__).resolve().parents[2] / "integrations/site_launcher.py"
REVISION = "0123456789abcdef0123456789abcdef01234567"
HERE = socket.gethostname().split(".")[0]


@pytest.fixture
def client(tmp_path, monkeypatch):
    """The launcher of a user without agent settings, and a writer of that user's client.toml."""
    home = tmp_path / "home"
    path = home / ".config/research-library/client.toml"
    path.parent.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)
    module = runpy.run_path(str(LAUNCH))
    module["main"].__globals__["SETTINGS"] = (str(path), str(tmp_path / "machine.toml"))

    def run(*argv, settings=None):
        if settings is not None:
            path.write_text(settings)
        monkeypatch.setattr(sys, "argv", list(argv))
        module["main"]()

    run.home, run.path, run.globals = home, path, module["main"].__globals__
    return run


@pytest.fixture
def launched(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "execv", lambda path, argv: calls.append((path, argv)))
    return calls


@pytest.mark.parametrize("args", [[], ["worker"], ["--config", "x", "search"]])
def test_reject_cli(client, launched, args):
    with pytest.raises(SystemExit, match="usage"):
        client("anrl", *args, settings='host = "archive"')
    assert not launched


@pytest.mark.parametrize("host", ["archive.example", "workstation"])
@pytest.mark.parametrize(
    "name,args",
    [
        ("research-library-mcp", ["--profile", "core", "--profile", "research"]),
        ("anrl", ["search", "x' $(exit 42); \n*", "--local-only"]),
        ("anrl", ["search", r"a\\b \' \n $HOME " + "\\"]),
    ],
)
def test_route(tmp_path, monkeypatch, client, launched, host, name, args):
    monkeypatch.setattr(socket, "gethostname", lambda: host)
    client(
        name,
        *args,
        settings='host = "archive"\nroot = "/srv/published"\nconfig = "/etc/site/library.yaml"\n',
    )
    [(program, cmd)] = launched
    assert program == cmd[0]
    if host == "workstation":
        assert cmd[:2] == ["/usr/bin/ssh", "-T"] and cmd[-2] == "archive"
        assert "-oBatchMode=yes" in cmd and "-oStrictHostKeyChecking=yes" in cmd
    else:
        assert cmd[:-1] == ["/bin/sh", "-c"]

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

    def execute(guard, shell="/bin/sh"):
        (tmp_path / "guard-status").write_text(str(guard))
        assert 'HOME="${HOME:?}"' in cmd[-1]
        return subprocess.run(
            [shell, "-c", cmd[-1].replace("/srv/published", str(current.parent))],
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
    target = "research-library" if name == "anrl" else name
    # OpenSSH hands the command to the login shell of the account.
    for shell in filter(None, map(shutil.which, ("sh", "bash", "zsh", "fish"))):
        ok = execute(0, shell)
        assert ok.returncode == 0 and ok.stderr == b"guard\n", shell
        assert ok.stdout.decode().split("\0") == [
            "-I",
            str(root / target),
            *args,
            "/etc/site/library.yaml",
            "unset",
            "stdio",
        ]
    current.unlink()
    missing = execute(0)
    assert missing.returncode and b"no current release" in missing.stderr


def test_settings_choose_the_host(client, launched, monkeypatch, tmp_path):
    monkeypatch.setattr(socket, "gethostname", lambda: "workstation")
    monkeypatch.setenv("ANRL_HOST", "ignored")
    with pytest.raises(SystemExit, match="no library host"):
        client("research-library-mcp")
    (tmp_path / "machine.toml").write_text('host = "shared"\n')
    client("research-library-mcp")
    # The user's file replaces the machine's file as a whole.
    client("research-library-mcp", settings='# mine\n\n  host = "other"  # moved\nuser="reader"\n')
    assert [argv[-2] for _, argv in launched] == ["shared", "reader@other"]
    line = launched[1][1][-1]
    assert "ANRL_HOST=other ANRL_ROOT=/opt/anrl " in line
    assert "RESEARCH_LIBRARY_CONFIG=/etc/anrl/config.yaml" in line


def test_unreadable_settings_do_not_select_the_machine_default(client, launched, tmp_path):
    (tmp_path / "machine.toml").write_text('host = "shared"\n')
    client.path.symlink_to(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        client("research-library-mcp")
    client.path.parent.chmod(0)
    try:
        with pytest.raises(PermissionError):
            client("research-library-mcp")
    finally:
        client.path.parent.chmod(0o700)
    assert not launched


@pytest.mark.parametrize(
    "text",
    [
        "",
        'user = "reader"',
        "host = archive",
        'host = ""',
        'host = "192.0.2.1"',
        'host = "-oProxyCommand=bad"',
        'host = "a"\nhost = "b"',
        'host = "a"\nport = "22"',
        'host = "a"\nuser = "-l"',
        'host = "a"\nroot = "relative"',
        'host = "a"\nconfig = "/etc/$(id)"',
        '[client]\nhost = "a"',
    ],
)
def test_invalid_settings_never_connect(client, launched, tmp_path, text):
    (tmp_path / "machine.toml").write_text('host = "shared"\n')
    with pytest.raises(SystemExit, match=r"client\.toml"):
        client("research-library-mcp", settings=text)
    assert not launched


@pytest.fixture
def release(tmp_path, client, monkeypatch):
    """A release on this host. Installing reads it through the real command."""
    skills = tmp_path / "site/one/skills"
    for name in ("deep-research", "survey"):
        (skills / name / "references").mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"{name} one")
        (skills / name / "references/more.md").write_text("more")
    (skills.parent / "REVISION").write_text(REVISION + "\n")
    (tmp_path / "site/current").symlink_to("one")
    client.path.write_text(f'host = "{HERE}"\nroot = "{tmp_path}/site"\n')
    return skills


def snapshot(folder):
    return {
        str(p.relative_to(folder)): os.readlink(p) if p.is_symlink() else p.read_text()
        for p in sorted(folder.rglob("*"))
        if p.is_symlink() or p.is_file()
    }


def test_install_skills(client, release, capsys):
    with pytest.raises(SystemExit, match="no agent"):
        client("anrl", "install-skills")
    for folder in (".claude", ".codex", ".pi/agent"):
        (client.home / folder).mkdir(parents=True)
    targets = [client.home / p / "skills" for p in (".claude", ".agents")]
    client("anrl", "install-skills", "--dry-run")
    assert not any(t.exists() for t in targets)
    client("anrl", "install-skills", "--pi")
    assert [t.exists() for t in targets] == [False, True]
    capsys.readouterr()
    client("anrl", "install-skills")
    assert capsys.readouterr().out.count("  copied:") == 2
    assert not (client.home / ".pi/agent/skills").exists()
    expected = {
        f"{name}/{path}": body
        for name in ("deep-research", "survey")
        for path, body in {
            "SKILL.md": f"{name} one",
            "references/more.md": "more",
            ".anrl-revision": REVISION + "\n",
        }.items()
    }
    assert all(snapshot(t) == expected for t in targets)

    # A new release replaces its copies only. A retired skill and a user's backup of a copy stay.
    shutil.copytree(targets[0] / "deep-research", targets[0] / "my-backup")
    (targets[0] / "my-backup/notes.md").write_text("mine")
    (targets[0] / "deep-research/retired.md").write_text("old release")
    (release / "survey").rename(release / "overview")
    (release.parent / "REVISION").write_text(REVISION[::-1])
    capsys.readouterr()
    client("anrl", "install-skills", "--claude")
    assert sorted(os.listdir(targets[0])) == ["deep-research", "my-backup", "overview", "survey"]
    assert (targets[0] / "my-backup/notes.md").read_text() == "mine"
    assert not (targets[0] / "deep-research/retired.md").exists()
    assert (targets[0] / "overview/.anrl-revision").read_text() == REVISION[::-1] + "\n"
    assert snapshot(targets[1]) == expected
    out = capsys.readouterr().out
    assert REVISION[::-1][:7] in out and f"{targets[0]}/survey is a copy this release" in out


def test_pi_shares_codex_skills_even_with_custom_settings(client, release, monkeypatch, capsys):
    pi = client.home / "custom-pi"
    pi.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi))
    client("anrl", "install-skills")  # Only Pi is present.
    assert (client.home / ".agents/skills/survey/SKILL.md").is_file()
    capsys.readouterr()
    client("anrl", "install-skills", "--pi", "--codex")
    assert capsys.readouterr().out.count("  copied:") == 1
    assert not (pi / "skills").exists()


def test_install_skills_conflicts(client, release, tmp_path, capsys):
    skills = client.home / ".claude/skills"
    checkout = tmp_path / "checkout/survey"
    checkout.mkdir(parents=True)
    (checkout / "SKILL.md").write_text("checkout")
    # A marker behind a link does not make the link a copy.
    (checkout / ".anrl-revision").write_text(REVISION)
    skills.mkdir(parents=True)
    (skills / "survey").symlink_to(checkout)
    (skills / "deep-research").symlink_to("/missing/skills/deep-research")
    before = snapshot(skills)
    with pytest.raises(SystemExit):
        client("anrl", "install-skills")
    assert snapshot(skills) == before and "--replace-links" in capsys.readouterr().out
    client("anrl", "install-skills", "--replace-links")
    assert str(checkout) in capsys.readouterr().out
    assert (skills / "survey/SKILL.md").read_text() == "survey one"
    assert not any(p.is_symlink() for p in skills.iterdir())
    assert (checkout / "SKILL.md").read_text() == "checkout"

    # One foreign directory keeps the whole set unchanged, with either option.
    (client.home / ".pi/agent").mkdir(parents=True)
    marker = skills / "survey/.anrl-revision"
    (tmp_path / "revision").write_text(REVISION)
    for change in (
        marker.unlink,
        lambda: marker.write_text("mine"),
        lambda: (marker.unlink(), marker.symlink_to(tmp_path / "revision")),
    ):
        change()
        before = snapshot(skills)
        with pytest.raises(SystemExit):
            client("anrl", "install-skills", "--replace-links")
        assert snapshot(skills) == before
    assert (client.home / ".agents/skills/survey/SKILL.md").exists()


@pytest.mark.parametrize("step", range(4))
@pytest.mark.parametrize("failure", ["rename", "race"])
def test_install_skills_restores_on_failure(client, release, monkeypatch, capsys, step, failure):
    """Two skills take four renames: out and in for each."""
    skills = client.home / ".claude/skills"
    skills.mkdir(parents=True)
    client("anrl", "install-skills")
    (skills / "survey").rename(release.parent / "mine")
    (skills / "survey").symlink_to(release.parent / "mine")
    (release.parent / "REVISION").write_text(REVISION[::-1])
    before = snapshot(skills)
    rename, calls = os.rename, []

    def fail(source, target):
        calls.append(source)
        if len(calls) == step + 1:
            if failure == "rename":
                raise OSError("no space")
            if step % 2 == 0:  # Another program puts its own directory there just before.
                rename(source, release.parent / "other")
                os.mkdir(source)
                Path(source, "SKILL.md").write_text("foreign")
            else:
                Path(target).mkdir()
                Path(target, "SKILL.md").write_text("foreign")
        rename(source, target)

    monkeypatch.setattr(os, "rename", fail)
    with pytest.raises(SystemExit):
        client("anrl", "install-skills", "--replace-links")
    out = capsys.readouterr()
    if failure == "rename":
        assert snapshot(skills) == before and "no space" in out.out
        return
    # Nothing is lost: the foreign directory and what this command had moved both exist.
    texts = [p.read_text() for p in skills.rglob("SKILL.md")]
    assert "foreign" in texts
    assert (release.parent / "mine/SKILL.md").read_text() == "survey one"
    kept = {p.name for p in [*skills.iterdir(), *skills.glob(".anrl-*/old/*")]}
    assert {"deep-research", "survey"} <= kept


def test_install_skills_keeps_a_directory_that_replaced_a_new_copy(client, release, monkeypatch):
    skills = client.home / ".claude/skills"
    skills.mkdir(parents=True)
    client("anrl", "install-skills")
    rename, calls = os.rename, []

    def fail(source, target):
        calls.append(source)
        if len(calls) == 3:  # deep-research is new; someone replaces it, then survey fails.
            shutil.rmtree(skills / "deep-research")
            (skills / "deep-research").mkdir()
            (skills / "deep-research/notes.md").write_text("mine")
            raise OSError("no space")
        rename(source, target)

    monkeypatch.setattr(os, "rename", fail)
    with pytest.raises(SystemExit, match="now in"):
        client("anrl", "install-skills")
    assert [p.read_text() for p in skills.rglob("notes.md")] == ["mine"]
    assert (skills / ".anrl-install/old/deep-research/SKILL.md").exists()


def test_install_skills_runs_alone(client, release, monkeypatch, capsys):
    skills = client.home / ".claude/skills"
    skills.mkdir(parents=True)
    rename, nested = os.rename, []

    def second(source, target):
        if not nested:
            nested.append(True)
            with pytest.raises(SystemExit):
                client("anrl", "install-skills")
        rename(source, target)

    monkeypatch.setattr(os, "rename", second)
    client("anrl", "install-skills")
    assert "another installation" in capsys.readouterr().out
    assert sorted(os.listdir(skills)) == ["deep-research", "survey"]


def test_skills_come_only_from_the_named_host(client, release, monkeypatch, capfd):
    (client.home / ".claude").mkdir()
    monkeypatch.setattr(socket, "gethostname", lambda: "archive")
    client.path.write_text(client.path.read_text().replace(HERE, "archive"))
    with pytest.raises(SystemExit, match="cannot read"):
        client("anrl", "install-skills")
    assert "not archive" in capfd.readouterr().err
    assert not (client.home / ".claude/skills").exists()


def archive(**entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, body in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out.getvalue()


@pytest.mark.parametrize(
    "sent,error",
    [
        (b"Welcome to archive!\n" * 60, "login shell"),
        (archive(REVISION=REVISION.encode()), "incomplete"),
        (archive(**{"REVISION": b"x", "skills/a/SKILL.md": b"a"}), "incomplete"),
        (archive(**{"REVISION": REVISION.encode(), "skills/../../x": b"a"}), "unexpected"),
        (archive(**{"REVISION": REVISION.encode(), "skills/a/README": b"a"}), "not a skill"),
    ],
)
def test_install_skills_rejects_bad_release(client, monkeypatch, sent, error):
    (client.home / ".claude").mkdir()
    monkeypatch.setattr(
        client.globals["subprocess"],
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=sent),
    )
    with pytest.raises(SystemExit, match=error):
        client("anrl", "install-skills", settings='host = "archive"')
    assert not (client.home / ".claude/skills").exists()
