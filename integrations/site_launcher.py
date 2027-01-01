#!/usr/bin/python3 -I
"""ANRL site launcher. Install as research-library-mcp and anrl.

client.toml names the library host. A user's own file replaces the machine's file.
Standard library only, Python 3.8 or later: clients have no project environment.
"""

import argparse
import io
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile

SETTINGS = ("~/.config/research-library/client.toml", "/etc/anrl/client.toml")
DEFAULTS = {"user": "", "root": "/opt/anrl", "config": "/etc/anrl/config.yaml"}
# The host guard compares the host name, so an address cannot stand in for it.
VALID = {
    "host": r"(?![0-9.]+$)[a-zA-Z0-9][a-zA-Z0-9_.-]*",
    "user": r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*",
    "root": r"/[a-zA-Z0-9._/-]+",
    "config": r"/[a-zA-Z0-9._/-]+",
}
MARKER = ".anrl-revision"
REVISION = r"[0-9a-f]{40}"

# OpenSSH passes a single command to the login shell. Use the same command locally.
# Resolve current once so the guard and server use the same release during upgrades.
PREPARE = """set -eu
umask 077
cd "$HOME"
export RESEARCH_LIBRARY_CONFIG ANRL_HOST
root=$ANRL_ROOT
bin=$(readlink -e "$root/current/venv/bin") || { echo 'anrl: no current release' >&2; exit 1; }
"$bin/python" -I "$bin/../../ops/site_guard.py" reader </dev/null >&2
"""
EXECUTE = 'exec "$bin/python" -I "$bin/$0" "$@"\n'
START = PREPARE + EXECUTE
# The working directory stays in one release even if current is switched meanwhile.
FETCH = """set -eu
name=$(uname -n)
[ "${name%%.*}" = "$ANRL_HOST" ] || { echo "anrl: reached $name, not $ANRL_HOST" >&2; exit 1; }
cd "$ANRL_ROOT/current"
exec tar -cf - REVISION skills
"""


def settings():
    """The first settings file that exists. Only `key = "value"` lines, a subset of TOML."""
    for name in SETTINGS:
        path = os.path.expanduser(name)
        try:
            os.lstat(path)
            break
        except FileNotFoundError:
            continue  # Any other error stops here: it must not select another library.
    else:
        sys.exit(f'anrl: no library host. Write host = "NAME" into {SETTINGS[0]}')
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    found = {}
    for number, line in enumerate(lines, 1):
        if re.fullmatch(r"\s*(#.*)?", line):
            continue
        item = re.fullmatch(r'\s*([a-z]+)\s*=\s*"([^"\\]*)"\s*(#.*)?', line)
        key, value = item.group(1, 2) if item else ("", "")
        if key not in VALID or key in found or not re.fullmatch(VALID[key], value):
            sys.exit(
                f'{path}:{number}: expected key = "value" with host, user, root or config once '
                "each. host is the library host's name; put its address into ~/.ssh/config"
            )
        found[key] = value
    if "host" not in found:
        sys.exit(f"{path}: host is missing")
    return {**DEFAULTS, **found}


def command(site, script, *args):
    """The argv that runs script on the library host, here or over SSH."""
    host, user = site["host"], site["user"]
    # The login shell, which may be fish, only sees quoted words. /bin/sh expands HOME.
    # fish reads a backslash in single quotes as an escape, so each goes in double quotes.
    line = "exec " + shlex.join(
        [
            "/bin/sh",
            "-c",
            'exec /usr/bin/env -i HOME="${HOME:?}" "$@"',
            "anrl",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "LANG=C.UTF-8",
            f"ANRL_HOST={host.split('.')[0]}",
            f"ANRL_ROOT={site['root']}",
            f"RESEARCH_LIBRARY_CONFIG={site['config']}",
            "/bin/sh",
            "-c",
            script,
            *args,
        ]
    ).replace("\\", "'\"\\\\\"'")
    here = socket.gethostname()
    if not user and host in (here, here.split(".")[0]):
        return ["/bin/sh", "-c", line]
    return [
        "/usr/bin/ssh",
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
        line,
    ]


def agents():
    """Each agent's settings directory, which shows that it is in use, and its skill directory."""

    def folder(variable, default):
        return os.environ.get(variable) or os.path.expanduser(default)

    claude = folder("CLAUDE_CONFIG_DIR", "~/.claude")
    shared = os.path.expanduser("~/.agents/skills")
    return {
        "claude": (claude, os.path.join(claude, "skills")),
        "codex": (folder("CODEX_HOME", "~/.codex"), shared),
        "pi": (folder("PI_CODING_AGENT_DIR", "~/.pi/agent"), shared),
    }


def fetch(site):
    """The revision of the host's current release and its skills, as {name: {path: bytes}}."""
    done = subprocess.run(  # noqa: S603 -- fixed programs, validated settings
        command(site, FETCH, "anrl"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=120
    )
    if done.returncode:
        sys.exit(f"anrl: cannot read {site['root']}/current on {site['host']}")
    revision, skills = "", {}
    try:
        with tarfile.open(fileobj=io.BytesIO(done.stdout), mode="r:") as tar:
            for member in tar:
                parts = member.name.split("/")
                if member.isdir():
                    continue
                if not member.isfile() or {"", ".", ".."} & set(parts):
                    sys.exit(f"anrl: unexpected release entry {member.name}")
                body = tar.extractfile(member).read()
                if parts == ["REVISION"]:
                    revision = body.decode().strip()
                elif len(parts) > 2:
                    skills.setdefault(parts[1], {})["/".join(parts[2:])] = body
    except tarfile.TarError as exc:
        sys.exit(f"anrl: {site['host']} did not send an archive (login shell output?): {exc}")
    if not re.fullmatch(REVISION, revision) or not skills:
        sys.exit(f"anrl: incomplete release on {site['host']}")
    for name, files in skills.items():
        if "SKILL.md" not in files:
            sys.exit(f"anrl: {name} in the release on {site['host']} is not a skill")
    return revision, skills


def copied(path):
    """Whether path is a copy made by this command."""
    marker = os.path.join(path, MARKER)
    if os.path.islink(path) or os.path.islink(marker) or not os.path.isfile(marker):
        return False
    with open(marker, "rb") as f:
        return bool(re.fullmatch(REVISION, f.read(100).decode("ascii", "replace").strip()))


def install(directory, skills, revision, replace_links, dry_run):
    """Put the skills into directory, all or none. Never delete what is not a copy or a link."""
    conflicts = False
    for name in sorted(skills):
        path = os.path.join(directory, name)
        if os.path.islink(path):
            conflicts |= not replace_links
            action = "replaces" if replace_links else "conflict: --replace-links would replace"
            print(f"  {action} link {path} -> {os.readlink(path)}")
        elif os.path.lexists(path) and not copied(path):
            conflicts = True
            print(f"  conflict: {path} is not a copy made by this command; move it away")
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if name not in skills and copied(os.path.join(directory, name)):
            print(f"  note: {os.path.join(directory, name)} is a copy this release does not have")
    if conflicts or dry_run:
        return not conflicts
    os.makedirs(directory, exist_ok=True)
    stage = os.path.join(directory, ".anrl-install")  # Also the lock, on NFS homes too.
    try:
        os.mkdir(stage)
    except FileExistsError:
        raise OSError(
            f"another installation runs or was interrupted: {stage}. If none runs, move back "
            "what is missing from its old/ and delete it"
        ) from None
    moves = []

    def move(source, target):
        os.rename(source, target)
        moves.append((source, target))

    try:
        for name, files in skills.items():
            for relative, body in {**files, MARKER: f"{revision}\n".encode()}.items():
                path = os.path.join(stage, "new", name, relative)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(body)
        os.mkdir(os.path.join(stage, "old"))
        for name in sorted(skills):
            path, old = os.path.join(directory, name), os.path.join(stage, "old", name)
            if os.path.lexists(path):
                move(path, old)
                # Check what was really moved: another program may have replaced it meanwhile.
                if not (copied(old) or (replace_links and os.path.islink(old))):
                    raise OSError(f"{path} changed during the installation")
            move(os.path.join(stage, "new", name), path)
    except BaseException:
        try:
            for source, target in reversed(moves):
                os.rename(target, source)
                if source.startswith(stage) and not copied(source):
                    raise OSError(f"{target} changed during the installation, now in {source}")
        except OSError as exc:
            sys.exit(f"anrl: {exc}. Restore the previous skills from {stage}/old")
        shutil.rmtree(stage)
        raise
    shutil.rmtree(stage)
    return True


def install_skills(site, args):
    parser = argparse.ArgumentParser(
        prog="anrl install-skills",
        description="Copy the skills of the library host's current release into the user skill "
        "directory of each agent on this machine. Rerun after every release.",
    )
    known = agents()
    for name, (_, directory) in known.items():
        parser.add_argument(
            f"--{name}", dest="agents", action="append_const", const=name, help=directory
        )
    parser.add_argument("--replace-links", action="store_true", help="replace linked skills")
    parser.add_argument("--dry-run", action="store_true", help="report without writing")
    options = parser.parse_args(args)
    chosen = options.agents or [name for name, (home, _) in known.items() if os.path.isdir(home)]
    if not chosen:
        sys.exit("anrl: no agent found; name one with --claude, --codex or --pi")
    revision, skills = fetch(site)
    targets = {}
    for name in dict.fromkeys(chosen):
        targets.setdefault(known[name][1], []).append(name)
    ok = True
    for directory, names in targets.items():
        print(f"{', '.join(names)}: {directory}")
        try:
            done = install(directory, skills, revision, options.replace_links, options.dry_run)
        except OSError as exc:
            done = False
            print(f"  failed: {exc}")
        state = "unchanged" if not done else "ready" if options.dry_run else "copied"
        print(f"  {state}: {', '.join(sorted(skills))} from {site['host']} {revision[:7]}")
        ok &= done
    if not ok:
        sys.exit(1)


def main() -> None:
    args = sys.argv[1:]
    program = "research-library-mcp"
    if os.path.basename(sys.argv[0]) == "anrl":
        if not args or args[0] not in ("doctor", "search", "get", "status", "install-skills"):
            sys.exit("usage: anrl {doctor,search,get,status,install-skills} ...")
        program = "research-library"
    site = settings()
    if program == "research-library" and args[0] == "install-skills":
        install_skills(site, args[1:])
        return
    argv = command(site, START, program, *args)
    os.execv(argv[0], argv)  # noqa: S606 -- quoted argv, fixed SSH destination


if __name__ == "__main__":
    main()
