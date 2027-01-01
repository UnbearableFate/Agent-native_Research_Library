"""Entry point of the published SETUP.pyz. No checkout, pip, or shell evaluation needed."""

import argparse
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import site_launcher as launcher

SERVER = "research-library"
MCP = "research-library-mcp"
HEADER = b'#!/usr/bin/python3 -I\n"""ANRL site launcher.'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    """Never replace a link, shared file or someone else's settings."""
    if not os.path.lexists(path):
        return None
    st = path.lstat()
    require(
        not path.is_symlink() and path.is_file() and st.st_nlink == 1 and st.st_uid == os.getuid(),
        f"Review unsafe file: {path}",
    )
    return path.read_bytes()


def put(path, before, body, mode):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(body)
            f.flush()
            os.fchmod(f.fileno(), mode)
            require(read(path) == before, f"Changed during setup: {path}")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def doctor(site, revision):
    # Check the uid on the library host, not the possibly unrelated workstation uid.
    script = launcher.PREPARE + 'id -u\ncat "$bin/../../REVISION"\n' + launcher.EXECUTE
    cmd = launcher.command(site, script, SERVER, "doctor", "--json")
    result = subprocess.run(  # noqa: S603 -- validated site and fixed command
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=120
    )
    lines = result.stdout.split(b"\n", 2)
    require(len(lines) == 3 and lines[0].isdigit(), "Cannot verify login and host release")
    require(lines[1].decode() == revision, "Release changed; obtain the current SETUP.pyz")
    health = json.loads(lines[2])
    checks = {c["check"]: c for c in health["checks"]}
    lib = checks["library"]
    require(
        lib["level"] == "ok"
        and lib["config_file"] == site["config"]
        and lib["actor"]["uid"] == int(lines[0])
        and lib["library_id"],
        "Library configuration or login mismatch",
    )
    failures = {k for k, c in checks.items() if c["level"] == "fail"}
    # Missing per-user keys can also fail the downstream semantic checks.
    missing = {k for k in failures if k.startswith("secret:")}
    semantic = {"embedding", "ragflow", "primary_dataset"} if missing else set()
    blocking = failures - missing - semantic
    require(not blocking, f"Doctor failed: {sorted(blocking)}")
    require(
        (result.returncode == 0 and health["status"] in ("ok", "warn") and not failures)
        or (result.returncode == 1 and health["status"] == "fail" and missing),
        "Unexpected doctor status",
    )
    return dict(
        library_id=lib["library_id"],
        uid=int(lines[0]),
        status=health["status"],
        registry=checks["registry"]["detail"],
        issues={k: c["level"] for k, c in checks.items() if c["level"] != "ok"},
    )


def unique(items):
    obj = dict(items)
    require(len(items) == len(obj), "Duplicate JSON key in client settings")
    return obj


def registration(agent, folder, command, shared=None):
    """Read only the user scope. Never treat a CLI error as an absent entry."""
    if agent == "codex":
        require(sys.version_info >= (3, 11), "Codex setup requires Python 3.11+ for TOML")
        import tomllib

        path = folder / "config.toml"
        entries = tomllib.loads((read(path) or b"").decode()).get("mcp_servers", {})
    else:
        path = folder / "mcp.json"
        if agent == "claude":
            path = (folder if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home()) / ".claude.json"
        raw = read(path)
        doc = {} if raw is None else json.loads(raw, object_pairs_hook=unique)
        entries = doc.get("mcpServers", {})
    require(isinstance(entries, dict), f"Invalid MCP entries in {path}")
    primary = entries.get(SERVER)
    if shared and isinstance(primary, dict) and primary.get("command") == str(shared):
        command = shared
    profiles = {"core", "intake", "research", "novelty", "dossier-write", "full"}
    names = {SERVER, *(f"{SERVER}-{p}" for p in profiles)}
    for name, entry in entries.items():
        if name.replace("_", "-") not in names:
            continue
        require(
            name.replace("_", "-") == name
            and isinstance(entry, dict)
            and entry.get("command") == str(command)
            and entry.get("type", "stdio") == "stdio"
            and "url" not in entry
            and entry.get("enabled", True) is True
            and not entry.get("disabled")
            and not entry.get("env"),
            f"Conflicting or disabled {name} in {path}; review the user entry before retrying. "
            f"Expected {command}",
        )
        args = entry.get("args", [])
        require(
            isinstance(args, list)
            and len(args) % 2 == 0
            and all(flag == "--profile" for flag in args[::2])
            and all(p in profiles for p in args[1::2]),
            f"Unexpected arguments for {name} in {path}",
        )
    if SERVER in entries:
        return path, None, command
    require(not names.intersection(entries), f"Partial split setup: {path}")
    cli = shutil.which(agent)
    require(cli, f"Missing {agent} CLI")
    scope = ["--scope", "user"] if agent == "claude" else []
    return path, [cli, "mcp", "add", *scope, SERVER, "--", str(command)], command


def policy(work, agent, dry):
    args = ["/bin/bash", str(work / "install-policy.sh"), "--" + agent]
    if dry:
        args.append("--dry-run")
    result = subprocess.run(  # noqa: S603 -- bundled installer
        args, capture_output=True, text=True, timeout=30, cwd=work
    )
    error = result.stderr.strip().replace(
        str(work / "research-library.md"), "research-library.md in SETUP.pyz"
    )
    require(result.returncode == 0, error or "Policy installer failed")
    return result.stdout.startswith("DRY:")


def snapshot(path):
    """Read a managed copy, including its marker, before an upgrade changes it."""
    if not launcher.copied(path):
        return None
    result = {}
    for item in path.rglob("*"):
        require(not item.is_symlink(), f"Review link inside skill: {item}")
        if not item.is_dir():
            result[item.relative_to(path).as_posix()] = read(item)
    return result


def expected(files, revision):
    return {**files, launcher.MARKER: (revision + "\n").encode()}


def setup(app, work, args, report):
    site = json.loads(app.read("site.json"))
    revision = site.pop("revision")
    shared = Path(site.pop("bin")) / MCP
    require(re.fullmatch(launcher.REVISION, revision), "Invalid revision")
    for key in ("host", "root", "config"):
        require(re.fullmatch(launcher.VALID[key], site[key]), f"Invalid site {key}")
    report.update(host=site["host"], revision=revision, agent=args.agent, changes=[])
    changes = report["changes"]
    files = []
    client = Path(launcher.SETTINGS[0]).expanduser()
    personal = read(client)
    if personal is not None or os.path.lexists(launcher.SETTINGS[1]):
        selected = launcher.settings()
        require(
            all(selected[k] == v for k, v in site.items()), "Existing client selects another site"
        )
        site = selected
    if personal is None:
        # Shared homes need this route even on machines without /etc/anrl/client.toml.
        body = "".join(f'{k} = "{v}"\n' for k, v in site.items() if v)
        files.append((client, None, body.encode(), 0o600))
        site = {**launcher.DEFAULTS, **site}
    bin_dir = Path.home() / ".local/bin"
    body = app.read("site_launcher.py")
    for name in ("anrl", MCP):
        path = bin_dir / name
        old = read(path)
        require(old is None or old.startswith(HEADER), f"Unmanaged launcher: {path}")
        if old != body or path.stat().st_mode & 0o777 != 0o700:
            files.append((path, old, body, 0o700))
    changes.extend(str(item[0]) for item in files)
    folder, target = map(Path, launcher.agents()[args.agent])
    require(folder.is_absolute() and target.is_absolute(), "Expected absolute agent settings")
    for directory in (target, bin_dir, folder, client.parent):
        require(
            not os.path.lexists(directory) or (directory.is_dir() and not directory.is_symlink()),
            f"Review redirected or invalid directory: {directory}",
        )
    mcp = bin_dir / MCP
    # A local user may already use the operator-maintained site launcher.
    if not (
        socket.gethostname().split(".")[0] == site["host"]
        and shared.is_absolute()
        and not shared.is_symlink()
        and shared.is_file()
        and os.access(shared, os.X_OK)
        and shared.read_bytes() == body
    ):
        shared = None
    reg, add, mcp = registration(args.agent, folder, mcp, shared)
    report.update(registration=str(reg), mcp_command=str(mcp), connection="not_tested")
    if add:
        changes.append(f"register {SERVER} in {reg}")
    if args.policy:
        for name in ("install-policy.sh", "research-library.md"):
            (work / name).write_bytes(app.read(name))
        if policy(work, args.agent, True):
            changes.append("append discovery policy")
    skills = {}
    for member in app.namelist():
        if member.startswith("skills/"):
            _, name, rel = member.split("/", 2)
            skills.setdefault(name, {})[rel] = app.read(member)
    report.update(skills=sorted(skills), destination=str(target), policy=args.policy)
    require(not os.path.lexists(target / ".anrl-install"), f"Interrupted installation in {target}")
    with contextlib.redirect_stdout(sys.stderr):
        require(launcher.install(str(target), skills, revision, False, True), "Skill conflict")
    update = False
    duplicates = {}
    for name, content in skills.items():
        dest = target / name
        previous = snapshot(dest)
        if previous != expected(content, revision):
            if previous is not None:
                require(
                    previous[launcher.MARKER].strip() != revision.encode(),
                    f"Locally changed copy: {dest}",
                )
            update = True
        if args.agent == "pi":
            old = folder / "skills" / name
            if os.path.lexists(old) and old.resolve() != dest.resolve():
                legacy = snapshot(old)
                require(
                    legacy is not None
                    and "SKILL.md" in legacy
                    and (
                        legacy == previous
                        or {k: v for k, v in legacy.items() if k != launcher.MARKER} == content
                    ),
                    f"Review conflicting Pi copy: {old}",
                )
                duplicates[old] = legacy
    if update:
        changes.append(f"install skills in {target}")
    changes.extend(f"back up duplicate {p}" for p in duplicates)
    report["doctor"] = doctor(site, revision)
    if not args.apply:
        return "changes_needed" if changes else "current"
    require(read(client) == personal, "Client settings changed during setup")
    for item in files:
        put(*item)
    require(launcher.settings() == site, "Client settings changed during setup")
    if update:
        with contextlib.redirect_stdout(sys.stderr):
            require(launcher.install(str(target), skills, revision, False, False), "Skill conflict")
    for name, content in skills.items():
        require(
            snapshot(target / name) == expected(content, revision),
            f"Skill verification failed: {name}",
        )
    if duplicates:
        backup = Path(tempfile.mkdtemp(prefix="anrl-backup-", dir=folder))
        report["backup"] = str(backup)
        for old, legacy in duplicates.items():
            require(snapshot(old) == legacy, f"Changed during setup: {old}")
            old.rename(backup / old.name)
    if add:
        require(registration(args.agent, folder, mcp) == (reg, add, mcp), "Registration changed")
        subprocess.run(  # noqa: S603 -- selected agent's installed CLI, user scope only
            add, cwd=work, stdin=subprocess.DEVNULL, stdout=sys.stderr, check=True, timeout=60
        )
    require(not registration(args.agent, folder, mcp)[1], "MCP registration not found after setup")
    if args.policy:
        policy(work, args.agent, False)
        require(not policy(work, args.agent, True), "Policy verification failed")
    return "configured" if changes else "current"


def main():
    parser = argparse.ArgumentParser(description="Set up one ANRL client; preview by default.")
    parser.add_argument("--agent", required=True, choices=launcher.agents())
    parser.add_argument("--policy", action="store_true", help="include user discovery instructions")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write and verify user settings")
    mode.add_argument("--check", action="store_true", help="exit 2 for pending changes")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    args = parser.parse_args()
    report = dict(apply=args.apply)
    try:
        with ZipFile(sys.argv[0]) as app, tempfile.TemporaryDirectory() as tmp:
            report["status"] = setup(app, Path(tmp), args, report)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
        SystemExit,
    ) as exc:
        report.update(status="blocked", error=str(exc))
    print(json.dumps(report, sort_keys=True))
    if report["status"] == "blocked":
        return 1
    return 2 if args.check and report["changes"] else 0


if __name__ == "__main__":
    sys.exit(main())
