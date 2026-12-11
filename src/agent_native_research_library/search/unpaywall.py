"""Unpaywall: legal open-access PDF location for a DOI. https://unpaywall.org/products/api

Unpaywall requires a contact e-mail on every request. It is only used when the owner has
configured ``library.contact``; otherwise this resolver is skipped (nothing is sent).
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import (
    REQUEST_TIMEOUT_S,
    USER_AGENT_BASE,
    ProviderError,
    get_with_retry,
    shared_limiter,
)

API = "https://api.unpaywall.org/v2"
UNPAYWALL_LIMITER = shared_limiter("unpaywall", 0.2)


async def best_oa_pdf(
    doi: str, contact: str, *, client: httpx.AsyncClient | None = None, sleep: Any = None
) -> tuple[str | None, str | None]:
    """Return ``(pdf_url, license)`` for the best legal OA copy, or ``(None, None)``."""
    own = client is None
    http = client or httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_S, headers={"User-Agent": USER_AGENT_BASE}
    )
    kw: dict[str, Any] = {"sleep": sleep} if sleep else {}
    try:
        r = await get_with_retry(
            http,
            f"{API}/{doi}",
            provider="unpaywall",
            params={"email": contact},
            limiter=UNPAYWALL_LIMITER,
            **kw,
        )
    except ProviderError as e:
        if e.status == 404:
            return None, None
        raise
    finally:
        if own:
            await http.aclose()
    loc = r.json().get("best_oa_location") or {}
    return loc.get("url_for_pdf"), loc.get("license")
