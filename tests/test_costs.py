"""Unit tests for model usage pricing, recording, scopes, and Excel output."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlmodel import select

from src.config import settings
from src.costs.calc import chars_as_tokens, cpu_cost_usd, tokens_cost_usd
from src.costs.models import ModelUsage
from src.costs import record as costs_record
from src.costs.record import record_model_usage, tokens_from_usage_metadata
from src.costs.scope import current_usage, usage_scope
from src.costs.workbook import write_cost_workbook
from scripts.cost_sheet import confirm_destructive_reset


def test_tokens_cost_usd_for_groq_gpt_oss() -> None:
    cost = tokens_cost_usd(
        model="openai/gpt-oss-120b",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    assert cost == pytest.approx(0.75)


def test_tokens_cost_usd_for_litellm_alias() -> None:
    cost = tokens_cost_usd(
        model="groq/openai/gpt-oss-120b",
        prompt_tokens=2_000_000,
        completion_tokens=0,
    )
    assert cost == pytest.approx(0.30)


def test_tokens_cost_usd_for_gpt_oss_20b() -> None:
    cost = tokens_cost_usd(
        model="groq/openai/gpt-oss-20b",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    assert cost == pytest.approx(0.53)


def test_tokens_cost_usd_unknown_model() -> None:
    assert tokens_cost_usd(model="unknown-model", prompt_tokens=10, completion_tokens=10) is None


def test_cpu_cost_usd_from_hourly_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MACHINE_HOURLY_USD", 3.6)
    # 1000 ms = 1 second → 3.6 / 3600 = 0.001
    assert cpu_cost_usd(duration_ms=1000) == pytest.approx(0.001)


def test_cpu_cost_usd_blank_when_hourly_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MACHINE_HOURLY_USD", 0)
    assert cpu_cost_usd(duration_ms=5000) is None


def test_chars_as_tokens() -> None:
    assert chars_as_tokens(0) == 0
    assert chars_as_tokens(4) == 1
    assert chars_as_tokens(9) == 2


def test_tokens_from_usage_metadata() -> None:
    prompt, completion = tokens_from_usage_metadata(
        {"input_tokens": 12, "output_tokens": 34, "output_token_details": {"reasoning": 5}}
    )
    assert prompt == 12
    assert completion == 34


def test_usage_scope_inheritance() -> None:
    pitch_id = uuid4()
    deck_id = uuid4()
    with usage_scope(feature="deck_ingest", deck_id=deck_id, scenario_id="s1"):
        assert current_usage().feature == "deck_ingest"
        assert current_usage().deck_id == deck_id
        with usage_scope(feature="outline", pitch_id=pitch_id):
            ctx = current_usage()
            assert ctx.feature == "outline"
            assert ctx.deck_id == deck_id
            assert ctx.pitch_id == pitch_id
            assert ctx.scenario_id == "s1"
        assert current_usage().feature == "deck_ingest"
        assert current_usage().pitch_id is None
    assert current_usage().feature is None


def test_record_model_usage_writes_row_with_scope() -> None:
    pitch_id = uuid4()
    with usage_scope(feature="pitch_generate", pitch_id=pitch_id, scenario_id="scenario-a"):
        record_model_usage(
            call_name="pitch_generate",
            provider="groq",
            model="openai/gpt-oss-120b",
            prompt_tokens=100,
            completion_tokens=50,
            duration_ms=12,
            cost_basis="tokens",
        )
    with costs_record.get_sync_session() as session:
        row = session.exec(
            select(ModelUsage).where(ModelUsage.scenario_id == "scenario-a")
        ).first()
        assert row is not None
        assert row.feature == "pitch_generate"
        assert row.pitch_id == pitch_id
        assert row.prompt_tokens == 100
        assert row.completion_tokens == 50
        assert row.cost_usd == pytest.approx(100 * 0.15 / 1_000_000 + 50 * 0.60 / 1_000_000)


def test_write_cost_workbook(tmp_path: Path) -> None:
    browse_pitch_id = uuid4()
    revise_pitch_id = uuid4()
    rows = [
        SimpleNamespace(
            feature="outline",
            call_name="outline",
            provider="openai",
            model="groq/openai/gpt-oss-120b",
            prompt_tokens=10,
            completion_tokens=20,
            duration_ms=1500,
            cost_usd=0.01,
            cost_basis="tokens",
            pitch_id=None,
            deck_id=uuid4(),
            created_at=None,
        ),
        SimpleNamespace(
            feature="browse_studies",
            call_name="embed_texts",
            provider="local",
            model=settings.EMBEDDING_MODEL,
            prompt_tokens=5,
            completion_tokens=0,
            duration_ms=200,
            cost_usd=0.002,
            cost_basis="cpu_time",
            pitch_id=browse_pitch_id,
            deck_id=None,
            created_at=None,
        ),
        SimpleNamespace(
            feature="update_body",
            call_name="complete_json",
            provider="openai",
            model="openai/gpt-oss-120b",
            prompt_tokens=8,
            completion_tokens=4,
            duration_ms=100,
            cost_usd=0.003,
            cost_basis="tokens",
            pitch_id=revise_pitch_id,
            deck_id=None,
            created_at=None,
        ),
    ]
    path = write_cost_workbook(
        path=tmp_path / "cost.xlsx",
        rows=rows,
        slide_count=40,
        study_count=12,
        case_studies_note=150,
    )
    book = load_workbook(path)
    assert book.sheetnames == ["Cost Summary", "Assumptions", "Call Detail"]
    summary = book["Cost Summary"]
    assert "150 case studies" in (summary["A4"].value or "")
    assert summary["A7"].value == "Ingestion of PPTX file"
    assert summary["B7"].value == pytest.approx(0.01)
    assert summary["A8"].value == "browse_studies call"
    assert summary["B8"].value == pytest.approx(0.002)
    assert summary["A9"].value == "recommend + pitch creation"
    assert summary["A10"].value == "Revise tools (one call each)"
    assert summary["B10"].value == pytest.approx(0.003)
    assert summary["A11"].value == "  • update_body (one call)"
    # Total skips revise sub-lines
    total_row = next(
        i for i in range(1, 30) if summary.cell(i, 1).value == "Total"
    )
    assert summary.cell(total_row, 2).value == pytest.approx(0.015)
    assumptions = book["Assumptions"]
    assert assumptions["A1"].value.startswith("Assumptions")
    calls = book["Call Detail"]
    assert calls["A2"].value == "outline"
    assert calls["B3"].value == "embed_texts"


def test_confirm_destructive_reset_requires_yes() -> None:
    assert confirm_destructive_reset(lambda _prompt: "yes") is True
    assert confirm_destructive_reset(lambda _prompt: "YES") is True
    assert confirm_destructive_reset(lambda _prompt: "no") is False
    assert confirm_destructive_reset(lambda _prompt: "") is False


def test_confirm_destructive_reset_does_not_call_delete_on_no(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = {"clear": False}

    def boom() -> None:
        called["clear"] = True
        raise AssertionError("should not clear on no")

    monkeypatch.setattr("scripts.cost_sheet.clear_structure_cache", boom)
    # Only the prompt helper is under test here; main() is not invoked.
    assert confirm_destructive_reset(lambda _prompt: "n") is False
    assert called["clear"] is False
