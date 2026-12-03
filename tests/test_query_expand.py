"""Unit tests for LLM search-query expansion (mocked LLM / cache)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.pitches import query_expand as qe


def test_normalize_expanded_query_accepts_valid_terms() -> None:
    assert (
        qe.normalize_expanded_query(
            "healthcare medical health clinical hospital",
            "healthcare",
        )
        == "healthcare medical health clinical hospital"
    )


def test_normalize_expanded_query_rejects_too_short() -> None:
    assert qe.normalize_expanded_query("healthcare medical", "healthcare") is None


def test_normalize_expanded_query_clamps_too_long() -> None:
    words = " ".join(f"w{i}" for i in range(15))
    # Must keep an original token.
    raw = f"healthcare {words}"
    out = qe.normalize_expanded_query(raw, "healthcare")
    assert out is not None
    assert len(out.split()) == 6
    assert out.split()[0] == "healthcare"


def test_normalize_expanded_query_requires_every_original_word() -> None:
    assert (
        qe.normalize_expanded_query(
            "fintech payments wallet banking mobile",
            "healthcare",
        )
        is None
    )
    assert (
        qe.normalize_expanded_query(
            "ecommerce online store retail shop",
            "ecommerce marketplace",
        )
        is None
    )


def test_expand_skips_queries_longer_than_two_words(monkeypatch) -> None:  # noqa: ANN001
    from contextlib import contextmanager
    from typing import Any, Iterator

    def boom(**kwargs):  # noqa: ANN003
        raise AssertionError("should not call the model")

    captured: list[dict[str, Any]] = []

    @contextmanager
    def fake_span(
        name: str,
        *,
        run_type: str = "chain",
        inputs: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        outputs: dict[str, Any] = {}
        yield outputs
        captured.append({"name": name, "outputs": dict(outputs)})

    monkeypatch.setattr(qe, "complete_json", boom)
    monkeypatch.setattr(qe, "span", fake_span)
    assert qe.expand_search_query("travel flight hotel") == "travel flight hotel"
    assert captured == [
        {
            "name": "expand_search_query",
            "outputs": {
                "outcome": "skipped",
                "expanded_query": "travel flight hotel",
            },
        }
    ]


def test_expand_search_query_uses_cache(monkeypatch, tmp_path: Path) -> None:  # noqa: ANN001
    calls: list[str] = []

    def fake_complete(**kwargs):  # noqa: ANN003
        calls.append(kwargs["user"])
        return {"expanded_query": "healthcare medical clinical hospital patient"}

    monkeypatch.setattr(qe, "complete_json", fake_complete)
    monkeypatch.setattr(qe, "_cache_path_for", lambda query: tmp_path / f"{query}.json")

    first = qe.expand_search_query("healthcare")
    second = qe.expand_search_query("healthcare")
    assert first == "healthcare medical clinical hospital patient"
    assert second == first
    assert len(calls) == 1
    assert (tmp_path / "healthcare.json").exists()


def test_expand_search_query_fails_open(monkeypatch, tmp_path: Path) -> None:  # noqa: ANN001
    def boom(**kwargs):  # noqa: ANN003
        raise RuntimeError("llm down")

    monkeypatch.setattr(qe, "complete_json", boom)
    monkeypatch.setattr(qe, "_cache_path_for", lambda query: tmp_path / "x.json")
    assert qe.expand_search_query("healthcare") == "healthcare"


def test_expand_search_query_rejects_bad_payload(monkeypatch, tmp_path: Path) -> None:  # noqa: ANN001
    monkeypatch.setattr(qe, "complete_json", lambda **kwargs: {"expanded_query": "nope"})
    monkeypatch.setattr(qe, "_cache_path_for", lambda query: tmp_path / "bad.json")
    assert qe.expand_search_query("healthcare") == "healthcare"
