"""Minimal local OpenAI-compatible embedding adapter for SPECTER3-base.

Endpoints: ``/healthz``, ``/v1/models``, ``/v1/embeddings``, ``/internal/encode``.

Role handling (SPECTER3 is asymmetric):
  * ``/v1/embeddings`` embeds as ``document`` unless the request carries an explicit
    ``input_type`` (``document`` | ``query_passage`` | ``query_paper``). That field is a
    non-standard extension; generic OpenAI clients (e.g. RAGFlow's provider) never send it
    and therefore always get raw document encoding. Role is never inferred from batch or
    text length.
  * ``/internal/encode`` is the typed operation used by the library's own retrieval wrapper.

No generation, no model other than the pinned one. Bound batch size, input tokens and
concurrency; every failure is an OpenAI-shaped error with a meaningful status.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .model import (
    MODEL_ID,
    OUTPUT_DIM,
    EncoderConfig,
    InputTooLongError,
    Role,
    Specter3Encoder,
    golden_check,
    runtime_info,
)

log = logging.getLogger("research_library.embedding")

# golden states that make the adapter refuse to embed (an unverified runtime still serves)
BLOCKING_GOLDEN = frozenset({"drift", "mismatch_config"})
MAX_BATCH = 64
MAX_CHARS_PER_INPUT = 200_000  # ~4096 tokens of dense text is far below this; cheap pre-filter
MAX_QUEUE_WAIT_S = 30.0


class EmbeddingRequest(BaseModel):
    model: str | None = None
    input: str | list[str]
    encoding_format: str | None = "float"
    dimensions: int | None = None
    user: str | None = None
    # Non-standard extension: explicit role. Absent => document.
    input_type: Role | None = None


class InternalEncodeRequest(BaseModel):
    role: Role
    texts: list[str] = Field(min_length=1)


class ApiError(HTTPException):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status_code=status, detail={"code": code, "message": message})


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": code, "code": code}},
    )


def create_app(
    encoder: Specter3Encoder,
    *,
    api_key: str | None = None,
    max_concurrency: int = 2,
    golden_path: Path | None = None,
    write_golden: bool = False,
) -> FastAPI:
    sem = asyncio.Semaphore(max_concurrency)
    state: dict[str, Any] = {"runtime": None, "golden": {"status": "unverified"}}

    def verify() -> dict[str, Any]:
        if golden_path is None:
            return {"status": "unverified", "reason": "no golden path configured"}
        return golden_check(encoder, golden_path, write_if_missing=write_golden)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if not encoder.loaded:
            encoder.load()
        try:
            state["runtime"] = runtime_info(encoder.config.device)
        except Exception as e:  # noqa: BLE001 - informational only; never block serving on it
            state["runtime"] = {"error": type(e).__name__}
        state["golden"] = verify()
        log.info("runtime=%s golden=%s", state["runtime"], state["golden"])
        yield

    app = FastAPI(title="specter3-embedding-adapter", lifespan=lifespan)

    def auth(request: Request) -> None:
        if not api_key:
            return
        header = request.headers.get("authorization", "")
        token = header[7:] if header.lower().startswith("bearer ") else ""
        if not hmac.compare_digest(token, api_key):
            raise ApiError(401, "invalid_api_key", "missing or invalid bearer token")

    def refuse_on_drift() -> None:
        """Fail closed *where vectors are produced*: RAGFlow calls /v1/embeddings directly, so
        the library's own checks cannot protect parses that are queued or already running."""
        g = state["golden"].get("status")
        if g in BLOCKING_GOLDEN:
            raise ApiError(
                503,
                "embedding_drift",
                f"golden-vector check is {g!r}: this runtime does not reproduce the recorded "
                "vectors, so it refuses to embed (restore the pinned environment or re-record)",
            )

    guard = [Depends(auth)]
    serving = [Depends(auth), Depends(refuse_on_drift)]

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        d = exc.detail
        return _error(exc.status_code, d["code"], d["message"])  # type: ignore[index]

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Strip request bodies from error output: they may be private paper text.
        errs = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]
        return _error(422, "invalid_request", f"invalid request: {errs}")

    async def _encode(texts: list[str], role: Role) -> tuple[Any, list[int]]:
        if len(texts) > MAX_BATCH:
            raise ApiError(413, "batch_too_large", f"batch of {len(texts)} > {MAX_BATCH}")
        for i, t in enumerate(texts):
            if not isinstance(t, str) or not t.strip():
                raise ApiError(422, "empty_input", f"input[{i}] is empty")
            if len(t) > MAX_CHARS_PER_INPUT:
                raise ApiError(
                    413, "input_too_long", f"input[{i}] exceeds {MAX_CHARS_PER_INPUT} chars"
                )
        try:
            await asyncio.wait_for(sem.acquire(), timeout=MAX_QUEUE_WAIT_S)
        except TimeoutError:
            raise ApiError(503, "overloaded", "encoder queue is full; retry later") from None
        t0 = time.perf_counter()
        try:
            res = await asyncio.to_thread(encoder.encode, texts, role)
        except InputTooLongError as e:
            raise ApiError(413, "input_too_long", str(e)) from e
        except RuntimeError as e:  # CUDA OOM etc.
            log.exception("encode failed")
            raise ApiError(500, "encode_failed", type(e).__name__) from e
        finally:
            sem.release()
        if not np.isfinite(res.vectors).all():  # JSON would carry NaN as null, with status 200
            raise ApiError(500, "encode_failed", "the model returned non-finite values")
        # Safe trace: role + sizes only, never raw text.
        log.info(
            "encode role=%s n=%d tokens=%d ms=%.0f",
            role.value,
            len(texts),
            sum(res.token_counts),
            (time.perf_counter() - t0) * 1000,
        )
        return res.vectors, res.token_counts

    @app.get("/healthz")
    async def healthz(deep: bool = False) -> JSONResponse:
        """``deep=1`` re-runs the golden-vector comparison (a few GPU forward passes).

        ``status`` is ``drift`` when this runtime no longer reproduces the recorded vectors:
        the library refuses to index or search against it rather than mix vector spaces.
        """
        if deep and encoder.loaded:
            async with sem:
                state["golden"] = await asyncio.to_thread(verify)
        golden = state["golden"]
        status = "loading"
        if encoder.loaded:
            status = "drift" if golden.get("status") in BLOCKING_GOLDEN else "ok"
        body = {
            "status": status,
            "model": MODEL_ID,
            "dimension": OUTPUT_DIM,
            "fingerprint_id": encoder.fingerprint_id(),
            "fingerprint": encoder.fingerprint(),
            "device": encoder.config.device,
            "runtime": state["runtime"],  # informational: not part of the fingerprint
            "golden": golden,
        }
        # 503 makes the compose healthcheck (and any load balancer) see the drift as unhealthy
        return JSONResponse(body, status_code=503) if status == "drift" else JSONResponse(body)

    @app.get("/v1/models", dependencies=guard)
    async def models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [{"id": MODEL_ID, "object": "model", "created": 0, "owned_by": "allenai"}],
        }

    @app.post("/v1/embeddings", dependencies=serving)
    async def embeddings(req: EmbeddingRequest) -> dict[str, Any]:
        if req.model not in (None, MODEL_ID, "specter3-base"):
            raise ApiError(404, "model_not_found", f"only {MODEL_ID} is served")
        if req.encoding_format not in (None, "float"):
            raise ApiError(422, "unsupported_encoding", "only encoding_format=float is supported")
        if req.dimensions not in (None, OUTPUT_DIM):
            raise ApiError(422, "unsupported_dimensions", f"only dimensions={OUTPUT_DIM}")
        texts = [req.input] if isinstance(req.input, str) else list(req.input)
        if not texts:
            raise ApiError(422, "empty_input", "input is empty")
        role = req.input_type or Role.DOCUMENT
        vecs, counts = await _encode(texts, role)
        total = int(sum(counts))
        return {
            "object": "list",
            "model": MODEL_ID,
            "data": [
                {"object": "embedding", "index": i, "embedding": v.tolist()}
                for i, v in enumerate(vecs)
            ],
            "usage": {"prompt_tokens": total, "total_tokens": total},
        }

    @app.post("/internal/encode", dependencies=serving)
    async def internal_encode(req: InternalEncodeRequest) -> dict[str, Any]:
        vecs, counts = await _encode(req.texts, req.role)
        return {
            "role": req.role.value,
            "dimension": OUTPUT_DIM,
            "token_counts": counts,
            "vectors": [v.tolist() for v in vecs],
            "fingerprint_id": encoder.fingerprint_id(),
        }

    return app


def main() -> None:
    p = argparse.ArgumentParser(description="SPECTER3-base local embedding adapter")
    p.add_argument("--host", default=os.environ.get("EMBED_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("EMBED_PORT", "8610")))
    p.add_argument("--device", default=os.environ.get("EMBED_DEVICE", "cuda"))
    p.add_argument(
        "--dtype",
        default=os.environ.get("EMBED_DTYPE", "bfloat16"),
        choices=["bfloat16", "float32"],
    )
    p.add_argument(
        "--max-input-tokens",
        type=int,
        default=int(os.environ.get("EMBED_MAX_INPUT_TOKENS", "4096")),
    )
    p.add_argument("--batch-size", type=int, default=int(os.environ.get("EMBED_BATCH_SIZE", "16")))
    p.add_argument("--model-path", default=os.environ.get("EMBED_MODEL_PATH") or None)
    p.add_argument(
        "--max-concurrency", type=int, default=int(os.environ.get("EMBED_MAX_CONCURRENCY", "2"))
    )
    p.add_argument("--golden-path", default=os.environ.get("EMBED_GOLDEN_PATH") or None)
    p.add_argument(
        "--write-golden",
        action="store_true",
        default=os.environ.get("EMBED_GOLDEN_WRITE") == "1",
        help="record the golden vectors if none exist (trust on first use; do this once, from "
        "the build an index is made with)",
    )
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    api_key = os.environ.get("EMBED_API_KEY") or None
    if api_key is None and args.host not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit("refusing to bind a non-loopback address without EMBED_API_KEY")
    encoder = Specter3Encoder(
        EncoderConfig(
            device=args.device,
            dtype=args.dtype,
            max_input_tokens=args.max_input_tokens,
            batch_size=args.batch_size,
            model_path=args.model_path,
        )
    )
    app = create_app(
        encoder,
        api_key=api_key,
        max_concurrency=args.max_concurrency,
        golden_path=Path(args.golden_path) if args.golden_path else None,
        write_golden=args.write_golden,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
