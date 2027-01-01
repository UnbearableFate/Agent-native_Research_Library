"""Site settings and the data directory layout of the Compose stack."""

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICES = {
    "esdata01": "es",
    "mysql_data": "mysql",
    "minio_data": "minio",
    "kvrocks_data": "kvrocks",
    "nats_data": "nats",
}


def load(site: Path, **env: str) -> subprocess.CompletedProcess[str]:
    script = (
        f'set -euo pipefail; source "{ROOT}/scripts/site.sh"; anrl_site_settings; '
        'echo "${RAGFLOW_STACK_DIR-unset}|${LIB_DATA_DIR-unset}"'
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": os.environ["PATH"], "ANRL_STACK_ENV": str(site), **env},
        capture_output=True,
        text=True,
    )


def test_site_settings_fill_only_what_the_environment_leaves_unset(tmp_path):
    site = tmp_path / "stack.env"
    site.write_text("# host\n\nRAGFLOW_STACK_DIR=/srv/stack\nLIB_DATA_DIR=/srv/data")
    assert load(site).stdout == "/srv/stack|/srv/data\n"
    assert load(site, LIB_DATA_DIR="/scratch").stdout == "/srv/stack|/scratch\n"
    assert load(tmp_path / "absent").stdout == "unset|unset\n"
    assert load(Path(os.devnull)).stdout == "unset|unset\n"


def test_site_settings_refuse_an_unknown_key(tmp_path):
    site = tmp_path / "stack.env"
    site.write_text("LIB_DATA_DRI=/srv/data\n")
    result = load(site)
    assert result.returncode == 2 and "LIB_DATA_DRI" in result.stderr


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
