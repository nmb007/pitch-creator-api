"""Global application settings. Values come from the environment / .env."""

import os

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENVIRONMENT: str
    # Product pitch database (SQLAlchemy / Alembic). Aegra uses DATABASE_URL.
    PITCH_DATABASE_URL: str
    CELERY_BROKER_URL: str
    # Aegra Redis (database 1). Celery keeps CELERY_BROKER_URL on database 0.
    REDIS_URL: str = ""
    # Product API / Slack call Aegra over the Compose network (or localhost).
    AEGRA_URL: str = "http://localhost:2026"
    STORAGE_DIR: str
    # Pitch chat model id on the OpenAI-compatible host (LiteLLM).
    GROQ_MODEL: str
    # Summary model for long pitch threads (LiteLLM id).
    PITCH_SUMMARY_MODEL: str
    # Context window used as the summarization profile max_input_tokens.
    PITCH_CONTEXT_WINDOW: int
    # Summarize / clear-tool when conversation reaches this fraction of the window.
    PITCH_SUMMARY_TRIGGER_FRACTION: float
    # Recent messages kept after a summary rewrite.
    PITCH_SUMMARY_KEEP_MESSAGES: int
    # Most recent tool results to keep when clearing.
    PITCH_CLEAR_TOOL_KEEP: int
    OPENAI_API_KEY: str
    OPENAI_BASE_URL: str
    LANGSMITH_API_KEY: str
    # Optional LangSmith tracing extras (empty is fine when tracing is off).
    LANGSMITH_TRACING: str
    LANGSMITH_ENDPOINT: str
    # Agent addressing (do not also set LANGSMITH_PROJECT).
    LANGSMITH_AGENT_ID: str
    LANGSMITH_AGENT_ENVIRONMENT: str
    SEED_USER_EMAIL: str
    SEED_USER_PASSWORD: str
    SEED_USER_NAME: str
    # Optional second seed user for Slack email matching (personal workspace).
    SEED_SLACK_USER_EMAIL: str
    SEED_SLACK_USER_PASSWORD: str
    SEED_SLACK_USER_NAME: str
    # Slack Bolt. Empty token or signing secret leaves the Slack route unmounted.
    SLACK_BOT_TOKEN: str
    SLACK_SIGNING_SECRET: str
    # Comma-separated Slack channel ids the bot may answer in.
    SLACK_ALLOWED_CHANNEL_IDS: str
    # OAuth install (one-time). Client id/secret come from apps.manifest.create.
    SLACK_CLIENT_ID: str
    SLACK_CLIENT_SECRET: str
    # Must match the redirect_uri used in the Allow link (tunnel HTTPS + /slack/oauth/callback).
    SLACK_REDIRECT_URI: str
    # Comma-separated browser origins. Empty means no cross-origin browser calls.
    CORS_ALLOW_ORIGINS: str
    # Origin used in assistant messages that link to the generated pitch view.
    WEB_BASE_URL: str
    EMBEDDING_MODEL: str
    EMBEDDING_DIMENSIONS: int
    # Hybrid chunk retrieval (browse_studies / recommend_pitch_studies).
    RETRIEVAL_VECTOR_K: int
    RETRIEVAL_KEYWORD_K: int
    RETRIEVAL_FUSED_POOL: int
    RETRIEVAL_MAX_CHUNKS_PER_STUDY: int
    RETRIEVAL_STUDY_LIMIT: int
    RETRIEVAL_RRF_K: int
    RERANK_MODEL: str
    # Query+chunk token budget BAAI recommends for v2-m3. Query is char-capped below.
    RERANK_MAX_LENGTH: int
    RERANK_QUERY_CHARS: int
    # Drop studies whose best chunk score is below this (raw cross-encoder logits).
    RERANK_MIN_SCORE: float
    # Structure ingest LLM: openai (LiteLLM) | local. "groq" is rejected.
    STRUCTURE_LLM_PROVIDER: str
    # Empty uses GROQ_MODEL or the local GGUF file. Required when the provider is openai.
    STRUCTURE_LLM_MODEL: str
    # OpenAI-compat thinking control for Ollama/Qwen (e.g. low, none). Empty omits the field.
    STRUCTURE_LLM_REASONING_EFFORT: str
    # Completion cap for structure calls. 0 omits the field.
    STRUCTURE_LLM_MAX_TOKENS: int
    # Retries after the first structure JSON call. Each wait doubles.
    STRUCTURE_LLM_RETRY_LIMIT: int
    # Seconds before the first retry. Later retries wait twice as long.
    STRUCTURE_LLM_RETRY_BASE_SECONDS: float
    STRUCTURE_MODEL_REPO: str
    STRUCTURE_MODEL_FILE: str
    STRUCTURE_MODEL_THREADS: int
    STRUCTURE_BATCH_SLIDES: int
    # Local embed/rerank/GGUF dollars = elapsed_seconds * MACHINE_HOURLY_USD / 3600.
    # 0 leaves local cost_usd blank.
    MACHINE_HOURLY_USD: float


settings = Settings()


def cors_allow_origins() -> list[str]:
    return [origin.strip() for origin in settings.CORS_ALLOW_ORIGINS.split(",") if origin.strip()]


def slack_allowed_channel_ids() -> set[str]:
    return {
        channel.strip()
        for channel in settings.SLACK_ALLOWED_CHANNEL_IDS.split(",")
        if channel.strip()
    }


def slack_signing_ready() -> bool:
    """Signing secret alone is enough for URL verification before install."""
    return bool(settings.SLACK_SIGNING_SECRET.strip())


def slack_configured() -> bool:
    return bool(settings.SLACK_BOT_TOKEN.strip() and settings.SLACK_SIGNING_SECRET.strip())


def checkpoint_conninfo() -> str:
    conn = settings.PITCH_DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    if "sslmode=" not in conn:
        conn += ("&" if "?" in conn else "?") + "sslmode=disable"
    return conn


def configure_tracing() -> None:
    """Turn LangSmith on only when a key is present. An empty key must not stop startup."""
    # Agent addressing conflicts with legacy project destination vars.
    for legacy in ("LANGSMITH_PROJECT", "LANGCHAIN_PROJECT", "LANGCHAIN_SESSION"):
        os.environ.pop(legacy, None)

    if settings.LANGSMITH_API_KEY:
        tracing = (settings.LANGSMITH_TRACING or "true").strip().lower()
        os.environ["LANGSMITH_TRACING"] = tracing if tracing else "true"
        os.environ["LANGSMITH_API_KEY"] = settings.LANGSMITH_API_KEY
        endpoint = settings.LANGSMITH_ENDPOINT.strip()
        if endpoint:
            os.environ["LANGSMITH_ENDPOINT"] = endpoint
        agent_id = settings.LANGSMITH_AGENT_ID.strip()
        if agent_id:
            os.environ["LANGSMITH_AGENT_ID"] = agent_id
        agent_env = settings.LANGSMITH_AGENT_ENVIRONMENT.strip()
        if agent_env:
            os.environ["LANGSMITH_AGENT_ENVIRONMENT"] = agent_env
        return
    os.environ["LANGSMITH_TRACING"] = "false"
