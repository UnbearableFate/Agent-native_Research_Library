"""Shared CLI / opt-in MCP capability surface, distinct from owner-only host operations."""

import json
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, model_validator

from ..autonomy import Strict, require
from ..library import Library
from . import binding, service, transfer
from .ledger import access, transaction


class Local(Strict):
    op: Literal["local"]
    query: str
    mode: Literal["ranked", "exact"] | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)
    after: str | None = None
    limit: int | None = Field(default=None, ge=1, le=100)


class Screen(Strict):
    op: Literal["screen"]
    groups: list[service.Group] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def batch_size(self) -> "Screen":
        if sum(len(group.items) for group in self.groups) > 100:
            raise ValueError("at most 100 items across groups")
        return self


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
    view: Literal["items", "issues", "rules", "routes"] = "items"
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=100)
    identifiers: list[str] | None = Field(default=None, min_length=1, max_length=100)
    keys: list[str] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def filters(self) -> "Details":
        if (self.identifiers and self.keys) or (
            self.view != "items" and (self.identifiers or self.keys)
        ):
            raise ValueError("only items takes an identifiers or keys filter")
        return self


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
    binding.Bind | Local | Screen | Decision | Progress | Retry | Details | Read | Publish | Page,
    Field(discriminator="op"),
]
commands = TypeAdapter(Command)


def apply(lib: Library, run: str, command: Command) -> dict[str, Any]:
    if isinstance(command, binding.Bind):
        require(run == "auto", "bind_requires_auto")
        return binding.request(lib, command)
    if isinstance(command, Local):
        return service.local(lib, run, **command.model_dump(exclude={"op"}))
    if isinstance(command, Screen):
        return service.screen(lib, run, command.groups)
    if isinstance(command, Decision):
        service.adjudicate(lib, run, command.key, command.group, command.withdrawn, command.reason)
        return {"key": command.key}
    if isinstance(command, Progress):
        return service.progress(lib, run)
    if isinstance(command, Retry):
        return service.retry(lib, run, command.known_failures)
    if isinstance(command, Details):
        return service.details(lib, run, **command.model_dump(exclude={"op"}))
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
