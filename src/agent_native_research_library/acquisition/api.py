"""Shared CLI / opt-in MCP capability surface, distinct from owner-only host operations."""

import json
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from ..autonomy import Strict, require
from ..library import Library
from . import service, transfer
from .ledger import access, transaction


class Local(Strict):
    op: Literal["local"]
    query: str
    top_k: int = 10


class Holdings(Strict):
    op: Literal["holdings"]
    query: str = ""
    after: int = 0
    limit: int = 100


class Screen(Strict):
    op: Literal["screen"]
    work: service.Work
    reason: str


class Decision(Strict):
    op: Literal["adjudicate"]
    key: str
    group: str | None = None
    withdrawn: bool = False
    reason: str


class Progress(Strict):
    op: Literal["progress"]


class Retry(Strict):
    op: Literal["retry"]
    known_failures: bool = False


class Details(Strict):
    op: Literal["details"]
    after: int = 0
    limit: int = 100


class Read(Strict):
    op: Literal["read"]
    key: str
    page: int = 1
    offset: int = 0
    limit: int = 8000


class Publish(Strict):
    op: Literal["publish"]
    epoch: int
    summary: str
    limitations: str
    refs: list[str]


class Page(Strict):
    op: Literal["page"]
    key: str


Command = Annotated[
    Local | Holdings | Screen | Decision | Progress | Retry | Details | Read | Publish | Page,
    Field(discriminator="op"),
]
commands = TypeAdapter(Command)


def apply(lib: Library, run: str, command: Command) -> dict[str, Any]:
    if isinstance(command, Holdings):
        return service.holdings(lib, run, command.query, command.after, command.limit)
    if isinstance(command, Local):
        return service.local(lib, run, command.query, command.top_k)
    if isinstance(command, Screen):
        return {"key": service.screen(lib, run, command.work, command.reason)}
    if isinstance(command, Decision):
        service.adjudicate(lib, run, command.key, command.group, command.withdrawn, command.reason)
        return {"key": command.key}
    if isinstance(command, Progress):
        return service.progress(lib, run)
    if isinstance(command, Retry):
        return service.retry(lib, run, command.known_failures)
    if isinstance(command, Details):
        return service.details(lib, run, command.after, command.limit)
    if isinstance(command, Read):
        return transfer.read(lib, run, command.key, command.page, command.offset, command.limit)
    if isinstance(command, Page):
        with transaction(lib) as c:
            access(lib, c, run, "read")
            row = c.execute(
                "SELECT result,receipt,state FROM routes WHERE run=? AND id=?", (run, command.key)
            ).fetchone()
            require(row, "missing_route")
            return dict(
                page=json.loads(row[0] or "null"),
                receipt=json.loads(row[1] or "null"),
                state=row[2],
            )
    return service.publish(
        lib, run, command.epoch, command.summary, command.limitations, command.refs
    )
