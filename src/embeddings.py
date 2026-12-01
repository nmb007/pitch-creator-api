"""Local embedding model. Tests replace ``embed_texts`` so the model is not downloaded."""

from __future__ import annotations

import time
from functools import lru_cache

from src.config import settings
from src.costs.calc import chars_as_tokens
from src.costs.record import record_model_usage


@lru_cache(maxsize=1)
def _model():  # noqa: ANN202
    from fastembed import TextEmbedding

    return TextEmbedding(settings.EMBEDDING_MODEL)


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    # Startup warmup in main.py; do not count it as product usage.
    if texts == ["warmup"]:
        return [vector.tolist() for vector in _model().embed(texts)]
    started = time.perf_counter()
    vectors = [vector.tolist() for vector in _model().embed(texts)]
    duration_ms = int((time.perf_counter() - started) * 1000)
    char_count = sum(len(text) for text in texts)
    record_model_usage(
        call_name="embed_texts",
        provider="local",
        model=settings.EMBEDDING_MODEL,
        prompt_tokens=chars_as_tokens(char_count),
        completion_tokens=0,
        duration_ms=duration_ms,
        cost_basis="cpu_time",
    )
    return vectors
