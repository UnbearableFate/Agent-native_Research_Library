"""OpenReview with the owner's own account (docs/design/doing/acquisition-resolver.md).

Anonymous reads get a bot check, so the owner signs in once and only the token is kept. The
account serves only to get past that check: nothing the public cannot read is ever fetched."""

import json
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..autonomy import require
from ..config import personal_file
from ..errors import LibraryError
from .provider import USER_AGENT, challenged, check

API = "https://api2.openreview.net"
API_V1 = "https://api.openreview.net"  # venues from before 2023
HOSTS = {"api2.openreview.net": "/", "api.openreview.net": "/"}
LIFETIME = 7 * 24 * 3600  # seconds; the longest token OpenReview issues


def token_file() -> Path:
    return personal_file().parent / "openreview-token.json"


def session() -> tuple[str, float] | None:
    """The stored token and when it expires; None without one or once it has expired."""
    try:
        with token_file().open("rb") as f:
            data = json.loads(f.read(65536))
        token, expires = str(data["token"]), float(data["expires"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (token, expires) if token and expires > time.time() + 60 else None


def save(token: str, expires: float) -> Path:
    path = token_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".openreview-")  # created 0600
    with os.fdopen(handle, "w") as f:
        json.dump(dict(token=token, expires=expires), f)
    os.replace(temp, path)
    return path


def login(
    username: str,
    password: str,
    ask: Callable[[str], str],
    transport: httpx.BaseTransport | None = None,
) -> float:
    """Sign in, answering a second factor through ``ask``, and keep the token only."""
    with httpx.Client(
        base_url=API,
        timeout=60,
        trust_env=False,
        transport=transport,
        headers={"User-Agent": USER_AGENT},
    ) as client:

        def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
            try:
                response = client.post(path, json=body)
            except httpx.HTTPError as exc:
                raise LibraryError("provider_outage", "OpenReview is unreachable") from exc
            try:
                data = response.json()
            except ValueError:
                data = {}
            if response.status_code != 200:
                said = data.get("message") or f"OpenReview answered {response.status_code}"
                raise LibraryError("login_failed", str(said))
            return dict(data)

        data = post("/login", dict(id=username, password=password, expiresIn=LIFETIME))
        if data.get("mfaPending"):
            offered = data.get("mfaMethods") or []
            usable = [
                m
                for m in (data.get("preferredMethod"), "totp", "emailOtp")
                if m in offered and m in ("totp", "emailOtp")
            ]
            if not usable:
                raise LibraryError(
                    "mfa_unsupported",
                    "Add an authenticator app or e-mail code to the OpenReview account; "
                    "a passkey needs a browser",
                )
            method, pending = usable[0], data["mfaPendingToken"]
            step = dict(mfaPendingToken=pending, method=method)
            if method == "emailOtp":
                post("/mfa/challenge", step)
                code = ask("Code from the e-mail OpenReview just sent")
            else:
                code = ask("Code from the authenticator app")
            data = post("/mfa/verify", step | dict(code=code.strip()))
    require(data.get("token"), "login_failed")
    expires = time.time() + LIFETIME
    save(str(data["token"]), expires)
    return expires


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def probe(forum: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """What the sign-in shows of one note and its PDF; nothing is stored."""
    current = session()
    if not current:
        raise LibraryError("login_required", "Sign in: research-library openreview login")
    with httpx.Client(
        timeout=60,
        trust_env=False,
        transport=transport,
        headers={"User-Agent": USER_AGENT} | headers(current[0]),
    ) as client:
        note = None
        for api in (API, API_V1):
            note = note_of(client.get(f"{api}/notes", params={"id": forum}))
            if note:
                break
        if not note:
            raise LibraryError("not_found", "OpenReview has no such submission")
        result = dict(
            title=field(note, "title"),
            venue=field(note, "venue"),
            public=public(note),
            withdrawn=withdrawn(note),
        )
        if result["public"] and not result["withdrawn"] and field(note, "pdf"):
            with client.stream("GET", f"{api}/pdf", params={"id": forum}) as response:
                check_session(response)
                first = next(response.iter_bytes(5), b"")
                result["pdf"] = dict(
                    is_pdf=first.startswith(b"%PDF-"),
                    bytes=response.headers.get("content-length"),
                )
    return result


def check_session(response: httpx.Response) -> None:
    """``check``, naming a token OpenReview no longer takes and its own form of bot check."""
    require(not challenged(response), "challenge")
    if response.status_code == 401:
        raise LibraryError("login_required", "Sign in again: research-library openreview login")
    if response.status_code == 403:
        response.read()
        if "ChallengeRequired" in response.text:
            raise LibraryError("challenge", "OpenReview asked for a bot check; sign in again")
    check(response)


def note_of(response: httpx.Response) -> dict[str, Any] | None:
    """The note of a ``/notes`` answer; None when this API does not hold it."""
    if response.status_code == 404:
        return None
    require(not challenged(response), "challenge")
    if response.status_code == 403:
        response.read()
        if "ChallengeRequired" not in response.text:
            raise LibraryError("not_public", "The owner's account cannot read this note")
    check_session(response)
    try:
        notes = json.loads(response.read())["notes"]
        if not notes:
            return None
        note = dict(notes[0])
        require(isinstance(note.get("content", {}), dict), "invalid_page")
        return note
    except (ValueError, KeyError, TypeError) as exc:
        raise LibraryError("invalid_page", "Malformed OpenReview answer") from exc


def visible(note: dict[str, Any]) -> bool:
    """Whether everyone may read the note, not just this account."""
    readers = note.get("readers")
    return isinstance(readers, list) and "everyone" in readers and not note.get("nonreaders")


def _public_value(value: Any) -> bool:
    # A v1 field and a v2 field with no readers both inherit note access.
    return not isinstance(value, dict) or (
        not value.get("nonreaders") and ("readers" not in value or visible(value))
    )


def field(note: dict[str, Any], name: str) -> Any:
    """Read only public bibliographic fields, including the note-level publication date."""
    if not visible(note):
        return None
    value = note.get(name) if name == "pdate" else (note.get("content") or {}).get(name)
    if not _public_value(value):
        return None
    return value.get("value") if isinstance(value, dict) else value


def public(note: dict[str, Any]) -> bool:
    """Whether everyone may read the note and its PDF."""
    return visible(note) and _public_value((note.get("content") or {}).get("pdf"))


def withdrawn(note: dict[str, Any]) -> bool:
    """Whether the submission is marked withdrawn. The marks may be restricted fields, so their
    text is never passed on."""
    content = note.get("content") or {}
    marks = [note.get("invitation")] + (note.get("invitations") or [])
    for name in ("venueid", "venue"):
        value = content.get(name)
        marks.append(value.get("value") if isinstance(value, dict) else value)
    return any("withdraw" in str(m).lower() for m in marks if m)
