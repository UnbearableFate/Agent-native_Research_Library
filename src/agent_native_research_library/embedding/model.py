"""SPECTER3 encoder wrapper with explicit, typed input roles.

SPECTER3 is asymmetric: *queries* get a task instruction, *documents* never do.
This module is the single place where that formatting happens. Callers choose a
``Role``; nothing here (or anywhere downstream) infers the role from batch or text
length.

Formatting follows the pinned model card (``allenai/specter3-base``)::

    q = model.encode([query], prompt=f"Instruct: {instruction}\\nQuery: ")
    d = model.encode([document])          # no instruction
"""

from __future__ import annotations

import enum
import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    import numpy as np

MODEL_ID = "allenai/specter3-base"
# Verified immutable revision of allenai/specter3-base (2026-12-09).
PINNED_REVISION = "6bacee4d34e870d3ea41680d2e176f46d844e5d4"
OUTPUT_DIM = 1024

# Bump when any instruction text or formatting rule below changes: it feeds the
# index fingerprint, and a change means vectors are no longer comparable.
INSTRUCTION_VERSION = "specter3-instr-v1"
DOCUMENT_FORMAT_VERSION = "specter3-doc-v1"

PASSAGE_INSTRUCTION = "Given a query, find relevant passages from scientific papers."
PAPER_INSTRUCTION = "Given a query, find relevant scientific papers using their title and abstract."


class Role(enum.StrEnum):
    """What the input text *is*. Chosen by the caller, never inferred."""

    DOCUMENT = "document"  # passages, paper title+abstract, symmetric inputs: no instruction
    QUERY_PASSAGE = "query_passage"  # query against passages
    QUERY_PAPER = "query_paper"  # query against papers (title+abstract)


_PROMPTS: dict[Role, str] = {
    Role.DOCUMENT: "",
    Role.QUERY_PASSAGE: f"Instruct: {PASSAGE_INSTRUCTION}\nQuery: ",
    Role.QUERY_PAPER: f"Instruct: {PAPER_INSTRUCTION}\nQuery: ",
}


def prompt_for(role: Role) -> str:
    return _PROMPTS[role]


class InputTooLongError(ValueError):
    """An input exceeds the configured token bound; we never truncate silently."""

    def __init__(self, index: int, tokens: int, limit: int) -> None:
        super().__init__(f"input[{index}] has {tokens} tokens, limit is {limit}")
        self.index = index
        self.tokens = tokens
        self.limit = limit


@dataclass(frozen=True)
class EncoderConfig:
    model_id: str = MODEL_ID
    revision: str = PINNED_REVISION
    device: str = "cuda"
    dtype: str = "bfloat16"  # bfloat16 | float32
    max_input_tokens: int = 4096
    batch_size: int = 16
    local_files_only: bool = False
    # Optional directory holding a plain copy of the pinned snapshot (with a REVISION marker
    # file). Used where the Hugging Face cache is not reachable, e.g. inside a container.
    model_path: str | None = None


@dataclass
class EncodeResult:
    vectors: np.ndarray  # (n, 1024) float32, L2-normalised in float32
    token_counts: list[int]  # tokens per input *including* any role instruction
    role: Role


@dataclass
class Specter3Encoder:
    config: EncoderConfig = field(default_factory=EncoderConfig)
    _model: Any = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    # -- lifecycle ---------------------------------------------------------
    def load(self) -> None:
        import torch
        from sentence_transformers import SentenceTransformer

        dtype = {"bfloat16": torch.bfloat16, "float32": torch.float32}[self.config.dtype]
        if self.config.model_path:
            marker = Path(self.config.model_path) / "REVISION"
            found = marker.read_text().strip() if marker.is_file() else "<missing>"
            if found != self.config.revision:
                raise RuntimeError(f"model dir revision {found} != pinned {self.config.revision}")
            model = SentenceTransformer(
                self.config.model_path,
                device=self.config.device,
                model_kwargs={"dtype": dtype},
                local_files_only=True,
            )
        else:
            model = SentenceTransformer(
                self.config.model_id,
                revision=self.config.revision,
                device=self.config.device,
                model_kwargs={"dtype": dtype},
                local_files_only=self.config.local_files_only,
            )
        model.max_seq_length = self.config.max_input_tokens
        dim = model.get_embedding_dimension()
        if dim != OUTPUT_DIM:
            raise RuntimeError(f"unexpected embedding dimension {dim}, expected {OUTPUT_DIM}")
        self._model = model

    @property
    def loaded(self) -> bool:
        return self._model is not None

    # -- fingerprint -------------------------------------------------------
    def fingerprint(self) -> dict[str, Any]:
        """Everything that makes vectors comparable. Persisted per dataset."""
        return {
            "model_id": self.config.model_id,
            "revision": self.config.revision,
            "dimension": OUTPUT_DIM,
            "pooling": "lasttoken",
            "normalization": "l2",
            "dtype": self.config.dtype,
            "max_input_tokens": self.config.max_input_tokens,
            "instruction_version": INSTRUCTION_VERSION,
            "document_format_version": DOCUMENT_FORMAT_VERSION,
        }

    def fingerprint_id(self) -> str:
        blob = json.dumps(self.fingerprint(), sort_keys=True).encode()
        return hashlib.blake2b(blob, digest_size=16).hexdigest()

    # -- encoding ----------------------------------------------------------
    def count_tokens(self, texts: list[str], role: Role) -> list[int]:
        self._require_loaded()
        prompt = prompt_for(role)
        enc = self._model.tokenizer([prompt + t for t in texts], add_special_tokens=True)
        return [len(ids) for ids in enc["input_ids"]]

    def encode(self, texts: list[str], role: Role) -> EncodeResult:
        """Encode ``texts`` under ``role``. Raises ``InputTooLongError``; never truncates."""
        import torch

        self._require_loaded()
        if not texts:
            raise ValueError("no input")
        counts = self.count_tokens(texts, role)
        for i, n in enumerate(counts):
            if n > self.config.max_input_tokens:
                raise InputTooLongError(i, n, self.config.max_input_tokens)
        prompt = prompt_for(role)
        with self._lock, torch.inference_mode():
            vec = self._model.encode(
                texts,
                prompt=prompt or None,
                batch_size=self.config.batch_size,
                convert_to_tensor=True,
                show_progress_bar=False,
            )
            # The model's Normalize module runs in the model dtype (bf16 gives norms
            # off by ~4e-3). Re-normalise in float32 so the contract is exact.
            vec = vec.float()
            vec = vec / vec.norm(dim=1, keepdim=True).clamp_min(1e-12)
            arr = vec.cpu().numpy()
        return EncodeResult(vectors=arr, token_counts=counts, role=role)

    def _require_loaded(self) -> None:
        if self._model is None:
            raise RuntimeError("encoder not loaded")
