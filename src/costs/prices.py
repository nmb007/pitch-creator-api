"""Published model token prices and local CPU pricing inputs."""

from __future__ import annotations

from dataclasses import dataclass

# Groq on-demand pricing for openai/gpt-oss-120b and openai/gpt-oss-20b.
# Source: https://console.groq.com/docs/model/openai/gpt-oss-120b,
# https://console.groq.com/docs/model/openai/gpt-oss-20b, and
# https://home.cloud.groq.io/pricing — verified 2026-11-30 / 2026-12-07.
GROQ_GPT_OSS_120B_INPUT_PER_1M_USD = 0.15
GROQ_GPT_OSS_120B_OUTPUT_PER_1M_USD = 0.60
GROQ_GPT_OSS_20B_INPUT_PER_1M_USD = 0.17
GROQ_GPT_OSS_20B_OUTPUT_PER_1M_USD = 0.36
GROQ_PRICE_AS_OF = "2026-11-30"
GROQ_PRICE_SOURCE = "https://console.groq.com/docs/model/openai/gpt-oss-120b"
GROQ_20B_PRICE_AS_OF = "2026-12-07"
GROQ_20B_PRICE_SOURCE = "https://console.groq.com/docs/model/openai/gpt-oss-20b"


@dataclass(frozen=True)
class TokenPrice:
    """USD cost per 1 million input and output tokens."""

    model: str
    input_per_1m_usd: float
    output_per_1m_usd: float
    as_of: str
    source: str


TOKEN_PRICES: dict[str, TokenPrice] = {
    "openai/gpt-oss-120b": TokenPrice(
        model="openai/gpt-oss-120b",
        input_per_1m_usd=GROQ_GPT_OSS_120B_INPUT_PER_1M_USD,
        output_per_1m_usd=GROQ_GPT_OSS_120B_OUTPUT_PER_1M_USD,
        as_of=GROQ_PRICE_AS_OF,
        source=GROQ_PRICE_SOURCE,
    ),
    # LiteLLM id used for pitch chat and structure ingest.
    "groq/openai/gpt-oss-120b": TokenPrice(
        model="groq/openai/gpt-oss-120b",
        input_per_1m_usd=GROQ_GPT_OSS_120B_INPUT_PER_1M_USD,
        output_per_1m_usd=GROQ_GPT_OSS_120B_OUTPUT_PER_1M_USD,
        as_of=GROQ_PRICE_AS_OF,
        source=GROQ_PRICE_SOURCE,
    ),
    "groq/openai/gpt-oss-20b": TokenPrice(
        model="groq/openai/gpt-oss-20b",
        input_per_1m_usd=GROQ_GPT_OSS_20B_INPUT_PER_1M_USD,
        output_per_1m_usd=GROQ_GPT_OSS_20B_OUTPUT_PER_1M_USD,
        as_of=GROQ_20B_PRICE_AS_OF,
        source=GROQ_20B_PRICE_SOURCE,
    ),
}


def token_price_for(model: str) -> TokenPrice | None:
    return TOKEN_PRICES.get(model.strip())
