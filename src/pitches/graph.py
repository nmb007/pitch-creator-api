"""Conversational pitch graph: policy gate, search or revise tools, optional generate."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import interrupt

from src.config import settings
from src.costs.record import record_model_usage, tokens_from_message
from src.costs.scope import usage_scope
from src.database import get_sync_session
from src.llm import chat_model, model_name_for
from src.models import utcnow
from src.pitches.context import prepare_model_history
from src.pitches.generate import write_generated_pitch
from src.pitches.models import Pitch
from src.pitches.policy import decide_gate
from src.pitches.revise_tools import revise_tool_list
from src.pitches.service import has_page
from src.pitches.tools import (
    SEARCH_QUERY_RULES,
    awaiting_selection,
    current_pitch_id,
    pitch_tools,
)

logger = logging.getLogger(__name__)

AGENT_SYSTEM = f"""You are Arbisoft's case-study and pitch assistant.
You help users find relevant case studies and recommend studies for a prospect pitch.
Use browse_studies for topic/capability searches.
Use recommend_pitch_studies when the user describes a prospect, RFP, or asks for a pitch shortlist.
Follow each tool's argument guidance when calling tools.

Both browse_studies and recommend_pitch_studies require search_query.
{SEARCH_QUERY_RULES.strip()}
For recommend_pitch_studies, also pass brief as the user's message unchanged. Retrieval uses
search_query only; brief is for explaining why each study fits.

Use the conversation history: short follow-ups like "give me the last 5" refer to prior results.
Do not invent studies. Rely on tool results. Keep replies professional.
If tools return no studies, say so and ask for a clearer topic or brief.
When browse_studies returns studies, stop after the tool call. The app shows those cards.
When recommend_pitch_studies returns studies, stop after the tool call.
The app shows those studies. Do not write a shortlist.
Write replies in Markdown only. Do not use HTML tags such as <br>.
Inside tables, separate points with semicolons or a middle dot ( · ), not line-break tags."""

REVISE_SYSTEM = """You refine an existing Arbisoft pitch page for this chat thread.
You only use revise tools. Do not search the full study library.
Prefer surgical tools (update_title, update_body, add_study, remove_study) over regenerate_page
unless the user asks to start over or regenerate from the current selection.
Resolve studies with find_pitch_studies before add_study or remove_study. Never invent UUIDs.
Only add a study if find_pitch_studies shows it in this pitch's matches and selected is false.
If find returns no match, say it was not in this pitch's suggested list.
If find returns two or more studies (study_count >= 2), list the matches and ask which one
to use; do not call add_study or remove_study until the user picks a single study.
If selected is already true on an add request, say it is already on the pitch.
If both remove_study or add_study and update_body are needed, change selection first, then update_body.
Always pass rewrite explicitly as true or false on add_study and remove_study; never omit it.
If the user asks to add or remove a study and does not mention updating the description,
always ask first whether to update the description too; do not call add_study or remove_study
until they answer.
When your previous message asked whether to update the description and the user affirms
(yes, please, yeah, yep, sure, update it, do it, go ahead, etc.), call add_study or
remove_study with rewrite=true.
When they decline (no, skip, just remove/add, leave the description, etc.), use rewrite=false.
Do not set rewrite=true just because the same message also asks for a body or style change —
that is a separate copy ask: use rewrite=false for the selection change, then update_body.
Stay grounded in selected studies and the prospect brief. Do not invent facts.
After a successful change, confirm briefly and include the view_url from the tool result.
Write replies in Markdown only. Do not use HTML tags such as <br>."""

_FALLBACK_GATE_REPLY = (
    "I can help with Arbisoft case studies and pitch shortlists. What should we look for?"
)
_FALLBACK_REVISE_GATE_REPLY = (
    "I can help refine this pitch — title, description, or case studies. What should we change?"
)


class PitchState(TypedDict, total=False):
    pitch_id: str
    gate: Literal["allow_tools", "refuse", "clarify"]
    has_page: bool
    messages: Annotated[list[BaseMessage], add_messages]
    awaiting_selection: bool
    selected_study_ids: list[str]


def _resolve_pitch_id(state: PitchState, config: RunnableConfig | None = None) -> str:
    if state.get("pitch_id"):
        return str(state["pitch_id"])
    thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
    if thread_id:
        return str(thread_id)
    raise RuntimeError("pitch_id / thread_id is missing from the graph run")


def _touch_pitch(pitch_id: UUID) -> None:
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is not None:
            pitch.updated_at = utcnow()
            session.add(pitch)
            session.commit()


def build_graph():  # noqa: ANN201
    search_tools = pitch_tools()
    revise_tools = revise_tool_list()
    search_tool_node = ToolNode(search_tools)
    revise_tool_node = ToolNode(revise_tools)
    builder = StateGraph(PitchState)
    builder.add_node("policy_gate", policy_gate)
    builder.add_node(
        "agent",
        make_agent_node(search_tools, AGENT_SYSTEM, call_name="pitch_agent"),
    )
    builder.add_node("tools", make_search_tools_node(search_tool_node))
    builder.add_node(
        "revise_agent",
        make_agent_node(revise_tools, REVISE_SYSTEM, call_name="pitch_revise_agent"),
    )
    builder.add_node("revise_tools", make_revise_tools_node(revise_tool_node))
    builder.add_node("maybe_wait", maybe_wait)
    builder.add_node("generate", generate)
    builder.add_edge(START, "policy_gate")
    builder.add_conditional_edges(
        "policy_gate",
        route_after_gate,
        {"agent": "agent", "revise_agent": "revise_agent", END: END},
    )
    builder.add_conditional_edges(
        "agent",
        tools_condition,
        {"tools": "tools", END: "maybe_wait"},
    )
    builder.add_conditional_edges(
        "tools",
        route_after_tools,
        {"agent": "agent", "maybe_wait": "maybe_wait", END: END},
    )
    builder.add_conditional_edges(
        "revise_agent",
        tools_condition,
        {"tools": "revise_tools", END: END},
    )
    builder.add_edge("revise_tools", "revise_agent")
    builder.add_conditional_edges(
        "maybe_wait",
        route_after_wait,
        {"generate": "generate", END: END},
    )
    builder.add_edge("generate", END)
    return builder


def compile_graph(checkpointer=None):  # noqa: ANN001, ANN202
    """Compile with an optional checkpointer (tests / scripts). Aegra loads `graph`."""
    compiled = build_graph().compile(checkpointer=checkpointer)
    return compiled


def make_agent_node(tools: list[Any], system_prompt: str, *, call_name: str):  # noqa: ANN201
    def agent(state: PitchState, config: RunnableConfig) -> dict[str, Any]:
        pitch_id = UUID(_resolve_pitch_id(state, config))
        with usage_scope(feature=call_name, pitch_id=pitch_id):
            model = chat_model().bind_tools(tools)
            # System prompt is invoke-only so it is not duplicated in checkpointed messages.
            invoke_config = {
                "configurable": dict((config or {}).get("configurable") or {}),
                "metadata": {
                    "pitch_id": str(pitch_id),
                    "model": model_name_for("pitch"),
                    "feature": call_name,
                    "ls_provider": "openai",
                    "ls_model_name": model_name_for("pitch"),
                },
                "tags": [str(pitch_id), settings.GROQ_MODEL, call_name],
                "run_name": call_name,
            }
            reply, checkpoint_update = prepare_model_history(
                messages=list(state.get("messages") or []),
                system_prompt=system_prompt,
                model=model,
                tools=tools,
                config=invoke_config,
                pitch_id=pitch_id,
            )
            prompt_tokens, completion_tokens = tokens_from_message(reply)
            record_model_usage(
                call_name=call_name,
                provider="openai",
                model=model_name_for("pitch"),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_basis="tokens",
            )
            _touch_pitch(pitch_id)
            out: dict[str, Any] = {"pitch_id": str(pitch_id)}
            if checkpoint_update:
                out["messages"] = [*checkpoint_update, reply]
            else:
                out["messages"] = [reply]
            return out

    return agent


def make_search_tools_node(tool_node: ToolNode):  # noqa: ANN201
    def run_tools(state: PitchState, config: RunnableConfig) -> dict[str, Any]:
        pitch_id = _resolve_pitch_id(state, config)
        pitch_token = current_pitch_id.set(pitch_id)
        box = {"ready": False}
        flag_token = awaiting_selection.set(box)
        try:
            with usage_scope(pitch_id=UUID(pitch_id)):
                result = tool_node.invoke(state, config=config)
        finally:
            current_pitch_id.reset(pitch_token)
            awaiting_selection.reset(flag_token)
        _touch_pitch(UUID(pitch_id))
        return {
            "pitch_id": pitch_id,
            "messages": result.get("messages", []),
            "awaiting_selection": bool(box["ready"] or state.get("awaiting_selection")),
        }

    return run_tools


def make_revise_tools_node(tool_node: ToolNode):  # noqa: ANN201
    def run_tools(state: PitchState, config: RunnableConfig) -> dict[str, Any]:
        pitch_id = _resolve_pitch_id(state, config)
        pitch_token = current_pitch_id.set(pitch_id)
        try:
            with usage_scope(pitch_id=UUID(pitch_id)):
                result = tool_node.invoke(state, config=config)
        finally:
            current_pitch_id.reset(pitch_token)
        _touch_pitch(UUID(pitch_id))
        return {"pitch_id": pitch_id, "messages": result.get("messages", [])}

    return run_tools


def policy_gate(state: PitchState, config: RunnableConfig) -> dict[str, Any]:
    pitch_id = _resolve_pitch_id(state, config)
    page_exists = has_page(UUID(pitch_id))
    with usage_scope(feature="pitch_policy_gate", pitch_id=UUID(pitch_id)):
        decision, reply = decide_gate(
            pitch_id=pitch_id,
            messages=state.get("messages") or [],
            has_page=page_exists,
        )
    if decision == "allow_tools":
        return {"pitch_id": pitch_id, "gate": decision, "has_page": page_exists}
    body = reply.strip() or (
        _FALLBACK_REVISE_GATE_REPLY if page_exists else _FALLBACK_GATE_REPLY
    )
    message = AIMessage(content=body)
    _touch_pitch(UUID(pitch_id))
    return {
        "pitch_id": pitch_id,
        "gate": decision,
        "has_page": page_exists,
        "messages": [message],
    }


def route_after_gate(state: PitchState) -> str:
    if state.get("gate") != "allow_tools":
        return END
    if state.get("has_page"):
        return "revise_agent"
    return "agent"


def route_after_tools(state: PitchState) -> str:
    """End after browse; wait after a saved pitch shortlist; otherwise let the agent reply."""
    if state.get("awaiting_selection"):
        return "maybe_wait"
    for message in reversed(state.get("messages") or []):
        if isinstance(message, ToolMessage):
            name = getattr(message, "name", None) or ""
            if name == "browse_studies":
                return END
            break
    return "agent"


def maybe_wait(state: PitchState) -> dict[str, Any]:
    if not state.get("awaiting_selection"):
        return {}
    # Resume value is the list of selected study id strings from the client.
    selected = interrupt({"pitch_id": state["pitch_id"]})
    ids = [str(item) for item in selected] if isinstance(selected, list) else []
    return {
        "selected_study_ids": ids,
        "awaiting_selection": False,
    }


def route_after_wait(state: PitchState) -> str:
    if state.get("selected_study_ids"):
        return "generate"
    return END


def generate(state: PitchState, config: RunnableConfig) -> dict[str, Any]:
    pitch_id = UUID(_resolve_pitch_id(state, config))
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None:
            raise RuntimeError(f"Pitch {pitch_id} was missing during generate")
        user_id = pitch.created_by
    with usage_scope(feature="pitch_generate", pitch_id=pitch_id):
        result = write_generated_pitch(pitch_id=pitch_id, user_id=user_id)
    # Persist into thread history so web chat and Slack both see the ready reply.
    return {
        "pitch_id": str(pitch_id),
        "messages": [AIMessage(content=result["message"])],
    }


# Aegra imports this without opening AsyncPostgresSaver. Persistence is attached by Aegra.
graph = compile_graph()
