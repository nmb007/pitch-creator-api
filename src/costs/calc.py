"""Convert token counts or CPU time into USD."""

from __future__ import annotations

from src.config import settings
from src.costs.prices import token_price_for


def tokens_cost_usd(
    *,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> float | None:
    """Dollar cost from published per-1M rates. None when the model has no rate."""
    price = token_price_for(model)
    if price is None:
        return None
    return (
        prompt_tokens * price.input_per_1m_usd / 1_000_000
        + completion_tokens * price.output_per_1m_usd / 1_000_000
    )


def cpu_cost_usd(*, duration_ms: int) -> float | None:
    """Dollar cost from wall time and MACHINE_HOURLY_USD. None when the rate is unset."""
    hourly = settings.MACHINE_HOURLY_USD
    if hourly is None or hourly <= 0:
        return None
    return (duration_ms / 1000.0) * hourly / 3600.0


def chars_as_tokens(char_count: int) -> int:
    """Rough token estimate for local embed/rerank (about four characters per token)."""
    if char_count <= 0:
        return 0
    return max(1, char_count // 4)
