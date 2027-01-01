"""Site settings and the data directory layout of the Compose stack."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICES = {
    "esdata01": "es",
    "mysql_data": "mysql",
    "minio_data": "minio",
    "kvrocks_data": "kvrocks",
    "nats_data": "nats",
}
SITE = {
    "LIB_COMPOSE_PROJECT": "site-project",
    "RAGFLOW_STACK_DIR": "/srv/stack",
    "LIB_MODEL_ENV": "/srv/env",
    "LIB_DATA_DIR": "/srv/data",
    "LIB_COMPOSE_ENV": "/srv/stack/ragflow.env",
}
MARKS = (
    "es/_state",
    "mysql/ibdata1",
    "minio/.minio.sys/format.json",
    "kvrocks/db/CURRENT",
    "nats/jetstream",
)


def load(site: Path, **env: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'set -euo pipefail; source "{ROOT}/scripts/site.sh"; anrl_site_settings; '
        'echo "${LIB_COMPOSE_PROJECT-unset}|${LIB_DATA_DIR-unset}"'
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": os.environ["PATH"], "ANRL_STACK_ENV": str(site), **env},
        capture_output=True,
        text=True,
    )


def write_site(path: Path, values: dict[str, str]) -> Path:
    path.write_text("# host\n\n" + "\n".join(f"{k}={v}" for k, v in values.items()))
    return path


def test_site_settings_apply_whole(tmp_path):
    site = write_site(tmp_path / "stack.env", SITE)
    assert load(site).stdout == "site-project|/srv/data\n"
    assert load(site, LIB_DATA_DIR="/srv/data").returncode == 0
    assert load(tmp_path / "absent").stdout == "unset|unset\n"
    assert load(Path(os.devnull), LIB_DATA_DIR="/x").stdout == "unset|/x\n"


@pytest.mark.parametrize(
    "env", [{"LIB_COMPOSE_PROJECT": "other"}, {"LIB_DATA_DIR": ""}, {"LIB_DATA_DIR": "/scratch"}]
)
def test_the_environment_cannot_contradict_the_site(tmp_path, env):
    result = load(write_site(tmp_path / "stack.env", SITE), **env)
    assert result.returncode == 2 and "differs from" in result.stderr


@pytest.mark.parametrize(
    "values",
    [
        {k: v for k, v in SITE.items() if k != "LIB_DATA_DIR"},
        SITE | {"LIB_DATA_DIR": ""},
        SITE | {"LIB_DATA_DRI": "/x"},
    ],
)
def test_an_incomplete_or_unknown_site_setting_is_refused(tmp_path, values):
    assert load(write_site(tmp_path / "stack.env", values)).returncode == 2


def up(tmp_path: Path, data: Path | None, listed: str = "", fail: bool = False, used: str = ""):
    """Run `stack.sh up` against a stand-in docker; return the result and what docker was asked."""
    log = tmp_path / "docker.log"
    log.unlink(missing_ok=True)
    docker = tmp_path / "bin/docker"
    docker.parent.mkdir(exist_ok=True)
    used = used or " ".join(SERVICES)
    docker.write_text(
        f"""#!/bin/sh
echo "$@" >> "{log}"
[ "$1 $2" = "volume ls" ] && {{ echo "{listed}"; exit {int(fail)}; }}
case "$*" in *"config --volumes") printf '%s\\n' {used};; esac
exit 0
"""
    )
    docker.chmod(0o755)
    (tmp_path / "stack/ragflow/docker").mkdir(parents=True, exist_ok=True)
    for service in ("embedding", "mineru"):
        (tmp_path / "env" / service / "lib/python3.13/site-packages").mkdir(
            parents=True, exist_ok=True
        )
    (tmp_path / "ragflow.env").write_text("")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/stack.sh"), "up"],
        env={
            "PATH": f"{docker.parent}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "ANRL_STACK_ENV": os.devnull,
            "LIB_ACCELERATOR": "nvidia",
            "RAGFLOW_STACK_DIR": str(tmp_path / "stack"),
            "LIB_MODEL_ENV": str(tmp_path / "env"),
            "LIB_COMPOSE_ENV": str(tmp_path / "ragflow.env"),
            **({"LIB_DATA_DIR": str(data)} if data else {}),
        },
        capture_output=True,
        text=True,
    )
    return result, log.read_text() if log.exists() else ""


def data_dir(tmp_path: Path, marks=MARKS) -> Path:
    data = tmp_path / "data"
    for mark in marks:
        (data / mark).parent.mkdir(parents=True, exist_ok=True)
        (data / mark).touch()
    return data


def test_start_requires_the_data_of_every_service(tmp_path):
    result, asked = up(tmp_path, data_dir(tmp_path, MARKS[:-1]))
    assert result.returncode == 2 and MARKS[-1] in result.stderr and "up -d" not in asked
    result, asked = up(tmp_path, data_dir(tmp_path))
    assert result.returncode == 0 and "docker-compose.data-dir.yml up -d" in asked


def test_start_refuses_a_service_with_storage_outside_the_data_dir(tmp_path):
    result, asked = up(tmp_path, data_dir(tmp_path), used="mysql_data osdata39")
    assert result.returncode == 2 and "osdata39" in result.stderr and "up -d" not in asked


@pytest.mark.parametrize("service", SERVICES.values())
def test_a_project_with_data_directories_never_starts_on_plain_volumes(tmp_path, service):
    result, asked = up(tmp_path, None, listed=f"research-library-ragflow_{service}_dir")
    assert result.returncode == 2 and "set LIB_DATA_DIR" in result.stderr and "up -d" not in asked


def test_plain_start_needs_a_volume_listing(tmp_path):
    result, asked = up(tmp_path, None, fail=True)
    assert result.returncode == 2 and "up -d" not in asked
    result, asked = up(tmp_path, None, listed="research-library-ragflow_mysql_data")
    assert result.returncode == 0 and "up -d" in asked and "data-dir" not in asked


def test_data_dir_volumes_are_new_binds_below_the_data_dir():
    text = (ROOT / "compose/docker-compose.data-dir.yml").read_text()
    volumes = yaml.safe_load(text)["volumes"]
    assert set(volumes) == set(SERVICES)
    for key, folder in SERVICES.items():
        assert volumes[key]["name"] != f"${{COMPOSE_PROJECT_NAME}}_{key}"
        assert volumes[key]["driver_opts"] == {
            "type": "none",
            "o": "bind",
            "device": f"${{LIB_DATA_DIR:?}}/{folder}",
        }


def test_elevated_docker_receives_the_data_dir(tmp_path):
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    sudo.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/docker.sh"), "compose", "up"],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "ANRL_DOCKER": "sudo",
            "LIB_DATA_DIR": "/srv/data",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert "LIB_DATA_DIR=/srv/data" in result.stdout.splitlines()
