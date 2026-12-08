"""Unit tests for pitch context summarization and tool-result clearing."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from langchain.agents.middleware import ClearToolUsesEdit, ContextEditingMiddleware, SummarizationMiddleware
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from src.config import settings
from src.llm import provider_for
from src.pitches import context as pitch_context
from src.pitches.policy import _label_and_body


class ScriptedChatModel:
    def __init__(self) -> None:
        self.calls: list[list] = []

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001, ANN003
        del tools, kwargs
        return self

    def invoke(self, messages, config=None):  # noqa: ANN001
        del config
        self.calls.append(list(messages))
        return AIMessage(content="ok")


def _tool_pair(index: int, body: str) -> list:
    call_id = f"call-{index}"
    return [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "browse_studies",
                    "args": {"search_query": f"topic {index}"},
                    "id": call_id,
                    "type": "tool_call",
                }
            ],
            id=f"ai-{index}",
        ),
        ToolMessage(content=body, tool_call_id=call_id, name="browse_studies", id=f"tool-{index}"),
    ]


def _tiny_summarizer(monkeypatch) -> None:  # noqa: ANN001
    profile = ChatOpenAI(
        model="profile",
        api_key="test",
        base_url="http://127.0.0.1:9/v1",
        temperature=0,
        profile={"max_input_tokens": 80},
    )

    def build(*, pitch_id):  # noqa: ANN001, ANN202
        del pitch_id
        return SummarizationMiddleware(
            model=profile,
            summarizer=lambda _msgs: "Earlier turns covered prior case-study searches.",
            trigger=("fraction", 0.5),
            # Keep enough recent messages that older tool results still exist for clearing.
            keep=("messages", 12),
            token_counter=pitch_context.pitch_token_counter,
        )

    monkeypatch.setattr(pitch_context, "build_summarizer", build)
    monkeypatch.setattr(
        pitch_context,
        "build_context_editor",
        lambda: ContextEditingMiddleware(
            edits=[ClearToolUsesEdit(trigger=40, keep=3)],
            token_counter=pitch_context.pitch_token_counter,
        ),
    )


def test_prepare_model_history_under_trigger_keeps_tool_text(monkeypatch) -> None:  # noqa: ANN001
    _tiny_summarizer(monkeypatch)
    model = ScriptedChatModel()
    messages = [
        HumanMessage(content="find fintech", id="h1"),
        *_tool_pair(1, "small tool result"),
    ]
    reply, checkpoint_update = pitch_context.prepare_model_history(
        messages=messages,
        system_prompt="You are the pitch assistant.",
        model=model,
        tools=[],
        config={},
        pitch_id=uuid4(),
    )
    assert isinstance(reply, AIMessage)
    assert checkpoint_update is None
    sent = model.calls[0]
    assert any(isinstance(msg, ToolMessage) and msg.content == "small tool result" for msg in sent)


def test_prepare_model_history_over_trigger_summarizes_and_clears_old_tools(
    monkeypatch,  # noqa: ANN001
) -> None:
    _tiny_summarizer(monkeypatch)
    model = ScriptedChatModel()
    # Four large tool results (~chars/4) so token count exceeds the tiny fraction trigger.
    bulky = "x" * 200
    messages = [
        HumanMessage(content="start", id="h0"),
        *_tool_pair(1, bulky),
        HumanMessage(content="next", id="h1"),
        *_tool_pair(2, bulky),
        HumanMessage(content="again", id="h2"),
        *_tool_pair(3, bulky),
        HumanMessage(content="once more", id="h3"),
        *_tool_pair(4, bulky),
        HumanMessage(content="latest ask", id="h4"),
    ]
    reply, checkpoint_update = pitch_context.prepare_model_history(
        messages=messages,
        system_prompt="You are the pitch assistant.",
        model=model,
        tools=[],
        config={},
        pitch_id=uuid4(),
    )
    assert isinstance(reply, AIMessage)
    assert checkpoint_update is not None
    assert isinstance(checkpoint_update[0], RemoveMessage)
    assert checkpoint_update[0].id == REMOVE_ALL_MESSAGES
    summary_msgs = [
        msg
        for msg in checkpoint_update
        if isinstance(msg, HumanMessage)
        and (msg.additional_kwargs or {}).get("lc_source") == "summarization"
    ]
    assert summary_msgs
    assert all("[cleared]" not in str(getattr(msg, "content", "")) for msg in checkpoint_update)

    sent = model.calls[0]
    tool_msgs = [msg for msg in sent if isinstance(msg, ToolMessage)]
    assert len(tool_msgs) >= 1
    cleared = [msg for msg in tool_msgs if msg.content == "[cleared]"]
    kept = [msg for msg in tool_msgs if msg.content != "[cleared]"]
    assert cleared
    assert len(kept) <= 3
    assert all(msg.content == bulky for msg in kept)


def test_label_summarization_human_message_as_summary() -> None:
    summary = HumanMessage(
        content="Here is a summary of the conversation to date:\n\nPrior search.",
        additional_kwargs={"lc_source": "summarization"},
    )
    label, body = _label_and_body(summary)
    assert label == "Summary"
    assert "Prior search" in body
    user = HumanMessage(content="find hotel studies")
    assert _label_and_body(user)[0] == "User"


def test_both_middlewares_share_plain_token_counter(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "test-key")
    summarizer = pitch_context.build_summarizer(pitch_id=uuid4())
    editor = pitch_context.build_context_editor()
    assert summarizer.token_counter is pitch_context.pitch_token_counter
    assert editor.token_counter is pitch_context.pitch_token_counter


def test_env_thresholds_drive_middleware_triggers(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "PITCH_CONTEXT_WINDOW", 10_000)
    monkeypatch.setattr(settings, "PITCH_SUMMARY_TRIGGER_FRACTION", 0.5)
    monkeypatch.setattr(settings, "PITCH_SUMMARY_KEEP_MESSAGES", 6)
    monkeypatch.setattr(settings, "PITCH_CLEAR_TOOL_KEEP", 2)
    summarizer = pitch_context.build_summarizer(pitch_id=uuid4())
    editor = pitch_context.build_context_editor()
    assert summarizer.trigger == ("fraction", 0.5)
    assert summarizer.keep == ("messages", 6)
    assert summarizer.trim_tokens_to_summarize is None
    assert editor.edits[0].trigger == 5000
    assert editor.edits[0].keep == 2


def test_pitch_provider_is_openai_litellm() -> None:
    assert provider_for("pitch") == "openai"
    assert provider_for("default") == "openai"
    assert "api.groq.com" not in settings.OPENAI_BASE_URL
    assert settings.GROQ_MODEL == "groq/openai/gpt-oss-120b"
    assert settings.PITCH_SUMMARY_MODEL == "groq/openai/gpt-oss-20b"


def test_structure_provider_rejects_direct_groq() -> None:
    import pytest

    from src import llm as llm_mod

    with pytest.raises(ValueError, match="no longer supported"):
        llm_mod._as_provider("groq")


def test_no_direct_groq_host_in_api_tree() -> None:
    root = Path(__file__).resolve().parents[1]
    # Split so this test file is not a false positive for the scan.
    banned = ("api." + "groq.com", "GROQ_" + "API_KEY", "GROQ_" + "BASE_URL")
    skip_dirs = {".venv", "__pycache__", ".pytest_cache", "storage"}
    skip_names = {Path(__file__).name}
    hits: list[str] = []
    for path in root.rglob("*"):
        if any(part in skip_dirs for part in path.parts):
            continue
        if not path.is_file() or path.name in skip_names:
            continue
        if path.suffix not in {".py", ".example", ".md", ".toml", ".txt", ".yml", ".yaml"} and path.name != ".env.example":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for token in banned:
            if token in text:
                hits.append(f"{path.relative_to(root)}:{token}")
    assert hits == []
