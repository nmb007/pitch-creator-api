"""Thin LangSmith span helper for non-LangChain work (embed, SQL, rerank)."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from langsmith import trace


def _tracing_enabled() -> bool:
    value = (os.environ.get("LANGSMITH_TRACING") or "").strip().lower()
    return value in {"true", "1", "yes"}


@contextmanager
def span(
    name: str,
    *,
    run_type: str = "chain",
    inputs: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    """Open a child LangSmith run. Caller fills the yielded dict with outputs.

    With ``LANGSMITH_TRACING`` off, yields an empty dict and does not contact LangSmith.
    """
    outputs: dict[str, Any] = {}
    if not _tracing_enabled():
        yield outputs
        return
    with trace(name, run_type=run_type, inputs=inputs or {}) as run:  # type: ignore[arg-type]
        try:
            yield outputs
        finally:
            if outputs:
                run.end(outputs=outputs)
