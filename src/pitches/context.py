"""Pitch-agent context management via LangChain middlewares."""

from __future__ import annotations

from functools import partial
from typing import Any
from uuid import UUID

from langchain.agents.middleware import (
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    SummarizationMiddleware,
)
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, RemoveMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import LLMResult
from langchain_openai import ChatOpenAI
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime

from src.config import settings
from src.costs.record import record_model_usage, tokens_from_message, tokens_from_usage_metadata

# Shared plain approximate counter (~4 chars/token). Pass a partial so
# SummarizationMiddleware does not replace count_tokens_approximately with its
# usage-metadata-scaled default.
pitch_token_counter = partial(count_tokens_approximately)


def _fraction_trigger_tokens() -> int:
    return int(settings.PITCH_CONTEXT_WINDOW * settings.PITCH_SUMMARY_TRIGGER_FRACTION)


class _SummaryUsageCallback(BaseCallbackHandler):
    """Record token usage for the pitch summarizer model call."""

    def __init__(self, *, pitch_id: UUID) -> None:
        super().__init__()
        self.pitch_id = pitch_id

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:  # noqa: ANN401
        del kwargs
        prompt_tokens = 0
        completion_tokens = 0
        for generations in response.generations:
            for generation in generations:
                message = getattr(generation, "message", None)
                if message is not None:
                    prompt_tokens, completion_tokens = tokens_from_message(message)
                    break
            if prompt_tokens or completion_tokens:
                break
        if prompt_tokens == 0 and completion_tokens == 0:
            llm_output = response.llm_output or {}
            token_usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
            if isinstance(token_usage, dict):
                prompt_tokens, completion_tokens = tokens_from_usage_metadata(
                    {
                        "input_tokens": token_usage.get("prompt_tokens")
                        or token_usage.get("input_tokens")
                        or 0,
                        "output_tokens": token_usage.get("completion_tokens")
                        or token_usage.get("output_tokens")
                        or 0,
                    }
                )
        record_model_usage(
            call_name="pitch_summarize",
            provider="openai",
            model=settings.PITCH_SUMMARY_MODEL,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_basis="tokens",
            pitch_id=self.pitch_id,
        )


def build_summarizer(*, pitch_id: UUID) -> SummarizationMiddleware:
    """Build summarization middleware for the pitch agent context window."""
    profile_model = ChatOpenAI(
        model=settings.GROQ_MODEL,
        api_key=settings.OPENAI_API_KEY,
        base_url=settings.OPENAI_BASE_URL,
        temperature=0,
        profile={"max_input_tokens": settings.PITCH_CONTEXT_WINDOW},
    )
    summarizer = ChatOpenAI(
        model=settings.PITCH_SUMMARY_MODEL,
        api_key=settings.OPENAI_API_KEY,
        base_url=settings.OPENAI_BASE_URL,
        temperature=0,
        callbacks=[_SummaryUsageCallback(pitch_id=pitch_id)],
    )
    return SummarizationMiddleware(
        model=profile_model,
        summarizer=summarizer,
        trigger=("fraction", settings.PITCH_SUMMARY_TRIGGER_FRACTION),
        keep=("messages", settings.PITCH_SUMMARY_KEEP_MESSAGES),
        # Default 4000 drops a browse result that is one JSON line over that
        # budget, and the middleware then stores an empty summary. The summary
        # model receives the full prefix instead.
        trim_tokens_to_summarize=None,
        token_counter=pitch_token_counter,
    )


def build_context_editor() -> ContextEditingMiddleware:
    """Build context editor that clears older tool results beyond the trigger."""
    return ContextEditingMiddleware(
        edits=[
            ClearToolUsesEdit(
                trigger=_fraction_trigger_tokens(),
                keep=settings.PITCH_CLEAR_TOOL_KEEP,
            )
        ],
        token_counter=pitch_token_counter,
    )


def prepare_model_history(
    *,
    messages: list[BaseMessage],
    system_prompt: str,
    model: BaseChatModel,
    tools: list[Any],
    config: dict[str, Any],
    pitch_id: UUID,
) -> tuple[AIMessage, list[Any] | None]:
    """Summarize if needed, clear old tool results for the call, invoke the model.

    Returns the model reply and an optional checkpoint message update. The cleared
    tool-result copy is never returned, so the checkpoint keeps original tool bodies.
    """
    checkpoint_messages = list(messages)
    summarizer = build_summarizer(pitch_id=pitch_id)
    summary_update = summarizer.before_model(
        {"messages": checkpoint_messages},
        Runtime(),
    )
    checkpoint_update: list[Any] | None = None
    if summary_update and summary_update.get("messages"):
        checkpoint_update = list(summary_update["messages"])
        # Model sees the post-summary list (skip RemoveMessage).
        model_messages = [
            msg
            for msg in checkpoint_update
            if not (isinstance(msg, RemoveMessage) and msg.id == REMOVE_ALL_MESSAGES)
        ]
    else:
        model_messages = checkpoint_messages

    system_message = SystemMessage(content=system_prompt)
    editor = build_context_editor()
    request = ModelRequest(
        model=model,
        messages=list(model_messages),
        system_message=system_message,
        tools=tools,
        state={"messages": list(model_messages)},
        runtime=Runtime(),
    )

    def _invoke(req: ModelRequest[Any]) -> ModelResponse[Any]:
        history = (
            [req.system_message, *req.messages]
            if req.system_message is not None
            else list(req.messages)
        )
        reply = model.invoke(history, config=config)
        return ModelResponse(result=[reply])

    response = editor.wrap_model_call(request, _invoke)
    if isinstance(response, AIMessage):
        reply = response
    else:
        result = response.result
        if not result or not isinstance(result[0], AIMessage):
            raise RuntimeError("Pitch model call did not return an AIMessage")
        reply = result[0]
    return reply, checkpoint_update
