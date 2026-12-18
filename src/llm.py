"""Reusable chat LLM access. Pitch and structure use the OpenAI-compatible host."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from functools import lru_cache
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from src.config import settings
from src.costs.record import record_model_usage, tokens_from_message
from src.costs.scope import current_usage

logger = logging.getLogger(__name__)

Provider = Literal["openai", "local"]
Role = Literal["default", "pitch", "structure"]


def chat_model() -> BaseChatModel:
    """Pitch / general chat model (OpenAI-compatible via LangChain)."""
    return get_chat_model("pitch")


def get_chat_model(role: Role = "default") -> BaseChatModel:
    """Return a chat model for ``role``. Provider comes from settings."""
    provider = provider_for(role)
    if provider == "openai":
        return _openai_compatible_model(role)
    if provider == "local":
        raise RuntimeError("Local GGUF chat is only used through complete_json(provider=local).")
    raise ValueError(f"Unknown LLM provider {provider!r}")


def provider_for(role: Role = "default") -> Provider:
    if role == "structure":
        return _as_provider(settings.STRUCTURE_LLM_PROVIDER)
    # Pitch and default always use the OpenAI-compatible host (LiteLLM).
    return "openai"


def model_name_for(role: Role = "default") -> str:
    provider = provider_for(role)
    if role == "structure" and settings.STRUCTURE_LLM_MODEL.strip():
        return settings.STRUCTURE_LLM_MODEL.strip()
    if provider == "local":
        return settings.STRUCTURE_MODEL_FILE
    if role == "structure" and not settings.STRUCTURE_LLM_MODEL.strip():
        raise RuntimeError("STRUCTURE_LLM_MODEL is required for provider=openai")
    return settings.GROQ_MODEL


def complete_json(
    *,
    system: str,
    user: str,
    schema: dict[str, Any],
    role: Role = "structure",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    run_name: str | None = None,
    nostream: bool = True,
) -> dict[str, Any]:
    """Run a JSON completion. Shape should match ``schema``.

    ``tags``, ``metadata``, and ``run_name`` are forwarded to LangSmith via
    LangChain invoke config. Retries add a ``retry`` tag and an ``attempt`` field.

    When ``nostream`` is true (default), the call is tagged so LangGraph
    ``messages`` mode (and useStream chat) does not treat the structured reply
    as assistant prose. Pass ``nostream=False`` only if a caller intentionally
    wants those tokens in the parent stream.
    """
    provider = provider_for(role)
    effort = settings.STRUCTURE_LLM_REASONING_EFFORT.strip() if role == "structure" else ""
    max_tokens = settings.STRUCTURE_LLM_MAX_TOKENS if role == "structure" else 0
    logger.info(
        "LLM complete_json role=%s provider=%s model=%s%s%s",
        role,
        provider,
        model_name_for(role),
        f" reasoning_effort={effort}" if effort else "",
        f" max_tokens={max_tokens}" if max_tokens else "",
    )
    if provider == "local":
        return _complete_json_local(
            system=system,
            user=user,
            schema=schema,
            run_name=run_name,
        )
    return _complete_json_langchain(
        system=system,
        user=user,
        schema=schema,
        role=role,
        tags=tags,
        metadata=metadata,
        run_name=run_name,
        nostream=nostream,
    )


def _as_provider(value: str) -> Provider:
    name = (value or "openai").strip().lower()
    if name == "groq":
        raise ValueError(
            "STRUCTURE_LLM_PROVIDER=groq is no longer supported; "
            "use openai (LiteLLM) or local"
        )
    if name not in {"openai", "local"}:
        raise ValueError(f"LLM provider must be openai or local; got {value!r}")
    return name  # type: ignore[return-value]


def _openai_compatible_model(role: Role) -> ChatOpenAI:
    api_key = settings.OPENAI_API_KEY
    base_url = settings.OPENAI_BASE_URL
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for provider=openai")
    kwargs: dict[str, Any] = {
        "model": model_name_for(role),
        "api_key": api_key,
        "base_url": base_url,
        "temperature": 0,
    }
    # Ollama OpenAI-compat: reasoning_effort selects Qwen thinking level.
    if role == "structure":
        effort = settings.STRUCTURE_LLM_REASONING_EFFORT.strip()
        if effort:
            kwargs["reasoning_effort"] = effort
        if settings.STRUCTURE_LLM_MAX_TOKENS > 0:
            kwargs["max_tokens"] = settings.STRUCTURE_LLM_MAX_TOKENS
    return ChatOpenAI(**kwargs)


def _complete_json_langchain(
    *,
    system: str,
    user: str,
    schema: dict[str, Any],
    role: Role,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    run_name: str | None = None,
    nostream: bool = True,
) -> dict[str, Any]:
    model = get_chat_model(role)
    provider = provider_for(role)
    model_name = model_name_for(role)
    # json_schema + strict uses constrained decoding on gpt-oss (and OpenAI).
    structured = model.with_structured_output(
        schema,
        method="json_schema",
        strict=True,
        include_raw=True,
    )
    # Apply after with_structured_output so LangGraph honors the tag.
    if nostream:
        structured = structured.with_config({"tags": ["nostream"]})
    invoke_tags = _with_nostream(tags) if nostream else list(tags or [])
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    limit = max(0, settings.STRUCTURE_LLM_RETRY_LIMIT)
    for attempt in range(limit + 1):
        started = time.perf_counter()
        try:
            result = structured.invoke(
                messages,
                config=_langsmith_config(
                    tags=invoke_tags,
                    metadata=metadata,
                    run_name=run_name,
                    attempt=attempt,
                    provider=provider,
                    model=model_name,
                ),
            )
            parsed, raw_message = _split_structured_result(result)
            duration_ms = int((time.perf_counter() - started) * 1000)
            prompt_tokens, completion_tokens = tokens_from_message(raw_message)
            record_model_usage(
                call_name=run_name or "complete_json",
                provider=provider,
                model=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                duration_ms=duration_ms,
                cost_basis="tokens",
            )
            return _as_json_object(parsed)
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            if attempt == limit or not _retryable_json_error(exc):
                raise
            # Failed attempt still spent tokens; duration is recorded without a token total.
            record_model_usage(
                call_name=run_name or "complete_json",
                provider=provider,
                model=model_name,
                duration_ms=duration_ms,
                cost_basis="tokens",
            )
            delay = _backoff_seconds(attempt)
            reason = _json_error_reason(exc)
            msg = (
                f"LLM complete_json role={role} {reason}; "
                f"retrying in {delay:.1f}s ({attempt + 1}/{limit})"
            )
            if not os.environ.get("NO_COLOR"):
                msg = f"\033[31m{msg}\033[0m"
            logger.warning(msg)
            time.sleep(delay)
    raise RuntimeError("LLM complete_json retries exhausted")


def _split_structured_result(result: Any) -> tuple[Any, Any]:
    """Support include_raw=True payloads and plain dict replies (tests)."""
    if isinstance(result, dict) and "parsed" in result:
        return result.get("parsed"), result.get("raw")
    if hasattr(result, "parsed") and hasattr(result, "raw"):
        return result.parsed, result.raw
    return result, None


def _with_nostream(tags: list[str] | None) -> list[str]:
    """Ensure LangGraph ``messages`` mode omits this internal LLM call."""
    tag_list = list(tags or [])
    if "nostream" not in tag_list:
        tag_list.append("nostream")
    return tag_list


def _langsmith_config(
    *,
    tags: list[str] | None,
    metadata: dict[str, Any] | None,
    run_name: str | None,
    attempt: int,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Build LangChain invoke config for LangSmith filters."""
    meta = {key: value for key, value in (metadata or {}).items() if value is not None}
    ctx = current_usage()
    if ctx.feature:
        meta.setdefault("feature", ctx.feature)
    if ctx.scenario_id:
        meta.setdefault("scenario_id", ctx.scenario_id)
    if ctx.pitch_id is not None:
        meta.setdefault("pitch_id", str(ctx.pitch_id))
    if ctx.deck_id is not None:
        meta.setdefault("deck_id", str(ctx.deck_id))
    if provider:
        meta.setdefault("ls_provider", provider)
    if model:
        meta.setdefault("ls_model_name", model)
    meta["attempt"] = attempt + 1
    tag_list = list(tags or [])
    if attempt > 0 and "retry" not in tag_list:
        tag_list.append("retry")
    config: dict[str, Any] = {"metadata": meta, "tags": tag_list}
    if run_name:
        config["run_name"] = run_name
    return config


def _backoff_seconds(failed_attempt: int) -> float:
    """Wait base seconds, then double after each failed structure call."""
    base = settings.STRUCTURE_LLM_RETRY_BASE_SECONDS
    return base * (2**failed_attempt)


def _retryable_json_error(exc: BaseException) -> bool:
    text = str(exc)
    return "json_validate_failed" in text or "not a JSON object" in text


def _json_error_reason(exc: BaseException) -> str:
    if "json_validate_failed" in str(exc):
        return "json_validate_failed"
    return "reply was not a JSON object"


def _as_json_object(reply: Any) -> dict[str, Any]:
    if isinstance(reply, dict):
        return reply
    if hasattr(reply, "model_dump"):
        return reply.model_dump()
    logger.warning(
        "LLM complete_json reply was not a JSON object type=%s reply=%s",
        type(reply).__name__,
        _reply_for_log(reply),
    )
    raise ValueError("Structured LLM reply was not a JSON object")


def _reply_for_log(reply: Any) -> str:
    text = repr(reply)
    limit = 2000
    if len(text) <= limit:
        return text
    return f"{text[:limit]}...(truncated)"


def _complete_json_local(
    *,
    system: str,
    user: str,
    schema: dict[str, Any],
    run_name: str | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    response = _local_llama().create_chat_completion(
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        response_format={
            "type": "json_object",
            "schema": schema,
        },
        temperature=0,
    )
    duration_ms = int((time.perf_counter() - started) * 1000)
    usage = response.get("usage") if isinstance(response, dict) else None
    prompt_tokens = 0
    completion_tokens = 0
    if isinstance(usage, dict):
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
    record_model_usage(
        call_name=run_name or "complete_json_local",
        provider="local",
        model=settings.STRUCTURE_MODEL_FILE,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        duration_ms=duration_ms,
        cost_basis="cpu_time",
    )
    content = response["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Local structure model returned empty content")
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("Local structure model returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Local structure model JSON must be an object")
    return payload


@lru_cache(maxsize=1)
def _local_llama():  # noqa: ANN202
    from llama_cpp import Llama

    logger.info(
        "Local LLM: loading %s from %s (first use may download)",
        settings.STRUCTURE_MODEL_FILE,
        settings.STRUCTURE_MODEL_REPO,
    )
    try:
        _ensure_gguf_shards(settings.STRUCTURE_MODEL_REPO, settings.STRUCTURE_MODEL_FILE)
        model = Llama.from_pretrained(
            repo_id=settings.STRUCTURE_MODEL_REPO,
            filename=settings.STRUCTURE_MODEL_FILE,
            chat_format="chatml",
            n_ctx=8192,
            n_threads=settings.STRUCTURE_MODEL_THREADS,
            verbose=False,
        )
    except Exception:
        logger.exception("Failed to load local model %s", settings.STRUCTURE_MODEL_FILE)
        raise RuntimeError(
            f"Could not load {settings.STRUCTURE_MODEL_FILE}. Import failed."
        ) from None
    logger.info("Local LLM: loaded")
    return model


def _ensure_gguf_shards(repo_id: str, filename: str) -> None:
    """Download every part of a split GGUF. from_pretrained only fetches the named file."""
    from huggingface_hub import hf_hub_download

    hf_hub_download(repo_id=repo_id, filename=filename)
    match = re.search(r"-(\d+)-of-(\d+)\.gguf$", filename, re.IGNORECASE)
    if match is None:
        return
    total = int(match.group(2))
    for part in range(1, total + 1):
        part_name = re.sub(
            r"-\d+-of-\d+\.gguf$",
            f"-{part:05d}-of-{total:05d}.gguf",
            filename,
            count=1,
            flags=re.IGNORECASE,
        )
        logger.info("Local LLM: ensuring GGUF shard %s", part_name)
        hf_hub_download(repo_id=repo_id, filename=part_name)
