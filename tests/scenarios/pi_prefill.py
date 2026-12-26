"""Opt-in Pi v5 smoke test. Real MCP, binding socket, transfer, ledger, worker and archive.

From the checkout run `uv run python -m tests.scenarios.pi_prefill init DIR` with
an empty private temporary directory, then the same command with `host` in the
background. Start an ephemeral Pi with --agent-dir DIR/agent, --no-session,
--no-context-files, --no-skills, --tools 'mcp__research_library__*' and append the
checkout policy, Prefill skill and its two shared guides. Ask Pi to prepare the
synthetic 'Lumen Finch' topic in project 'demo' through 2024-12-31 using only the
fixture search, including representative public hits in the receipt. Run
`finish DIR` AFTER its report, ask Pi for status only, then
`check DIR`. Stop the fixture host. Never log tool arguments or private handles.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

import httpx
from fastmcp.server.middleware import Middleware

from agent_native_research_library import mcp_server, search_index, survey_intake
from agent_native_research_library.acquisition import binding, ledger, service, supervisor, transfer
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library
from agent_native_research_library.service import get_paper
from agent_native_research_library.storage import hash_file
from agent_native_research_library.worker import Worker
from tests.native_fixtures import pdf_of

TOPIC = "Lumen Finch"
BASE = "2102.09991"
TITLE = "Lumen Finch: replication in low light"
PROJECT = "demo"
HELD = "doi:10.1234/finch-fixture"
NEW = f"arxiv:{BASE}v1"
ROOT = Path(__file__).resolve().parents[2]


def init(home):
    home.mkdir(mode=0o700, exist_ok=True)
    if any(home.iterdir()):
        raise ValueError("Use an empty temporary home")
    data = home / "library"
    staging = data / "acquisition-v2/staging"
    (home / "library.yaml").write_text(
        json.dumps(
            dict(
                library=dict(home=str(data), import_dirs=[str(staging)]),
                ragflow=dict(enabled=False),
            )
        )
    )
    (home / "user.yaml").write_text(
        json.dumps(
            dict(
                agents=dict(scout=dict(max_parallel=1)),
                research=dict(
                    token_budget=100000,
                    providers=["arxiv"],
                    workflows={"research-prefill": dict(min_papers=1)},
                ),
            )
        )
    )
    lib = Library(load_config())
    ledger.install(lib, lib.registry.library_id())
    seed = staging / "seed.pdf"
    seed.write_bytes(pdf_of("Lumen Finch: baseline"))
    [ack] = survey_intake.submit_survey(
        lib,
        "fixture",
        PROJECT,
        [
            dict(
                item_id="seed",
                source_kind="paper",
                source_url="https://doi.org/10.1234/finch-fixture",
                identifiers=[HELD],
                title="Lumen Finch: baseline",
                authors=["Ada Field"],
                abstract="Initial Lumen Finch experiment.",
                published_at="2020-01-01",
                path=str(seed),
                media_type="application/pdf",
            )
        ],
    )["items"]
    Worker(lib).run_until([ack["job_id"]], 30, poll_s=0.05)
    assert get_paper(lib, HELD)["versions"][0]["digest"]
    search_index.sync_papers(lib)
    agent = home / "agent"
    agent.mkdir()
    tools = [
        "acquisition",
        "get_research_policy",
        "record_search_receipts",
        "get_search_receipts",
        "web_search",
    ]
    server = dict(
        command=sys.executable,
        args=["-m", "tests.scenarios.pi_prefill", "mcp", str(home)],
        cwd=str(ROOT),
        exposure="hidden",
        toolExposure={name: "direct" for name in tools},
    )
    (agent / "mcp.json").write_text(json.dumps(dict(mcpServers={"research-library": server})))
    (home / "fixture").touch()
    print("seeded one archived local original, min_papers=1")


def server(home):
    class Trace(Middleware):
        async def on_call_tool(self, context, call_next):
            name = context.message.name
            if name == "acquisition":
                name = context.message.arguments["command"]["op"]
            with (home / "ops").open("a") as out:
                print(name, file=out)
            return await call_next(context)

    mcp = mcp_server.create_server(["research"])
    mcp.add_middleware(Trace())

    @mcp.tool
    def web_search(query: str) -> dict:
        """Only permitted discovery channel: offline synthetic public catalog, no network."""
        hits = (
            [
                dict(identifier=NEW, title=TITLE, year=2021),
                dict(identifier="arxiv:2102.09992", title="Basket weaving in winter", year=2021),
            ]
            if TOPIC.casefold() in query.casefold()
            else []
        )
        return dict(source="fixture", query=query, hits=hits, count=len(hits), truncated=False)

    mcp.run()


def host(lib):
    def respond(request):
        if (
            request.url.host == "oaipmh.arxiv.org"
            and request.url.params.get("identifier") == "oai:arXiv.org:" + BASE
        ):
            return httpx.Response(
                200,
                text=f"""<OAI-PMH><GetRecord><record><metadata><arXivRaw>
            <id>{BASE}</id><version version="v1"><date>Mon, 1 Feb 2021 00:00:00 GMT</date><size>100kb</size></version>
            <title>{TITLE}</title><authors>Ada Field and Lee Park</authors><abstract>Low light replication.</abstract>
            </arXivRaw></metadata></record></GetRecord></OAI-PMH>""",
            )
        if str(request.url) == f"https://arxiv.org/pdf/{BASE}v1":
            return httpx.Response(
                200,
                content=pdf_of(f"arXiv:{BASE}v1 {TITLE}"),
                headers={"Content-Type": "application/pdf"},
            )
        return httpx.Response(404)

    threading.Thread(target=binding.listen, args=(lib,), daemon=True).start()
    transport = httpx.MockTransport(respond)
    while True:
        for run in supervisor.pending(lib):
            transfer.pump(lib, run, transport)
        time.sleep(0.25)


def verify(home, lib, finish):
    with ledger.transaction(lib) as c:
        [(run,)] = c.execute("SELECT id FROM runs").fetchall()
        assert c.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1
        assert not c.execute("SELECT 1 FROM events WHERE kind IN ('read','published')").fetchone()
    report = service.progress(lib, run)
    ops = (home / "ops").read_text().splitlines()
    print(
        dict(
            ops=ops,
            breadth=report["breadth"],
            originals=report["originals"],
            intake=report["intake"],
            index=report["index"],
        )
    )
    assert ops.index("local") < ops.index("web_search")
    # One complete search page and exactly one server-received receipt call.
    # Local argument rejections by Pi do not reach the trace middleware.
    assert ops.count("web_search") == ops.count("record_search_receipts") == 1
    assert not set(ops) & {"read", "publish", "retry"}
    assert (
        report["scope"]["project"] == PROJECT and report["scope"]["workflow"] == "research-prefill"
    )
    assert report["scope"]["cutoff"] == "2024-12-31" and report["state"] == "running"
    assert report["registered"] == 2 and report["breadth"]["local"] == report["breadth"]["new"] == 1
    assert report["issues"]["total"] == 0 and report["originals"]["ready"] == 2
    with lib.registry.read() as c:
        receipts = c.execute(
            "SELECT task_id,top_hits_json FROM search_runs WHERE project=?", (PROJECT,)
        ).fetchall()
        assert len(receipts) == ops.count("web_search") and all(
            t.startswith(report["label"] + "/prefill/") for t, _ in receipts
        )
        receipt = json.loads(receipts[0][1])
        assert receipt["count"] == 2 and receipt["hits"]
        assert all(isinstance(hit, str) for hit in receipt["hits"])
    [row] = service.details(lib, run, identifiers=[NEW])["items"]
    if finish:
        assert report["intake"] == dict(accepted=1, not_needed=1)
        Worker(lib).run_until([row["job"]], 30, poll_s=0.05)
        transfer.handoff(lib, run, row["key"], existing_only=True)
        search_index.sync_papers(lib)
        (home / "boundary").write_text(str(len(ops)))
    else:
        status = ops[int((home / "boundary").read_text()) :]
        assert "progress" in status and set(status) <= {
            "progress",
            "details",
            "bind",
            "get_research_policy",
        }
    report = service.progress(lib, run)
    assert report["intake"] == dict(archived=1, not_needed=1)
    paper = get_paper(lib, NEW)
    assert paper["title"] == TITLE and paper["authors"] == ["Ada Field", "Lee Park"]
    assert paper["year"] == 2021 and paper["abstract"] == "Low light replication."
    [v] = paper["versions"]
    assert (
        v["digest"]
        == row["hash"]
        == hash_file(lib.archive.artifact_path(row["hash"], "application/pdf"))
    )
    assert v["version_label"] == "v1"
    print("PASS: single task, public receipts, matching archived digest and source metadata")


def main():
    action, folder = sys.argv[1:]
    home = Path(folder).resolve()
    if not __debug__ or not home.is_relative_to("/tmp") or home == Path("/tmp"):
        raise ValueError("Run with assertions enabled in a private directory under /tmp")
    if home.exists() and (home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077):
        raise ValueError("Expected an owner-only temporary directory")
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(
        HOME=str(home),
        PATH="/usr/bin:/bin",
        RESEARCH_LIBRARY_CONFIG=str(home / "library.yaml"),
        RESEARCH_LIBRARY_PERSONAL=str(home / "user.yaml"),
        RESEARCH_LIBRARY_SECRETS=str(home / "absent.env"),
    )
    if action == "init":
        init(home)
        return
    assert (home / "fixture").is_file()
    if action == "mcp":
        server(home)
    elif action == "host":
        host(Library(load_config()))
    elif action in ("finish", "check"):
        verify(home, Library(load_config()), action == "finish")
    else:
        raise ValueError(action)


if __name__ == "__main__":
    main()
