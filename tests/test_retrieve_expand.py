"""_retrieve uses expanded query for recall and original for rerank."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Iterator

from src.pitches import tools as pitch_tools


@contextmanager
def _capture_span(
    opened: list[str],
    name: str,
    *,
    run_type: str = "chain",
    inputs: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    opened.append(name)
    outputs: dict[str, Any] = {}
    yield outputs


def test_retrieve_embeds_expanded_and_reranks_original(monkeypatch) -> None:  # noqa: ANN001
    embedded: list[str] = []
    keyword_q: list[str] = []
    rerank_queries: list[str] = []
    opened: list[str] = []

    monkeypatch.setattr(
        pitch_tools,
        "expand_search_query",
        lambda query: "healthcare medical clinical hospital patient",
    )
    monkeypatch.setattr(
        pitch_tools,
        "span",
        lambda *args, **kwargs: _capture_span(opened, *args, **kwargs),
    )

    def fake_embed(texts: list[str]) -> list[list[float]]:
        embedded.extend(texts)
        from src.config import settings

        return [[0.1] * settings.EMBEDDING_DIMENSIONS for _ in texts]

    monkeypatch.setattr(pitch_tools, "embed_texts", fake_embed)

    class FakeResult:
        def all(self):  # noqa: ANN201
            return []

    class FakeSession:
        def execute(self, statement, params=None):  # noqa: ANN001
            if params and "q" in params:
                keyword_q.append(params["q"])
            return FakeResult()

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *args):  # noqa: ANN001
            return False

    monkeypatch.setattr(pitch_tools, "get_sync_session", lambda: FakeSession())

    def fake_rerank(query: str, documents: list[str]) -> list[float]:
        rerank_queries.append(query)
        return [0.0 for _ in documents]

    monkeypatch.setattr(pitch_tools, "rerank_texts", fake_rerank)

    assert pitch_tools._retrieve("healthcare") == []
    assert embedded == ["healthcare medical clinical hospital patient"]
    assert keyword_q == ["healthcare medical clinical hospital patient"]
    assert rerank_queries == []  # no candidates → no rerank
    assert opened == ["vector_search", "keyword_search"]


def test_retrieve_reranks_with_original_when_candidates_exist(monkeypatch) -> None:  # noqa: ANN001
    rerank_queries: list[str] = []

    monkeypatch.setattr(
        pitch_tools,
        "expand_search_query",
        lambda query: "healthcare medical clinical hospital patient",
    )
    from src.config import settings

    monkeypatch.setattr(
        pitch_tools,
        "embed_texts",
        lambda texts: [[0.1] * settings.EMBEDDING_DIMENSIONS],
    )

    row = SimpleNamespace(
        chunk_id="c1",
        study_id="s1",
        version_id="v1",
        title="Umwella",
        category="Arbisoft Case Studies",
        chunk_text="healthcare access",
        background="",
        challenge="",
        approach="",
        solution="",
        outcome="",
        tech_stack="healthcare access",
        distance=0.1,
        rank=1.0,
        phrase_hit=1,
    )

    class FakeResult:
        def __init__(self, rows):  # noqa: ANN001
            self._rows = rows

        def all(self):  # noqa: ANN201
            return self._rows

    class FakeSession:
        def __init__(self):
            self.calls = 0

        def execute(self, statement, params=None):  # noqa: ANN001
            self.calls += 1
            # First execute = vector, second = keyword
            return FakeResult([row])

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *args):  # noqa: ANN001
            return False

    monkeypatch.setattr(pitch_tools, "get_sync_session", lambda: FakeSession())
    monkeypatch.setattr(
        pitch_tools,
        "rerank_texts",
        lambda query, documents: rerank_queries.append(query) or [1.0 for _ in documents],
    )
    monkeypatch.setattr(
        pitch_tools,
        "group_studies_by_best_chunk",
        lambda scored, **kwargs: scored,
    )

    result = pitch_tools._retrieve("healthcare")
    assert rerank_queries == ["healthcare"]
    assert result
