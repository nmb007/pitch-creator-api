"""Local cross-encoder reranker. Tests replace ``rerank_texts`` so the model is not downloaded."""

from __future__ import annotations

import time
from functools import lru_cache

from src.config import settings
from src.costs.calc import chars_as_tokens
from src.costs.record import record_model_usage
from src.tracing import span


@lru_cache(maxsize=1)
def _model():  # noqa: ANN202
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder(settings.RERANK_MODEL)


def rerank_texts(query: str, documents: list[str]) -> list[float]:
    """Score each document against the query. Higher means more relevant."""
    if not documents:
        return []
    # Leave headroom inside RERANK_MAX_LENGTH for the chunk text.
    capped = query.strip()[: settings.RERANK_QUERY_CHARS]
    # Startup warmup in main.py; do not count it as product usage.
    if capped == "warmup" and documents == ["warmup"]:
        return list(_model().rerank(capped, documents))
    char_count = len(capped) + sum(len(doc) for doc in documents)
    with span(
        "rerank_texts",
        run_type="chain",
        inputs={
            "model": settings.RERANK_MODEL,
            "document_count": len(documents),
            "char_count": char_count,
        },
    ) as outputs:
        started = time.perf_counter()
        scores = list(_model().rerank(capped, documents))
        duration_ms = int((time.perf_counter() - started) * 1000)
        record_model_usage(
            call_name="rerank_texts",
            provider="local",
            model=settings.RERANK_MODEL,
            prompt_tokens=chars_as_tokens(char_count),
            completion_tokens=0,
            duration_ms=duration_ms,
            cost_basis="cpu_time",
        )
        outputs["model"] = settings.RERANK_MODEL
        outputs["document_count"] = len(documents)
        outputs["char_count"] = char_count
        return scores
