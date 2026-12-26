"""In-process port for a trusted supervisor. No credential or host controls in MCP."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .. import PROTOCOL
from ..autonomy import require
from ..identifiers import parse_identifier
from ..library import Library
from . import cache, host, ledger, policy, service, sources, transfer


@dataclass(frozen=True)
class Principal:
    issuer: str
    task: str
    protocol: int


class Bridge:
    """Authenticate through host IPC on every tick; never deserialize a principal from a turn."""

    def __init__(
        self, lib: Library, authenticate: Callable[[], Principal], request: str, scope: ledger.Scope
    ):
        self.lib = lib
        self.authenticate = authenticate
        self.owner = authenticate()
        require(self.owner.protocol == PROTOCOL, "protocol_mismatch")
        self.run = ledger.open_run(lib, self.owner.issuer, self.owner.task, request, scope)
        self._scope("read")

    def _scope(self, mode: str) -> ledger.Scope:
        require(self.authenticate() == self.owner, "host_disconnected")
        with ledger.transaction(self.lib) as c:
            row = ledger.access(self.lib, c, self.run, mode)
            return ledger.Scope.model_validate(row["scope"])

    def status(self) -> dict[str, Any]:
        self._scope("read")
        result = policy.capabilities(self.lib)
        require(result["state"] == "configured" and result["installed"], "not_ready")
        return result | dict(
            authorized=True,
            host_connected=True,
            operational=result["staging_approved"],
            progress=service.owner_view(self.lib, self.run),
        )

    def session(self) -> cache.Coordinator:
        scope = self._scope("explore")
        return cache.Coordinator(
            self.lib,
            scope.project,
            self.run,
            scope.cohort,
            public_reuse_allowed=True,
            guard=self._scope,
        )

    def usage(
        self, event: str, role: str, actual: ledger.Usage | None, estimate: int | None = None
    ) -> None:
        require(self.authenticate() == self.owner, "host_disconnected")
        ledger.observe(self.lib, self.run, event, role, actual, estimate)

    def launch(
        self,
        ticket: str,
        role: ledger.Role,
        model: str,
        start: Callable[[str], int],
        release: Callable[[str], None],
    ) -> str:
        self._scope("explore")

        def checked(grant: str) -> None:
            require(self.authenticate() == self.owner, "host_disconnected")
            release(grant)

        return host.dispatch(self.lib, self.run, ticket, role, model, start, checked)

    def tick(self) -> dict[str, Any]:
        scope = self._scope("transfer")
        result = transfer.pump(self.lib, self.run)
        with ledger.transaction(self.lib) as c:
            service.settle(self.lib, c, self.run)
            keys = [
                x[0]
                for x in c.execute(
                    "SELECT id FROM works w WHERE run=? AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run=w.run AND e.kind='metadata_accepted' AND json_extract(e.payload,'$.key')=w.id) AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.run=w.run AND d.id=w.id AND withdrawn=1) AND "  # noqa: S608
                    + transfer.METADATA_ELIGIBLE
                    + " AND "
                    + service.STANDING,
                    (self.run,),
                )
            ]
        for key in keys:
            _, work, _ = transfer.lookup(self.lib, self.run, key, "transfer")
            if sources.source_of(parse_identifier(work.identifier)) in scope.providers:
                self._scope("transfer")
                try:
                    transfer.metadata(self.lib, self.run, key)
                except ValueError:
                    transfer.update(
                        self.lib, self.run, key, state="conflict", error="invalid_metadata"
                    )
        return result

    def cancel(self) -> list[str]:
        require(self.authenticate() == self.owner, "host_disconnected")
        return host.cancel(self.lib, self.run)
