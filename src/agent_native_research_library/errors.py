"""Errors with a stable machine-readable ``code`` (shared by the registry and the library)."""

from __future__ import annotations

DEGRADABLE = ("ragflow_unavailable", "embedding_unavailable", "missing_secret")  # outages


class LibraryError(Exception):
    """A failure with a stable machine-readable ``code``; safe to show to agents."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LibraryMoved(LibraryError):
    """The registry was marked as moving or moved by ``relocate``: it takes no more writes."""

    def __init__(self, target: str, *, done: bool) -> None:
        super().__init__(
            "library_moved",
            f"library moved to {target}" if done else f"library is being moved to {target}",
        )
        self.target = target
        self.done = done


class DatasetNotOurs(LibraryError):
    """The RAGFlow dataset is marked as another library's index, or is unknown and unmarked: this
    library refuses to index into it or search it (ADR 0011 D9)."""

    def __init__(self, name: str, dataset_id: str, owner: str | None, library_id: str) -> None:
        whose = (
            f"is marked as the index of library {owner} (this library is {library_id})"
            if owner
            else "is not known to this library and carries no library marker, so it may be another "
            "library's index"
        )
        super().__init__(
            "dataset_not_ours",
            f"RAGFlow dataset {name!r} (id {dataset_id}) {whose}. This library will not use it: "
            "give this library its own ragflow.primary_dataset in its config file (a dataset name "
            "never used before). If it is an empty leftover of an interrupted creation by this "
            "library, delete it in RAGFlow first.",
        )
        self.dataset_id = dataset_id
        self.owner = owner
