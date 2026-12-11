"""Validation for task labels on observations and attributed materials."""

import re

from .errors import LibraryError

_TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,127}$")


def task_label(task_id: str, *, name: str = "task_id") -> str:
    """A task id such as ``R261210/survey-b/critics``: letters, digits, ``. _ : - /``, at most
    128 characters."""
    t = str(task_id or "").strip()
    if not _TASK.match(t):
        raise LibraryError(
            "invalid_argument", f"{name} must be a short label (letters, digits, . _ : - /)"
        )
    return t


def optional_task_label(task_id: str | None) -> str | None:
    """``task_label`` for an optional argument: None or blank means no task. Every tool that
    takes a ``task_id`` checks it here, so an id one tool accepts is never refused by another."""
    if task_id is None or not str(task_id).strip():
        return None
    return task_label(task_id)
