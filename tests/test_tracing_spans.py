"""Product embed/rerank open LangSmith spans; warmup paths do not."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest

from src import embeddings as embeddings_mod
from src import rerank as rerank_mod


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


def test_embed_texts_opens_span(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        embeddings_mod,
        "span",
        lambda *args, **kwargs: _capture_span(opened, *args, **kwargs),
    )
    monkeypatch.setattr(embeddings_mod, "record_model_usage", lambda **kwargs: None)
    fake_model = MagicMock()
    fake_model.embed.return_value = [MagicMock(tolist=lambda: [0.1, 0.2])]
    monkeypatch.setattr(embeddings_mod, "_model", lambda: fake_model)

    vectors = embeddings_mod.embed_texts(["hello case study"])
    assert vectors == [[0.1, 0.2]]
    assert opened == ["embed_texts"]
    fake_model.embed.assert_called_once_with(["hello case study"])


def test_embed_texts_warmup_skips_span(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        embeddings_mod,
        "span",
        lambda *args, **kwargs: _capture_span(opened, *args, **kwargs),
    )
    fake_model = MagicMock()
    fake_model.embed.return_value = [MagicMock(tolist=lambda: [0.0])]
    monkeypatch.setattr(embeddings_mod, "_model", lambda: fake_model)

    vectors = embeddings_mod.embed_texts(["warmup"])
    assert vectors == [[0.0]]
    assert opened == []


def test_rerank_texts_opens_span(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        rerank_mod,
        "span",
        lambda *args, **kwargs: _capture_span(opened, *args, **kwargs),
    )
    monkeypatch.setattr(rerank_mod, "record_model_usage", lambda **kwargs: None)
    fake_model = MagicMock()
    fake_model.rerank.return_value = [0.9, 0.2]
    monkeypatch.setattr(rerank_mod, "_model", lambda: fake_model)

    scores = rerank_mod.rerank_texts("fintech", ["a", "b"])
    assert scores == [0.9, 0.2]
    assert opened == ["rerank_texts"]
    fake_model.rerank.assert_called_once()


def test_rerank_texts_warmup_skips_span(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        rerank_mod,
        "span",
        lambda *args, **kwargs: _capture_span(opened, *args, **kwargs),
    )
    fake_model = MagicMock()
    fake_model.rerank.return_value = [0.0]
    monkeypatch.setattr(rerank_mod, "_model", lambda: fake_model)

    scores = rerank_mod.rerank_texts("warmup", ["warmup"])
    assert scores == [0.0]
    assert opened == []
