"""Write one model_usage row. Failures are logged and never raise to callers."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from src.costs.calc import cpu_cost_usd, tokens_cost_usd
from src.costs.models import ModelUsage
from src.costs.scope import current_usage

logger = logging.getLogger(__name__)

# Tests monkeypatch this. Production resolves it lazily to avoid a circular
# import when src.database loads ModelUsage through this package.
get_sync_session = None


def _clip(value: str | None, limit: int) -> str:
    text = value or ""
    if len(text) <= limit:
        return text
    return text[:limit]


def record_model_usage(
    *,
    call_name: str,
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    duration_ms: int = 0,
    cost_basis: str,
    feature: str | None = None,
    pitch_id: UUID | None = None,
    deck_id: UUID | None = None,
    scenario_id: str | None = None,
) -> None:
    """Persist usage for one model call. Safe to call from product paths."""
    session_factory = get_sync_session
    if session_factory is None:
        from src.database import get_sync_session as session_factory

    ctx = current_usage()
    resolved_feature = feature if feature is not None else (ctx.feature or "")
    resolved_pitch = pitch_id if pitch_id is not None else ctx.pitch_id
    resolved_deck = deck_id if deck_id is not None else ctx.deck_id
    resolved_scenario = scenario_id if scenario_id is not None else ctx.scenario_id

    if cost_basis == "tokens":
        cost = tokens_cost_usd(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
    elif cost_basis == "cpu_time":
        cost = cpu_cost_usd(duration_ms=duration_ms)
    else:
        cost = None

    try:
        with session_factory() as session:
            session.add(
                ModelUsage(
                    feature=_clip(resolved_feature, 64),
                    call_name=_clip(call_name, 200),
                    provider=_clip(provider, 32),
                    model=_clip(model, 200),
                    prompt_tokens=max(0, int(prompt_tokens)),
                    completion_tokens=max(0, int(completion_tokens)),
                    duration_ms=max(0, int(duration_ms)),
                    cost_usd=cost,
                    cost_basis=_clip(cost_basis, 16),
                    pitch_id=resolved_pitch,
                    deck_id=resolved_deck,
                    scenario_id=_clip(resolved_scenario, 64) if resolved_scenario else None,
                )
            )
            session.commit()
    except Exception:
        logger.exception(
            "model_usage write failed call_name=%s model=%s feature=%s",
            call_name,
            model,
            resolved_feature,
        )


def tokens_from_usage_metadata(usage: Any) -> tuple[int, int]:
    """Read prompt and completion counts from LangChain usage_metadata."""
    if not isinstance(usage, dict):
        return 0, 0
    prompt = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    completion = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    details = usage.get("output_token_details")
    if isinstance(details, dict):
        reasoning = int(details.get("reasoning") or details.get("reasoning_tokens") or 0)
        # Count reasoning as output when reported separately and not already included.
        if reasoning > 0 and completion == 0:
            completion = reasoning
        elif reasoning > completion:
            completion = reasoning
    return max(0, prompt), max(0, completion)


def tokens_from_message(message: Any) -> tuple[int, int]:
    usage = getattr(message, "usage_metadata", None)
    if usage is None and isinstance(message, dict):
        usage = message.get("usage_metadata")
    return tokens_from_usage_metadata(usage)
