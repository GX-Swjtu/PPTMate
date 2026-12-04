"""Keep one Mem0 vector per memory when the gateway rejects an oversized input."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

import numpy as np
from openai import APIStatusError

if TYPE_CHECKING:
    from mem0.embeddings.openai import OpenAIEmbedding


# Same chunking and pooling used to migrate the existing BGE-M3 memories.
_CHUNK_CHARS = 3000


def _input_too_large(error: APIStatusError, input_chars: int) -> bool:
    if error.status_code == 413:
        return True
    if error.status_code != 400:
        return False
    message = error.message.lower()
    if any(
        marker in message
        for marker in (
            "context_length_exceeded",
            "maximum context length",
            "input is too long",
            "input too long",
            "too many tokens",
            "maximum input length",
        )
    ):
        return True
    # This gateway masks the provider's length error as a generic upstream 400.
    return input_chars >= _CHUNK_CHARS and "upstream returned 400" in message


class ChunkingMemoryEmbedder:
    def __init__(self, embedder: OpenAIEmbedding):
        self.embedder = embedder

    def _embed_parts(
        self, text: str, memory_action: str | None
    ) -> Iterator[tuple[int, list[float]]]:
        try:
            vector = self.embedder.embed(text, memory_action)
        except APIStatusError as error:
            if len(text) < 2 or not _input_too_large(error, len(text)):
                raise
        else:
            yield len(text), vector
            return

        size = _CHUNK_CHARS if len(text) > _CHUNK_CHARS else (len(text) + 1) // 2
        for start in range(0, len(text), size):
            yield from self._embed_parts(text[start : start + size], memory_action)

    def embed(self, text: str, memory_action: str | None = None) -> list[float]:
        parts = list(self._embed_parts(text, memory_action))
        if len(parts) == 1:
            return parts[0][1]

        pooled = np.zeros(self.embedder.config.embedding_dims, dtype=np.float64)
        for length, vector in parts:
            values = np.asarray(vector, dtype=np.float64)
            norm = np.linalg.norm(values)
            if values.shape != pooled.shape or not np.isfinite(norm) or norm == 0:
                raise ValueError("Invalid Mem0 embedding for a text chunk")
            pooled += length * (values / norm)
        norm = np.linalg.norm(pooled)
        if not np.isfinite(norm) or norm == 0:
            raise ValueError("Invalid pooled Mem0 embedding")
        return (pooled / norm).tolist()

    def embed_batch(self, texts: list[str], memory_action: str = "add") -> list[list[float]]:
        if len(texts) == 1:
            return [self.embed(texts[0], memory_action)]
        try:
            return self.embedder.embed_batch(texts, memory_action)
        except APIStatusError as error:
            if not _input_too_large(error, sum(map(len, texts))):
                raise
        return [self.embed(text, memory_action) for text in texts]
