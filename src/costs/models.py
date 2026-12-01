"""Persisted model call usage for feature cost rollups."""

from __future__ import annotations

from uuid import UUID

from sqlmodel import Field

from src.models import TimestampModel, UUIDModel


class ModelUsage(UUIDModel, TimestampModel, table=True):
    __tablename__ = "model_usage"

    feature: str = Field(default="", max_length=64, index=True)
    call_name: str = Field(default="", max_length=200)
    provider: str = Field(default="", max_length=32)
    model: str = Field(default="", max_length=200)
    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    duration_ms: int = Field(default=0)
    cost_usd: float | None = Field(default=None)
    cost_basis: str = Field(default="", max_length=16)
    pitch_id: UUID | None = Field(default=None, index=True)
    deck_id: UUID | None = Field(default=None, index=True)
    scenario_id: str | None = Field(default=None, max_length=64, index=True)
