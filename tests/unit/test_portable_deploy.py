import os
import runpy
import socket
import sys
from pathlib import Path

import pytest

from agent_native_research_library import native_text, retrieval, service
from agent_native_research_library.config import NativeConfig
from services.directml.ocr import select
from tests import native_fixtures
from tests.conftest import submit_pdf


@pytest.mark.parametrize("vendor", [0x10DE, 0x1002])
def test_directml_adapter(vendor):
    igpu = dict(vendor=0x1002, vram=512, id=0)
    dgpu = dict(vendor=vendor, vram=16000, id=1)
    other = dict(vendor=0x8086, vram=24000, id=2)
    assert select([igpu, other, dgpu]) is dgpu
    assert select([igpu, dgpu], "0") is igpu
    with pytest.raises(RuntimeError):
        select([other])
    with pytest.raises(RuntimeError):
        select([igpu], "1")


def test_ocr_page_is_searchable_but_never_quote_proof(lib, tmp_path, monkeypatch):
    lib.cfg.ragflow.enabled = False
    script = tmp_path / "ocr.py"
    script.write_text("""
import sys,struct
s=sys.stdin.buffer
w,h=struct.unpack("<II",s.read(8))
assert len(s.read(w*h*3))==w*h*3
print('["Read this transcription cautiously", "Second line of OCR"]',flush=True)
""")
    with pytest.raises(ValueError):
        NativeConfig(directml_python=Path(sys.executable))
    old = native_text.generation(lib)
    lib.cfg.native.directml_python = Path(sys.executable)
    lib.cfg.native.directml_script = str(script)
    assert old != native_text.generation(lib)
    r = submit_pdf(lib, data=native_fixtures.image_only_pdf(), wait=True)
    assert r["index_state"] == "disabled" and not r.get("index_job_id")
    vid = r["version_id"]
    assert service.status(lib, vid)["native"]["ocr_pages"] == [1]
    hit = retrieval.search_local(lib, "transcription")["results"][0]
    assert hit["ocr"] and hit["version_id"] == vid
    out = retrieval.read_paper(lib, hit["paper_id"], version_id=vid, page=1, record=False)
    assert "Second line" in out["text"] and out["readiness"]["index"] == "disabled"
    assert not native_text.load(lib, lib.registry.get_version(vid)["digest"]).chunks()


def test_ssh_custom_deployment(monkeypatch):
    launcher = runpy.run_path("integrations/fern01_launcher.py")["main"]
    monkeypatch.setenv("ANRL_HOST", "archive.example")
    monkeypatch.setenv("ANRL_ROOT", "/srv/release")
    monkeypatch.setenv("ANRL_CONFIG", "/etc/custom/library.yaml")
    monkeypatch.setattr(socket, "gethostname", lambda: "client")
    monkeypatch.setattr(sys, "argv", ["research-library-mcp"])
    calls = []
    monkeypatch.setattr(os, "execl", lambda *cmd: calls.append(cmd))
    launcher()
    assert calls[0][-2] == "archive.example"
    assert "ANRL_ROOT=/srv/release" in calls[0][-1]
    assert "RESEARCH_LIBRARY_CONFIG=/etc/custom/library.yaml" in calls[0][-1]
    monkeypatch.setenv("ANRL_HOST", "-oProxyCommand=bad")
    with pytest.raises(SystemExit):
        launcher()


def test_index_progress_is_dataset_scoped(lib, monkeypatch):
    import json

    from typer.testing import CliRunner

    from agent_native_research_library import cli

    submit_pdf(lib, wait=True, timeout=20, data=native_fixtures.paper_pdf())
    monkeypatch.setattr(cli, "_lib", lambda: lib)

    def progress():
        response = CliRunner().invoke(cli.app, ["index-progress", "--json"])
        assert response.exit_code == 0, response.output
        return json.loads(response.stdout)

    assert progress()["states"] == {"indexed": 1}
    lib.cfg.ragflow.primary_dataset = "another"
    assert progress()["states"] == {"not_queued": 1}
