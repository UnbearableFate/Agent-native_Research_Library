"""Run the upstream ARS ``check_literature_corpus_schema.py`` validator on an export.

The validator is third-party code from a cloned (untrusted) repository. We run only that one
documented script, by argv list (no shell), with a timeout, a scrubbed environment, no
bytecode writing, and a working directory that is our own export directory (never the clone).
"""

from __future__ import annotations

import os
import subprocess  # noqa: S404
import sys
from pathlib import Path
from typing import Any

from .fileio import blake2b_hex
from .model import ExportError

VALIDATOR_REL = Path("scripts/check_literature_corpus_schema.py")
SCHEMA_REL = {
    "literature_corpus_entry": Path(
        "shared/contracts/passport/literature_corpus_entry.schema.json"
    ),
    "rejection_log": Path("shared/contracts/passport/rejection_log.schema.json"),
}
DEFAULT_TIMEOUT_S = 120.0
_OUT_LIMIT = 6000


def _clean_env() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "LC_ALL": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    return env


def _run(argv: list[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        argv,
        cwd=cwd,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def inspect_upstream(root: Path, workdir: Path) -> dict[str, Any]:
    """Locate the validator under ``root`` and pin what we validate against."""
    root = root.expanduser().resolve()
    script = root / VALIDATOR_REL
    if not script.is_file():
        raise ExportError(
            "ars_root_invalid", f"{script} not found; --ars-root must be the `ars` dir"
        )
    info: dict[str, Any] = {
        "root": str(root),
        "validator": str(VALIDATOR_REL),
        "commit": None,
        "schemas_blake2b": {},
    }
    for name, rel in SCHEMA_REL.items():
        p = root / rel
        if not p.is_file():
            raise ExportError("ars_root_invalid", f"{p} not found")
        info["schemas_blake2b"][name] = blake2b_hex(p.read_bytes())
    try:
        cp = _run(["git", "-C", str(root), "rev-parse", "HEAD"], workdir, 15)
        if cp.returncode == 0 and len(cp.stdout.strip()) == 40:
            info["commit"] = cp.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    top = root
    for parent in (root, *root.parents):
        if (parent / ".git").exists():
            top = parent
            break
    version_file = top / "VERSION"
    if version_file.is_file() and version_file.stat().st_size < 256:
        info["version"] = version_file.read_text(encoding="utf-8", errors="replace").strip()
    return info


def probe_python(python: str, workdir: Path) -> dict[str, Any]:
    """Which jsonschema the validator will use, and whether ``date-time`` is really enforced."""
    code = (
        "import importlib.util as u, jsonschema;"
        "print(jsonschema.__version__, u.find_spec('rfc3339_validator') is not None,"
        " u.find_spec('ruamel') is not None, u.find_spec('yaml') is not None)"
    )
    try:
        cp = _run([python, "-c", code], workdir, 30)
    except (OSError, subprocess.SubprocessError) as e:
        return {"python": python, "error": f"{type(e).__name__}: {e}"}
    if cp.returncode != 0:
        return {"python": python, "error": cp.stderr.strip()[-300:]}
    ver, rfc, ruamel, pyyaml = cp.stdout.split()
    return {
        "python": python,
        "jsonschema": ver,
        "date_time_format_checked": rfc == "True",
        "ruamel_yaml": ruamel == "True",
        "pyyaml": pyyaml == "True",
    }


def run_validator(
    root: Path,
    passport: Path,
    rejection_log: Path,
    *,
    python: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Validate both files with the upstream script; never raises for a *failed* validation."""
    workdir = passport.parent
    info = inspect_upstream(root, workdir)
    py = python or sys.executable
    script = Path(info["root"]) / VALIDATOR_REL
    argv = [py, str(script), "--passport", str(passport), "--rejection-log", str(rejection_log)]
    result: dict[str, Any] = {
        "upstream": info,
        "environment": probe_python(py, workdir),
        "argv": argv,
    }
    try:
        cp = _run(argv, workdir, timeout)
    except subprocess.TimeoutExpired:
        result.update(ok=False, returncode=None, error=f"validator timed out after {timeout}s")
        return result
    except OSError as e:
        result.update(ok=False, returncode=None, error=f"cannot run validator: {e}")
        return result
    result.update(
        ok=cp.returncode == 0,
        returncode=cp.returncode,
        stdout=cp.stdout[-_OUT_LIMIT:],
        stderr=cp.stderr[-_OUT_LIMIT:],
    )
    return result
