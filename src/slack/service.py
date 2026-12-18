"""Slack domain: user match, thread map, Block Kit shortlist, turn runners."""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from uuid import UUID

from sqlmodel import select

from src.auth.models import User
from src.config import settings, slack_allowed_channel_ids
from src.database import get_sync_session
from src.exceptions import ConflictError, NotFoundError
from src.pitches import service as pitch_service
from src.pitches.exceptions import EmptySelectionError, UnknownSelectionError
from src.pitches.generate import view_url
from src.slack.format import clip_section, split_text, to_mrkdwn
from src.slack.models import SlackThread

logger = logging.getLogger(__name__)

ACTION_INCLUDE = "pitch_include"
ACTION_GENERATE = "pitch_generate"
ACCOUNT_REQUIRED = (
    "A Pitch Creator account is required. "
    "Ask your admin to create one with the same email as your Slack account."
)
USE_CHECKBOXES = "Select the studies with the Include checkboxes, then press Generate pitch."
STILL_WORKING = "Still working on the previous reply. Try again in a moment."
TURN_FAILED = "Something went wrong on that turn. Please try again."
PICK_ONE = "Pick at least one study with Include, then press Generate pitch."
ALREADY_GENERATED = "This pitch already has a page. Open it here: {url}"

_MENTION = re.compile(r"<@[^>]+>\s*")
_seen_events: set[str] = set()
_SEEN_CAP = 500


def channel_allowed(channel_id: str) -> bool:
    allowed = slack_allowed_channel_ids()
    if not allowed:
        return False
    return channel_id in allowed


def remember_event(event_id: str | None) -> bool:
    """Return True if this event is new. False means a Slack retry."""
    if not event_id:
        return True
    if event_id in _seen_events:
        return False
    _seen_events.add(event_id)
    if len(_seen_events) > _SEEN_CAP:
        # Drop an arbitrary half when the set grows large.
        for key in list(_seen_events)[: _SEEN_CAP // 2]:
            _seen_events.discard(key)
    return True


def strip_mention(text: str) -> str:
    return _MENTION.sub("", text or "").strip()


def get_user_by_slack_id(slack_user_id: str) -> User | None:
    with get_sync_session() as session:
        user = session.exec(select(User).where(User.slack_user_id == slack_user_id)).first()
        if user is not None:
            session.expunge(user)
        return user


def get_user_by_email(email: str) -> User | None:
    cleaned = email.strip().lower()
    if not cleaned:
        return None
    with get_sync_session() as session:
        user = session.exec(select(User).where(User.username == cleaned)).first()
        if user is not None:
            session.expunge(user)
        return user


def bind_slack_user_id(*, user_id: UUID, slack_user_id: str) -> None:
    with get_sync_session() as session:
        user = session.get(User, user_id)
        if user is None:
            return
        if user.slack_user_id == slack_user_id:
            return
        user.slack_user_id = slack_user_id
        session.add(user)
        session.commit()


def resolve_user_from_email(*, slack_user_id: str, email: str | None) -> User | None:
    existing = get_user_by_slack_id(slack_user_id)
    if existing is not None:
        return existing
    if not email:
        return None
    matched = get_user_by_email(email)
    if matched is None:
        return None
    bind_slack_user_id(user_id=matched.id, slack_user_id=slack_user_id)
    return get_user_by_slack_id(slack_user_id) or matched


def get_thread(*, channel_id: str, thread_ts: str) -> SlackThread | None:
    with get_sync_session() as session:
        row = session.exec(
            select(SlackThread)
            .where(SlackThread.channel_id == channel_id)
            .where(SlackThread.thread_ts == thread_ts)
        ).first()
        if row is not None:
            session.expunge(row)
        return row


def save_thread(*, channel_id: str, thread_ts: str, pitch_id: UUID) -> SlackThread:
    with get_sync_session() as session:
        existing = session.exec(
            select(SlackThread)
            .where(SlackThread.channel_id == channel_id)
            .where(SlackThread.thread_ts == thread_ts)
        ).first()
        if existing is not None:
            session.expunge(existing)
            return existing
        row = SlackThread(channel_id=channel_id, thread_ts=thread_ts, pitch_id=pitch_id)
        session.add(row)
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


def awaiting_selection(pitch_id: UUID) -> bool:
    return pitch_service.has_matches(pitch_id) and not pitch_service.has_page(pitch_id)


def shortlist_blocks(pitch_id: UUID) -> list[dict[str, Any]]:
    matches = pitch_service.list_matches_public(pitch_id)
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Recommended studies*\n"
                    "Tick Include on the ones to keep, then press Generate pitch."
                ),
            },
        }
    ]
    for match in matches:
        study_id = str(match["study_id"])
        title = (match.get("title") or "Untitled").strip()
        reason = (match.get("reason") or "").strip()
        section = (match.get("section") or "").strip()
        header = f"*{title}*"
        if section:
            header = f"{header}\n_{section}_"
        body = header
        if reason:
            body = f"{body}\n{reason}"
        option = {
            "text": {"type": "plain_text", "text": "Include", "emoji": True},
            "value": study_id,
        }
        blocks.append(
            {
                "type": "section",
                "block_id": f"study_{study_id}",
                "text": {"type": "mrkdwn", "text": clip_section(body)},
                "accessory": {
                    "type": "checkboxes",
                    "action_id": ACTION_INCLUDE,
                    "options": [option],
                },
            }
        )
    blocks.append(
        {
            "type": "actions",
            "block_id": f"generate_{pitch_id}",
            "elements": [
                {
                    "type": "button",
                    "action_id": ACTION_GENERATE,
                    "text": {"type": "plain_text", "text": "Generate pitch", "emoji": True},
                    "style": "primary",
                    "value": str(pitch_id),
                }
            ],
        }
    )
    return blocks


def apply_checkbox_ticks(
    blocks: list[dict[str, Any]], body: dict[str, Any]
) -> list[dict[str, Any]]:
    """Copy selected_options onto matching checkboxes as initial_options."""
    state = (body.get("state") or {}).get("values") or {}
    updated = json.loads(json.dumps(blocks))
    for block in updated:
        block_id = block.get("block_id")
        if not block_id:
            continue
        accessory = block.get("accessory")
        if not isinstance(accessory, dict) or accessory.get("type") != "checkboxes":
            continue
        action_id = accessory.get("action_id")
        if not action_id:
            continue
        selected = ((state.get(block_id) or {}).get(action_id) or {}).get("selected_options") or []
        if selected:
            accessory["initial_options"] = selected
        else:
            accessory.pop("initial_options", None)
    return updated


def selected_study_ids(body: dict[str, Any]) -> list[UUID]:
    state = (body.get("state") or {}).get("values") or {}
    ids: list[UUID] = []
    seen: set[str] = set()
    for block_values in state.values():
        if not isinstance(block_values, dict):
            continue
        for element in block_values.values():
            if not isinstance(element, dict) or element.get("type") != "checkboxes":
                continue
            for option in element.get("selected_options") or []:
                raw = str(option.get("value") or "").strip()
                if not raw or raw in seen:
                    continue
                seen.add(raw)
                try:
                    ids.append(UUID(raw))
                except ValueError:
                    continue
    return ids


def disable_generate_button(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace the Generate pitch actions block with non-interactive plain text."""
    updated = json.loads(json.dumps(blocks))
    for index, block in enumerate(updated):
        if block.get("type") != "actions":
            continue
        elements = block.get("elements") or []
        if not any(el.get("action_id") == ACTION_GENERATE for el in elements):
            continue
        updated[index] = {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "_Pitch generated_"},
        }
    return updated


def _message_content(message: Any) -> tuple[str, str]:
    if isinstance(message, dict):
        content = message.get("content")
        name = message.get("name") or ""
    else:
        content = getattr(message, "content", None)
        name = getattr(message, "name", None) or ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        text = "".join(parts)
    else:
        text = str(content or "")
    return text, str(name)


def _message_role(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("type") or message.get("role") or "")
    return message.__class__.__name__


def _is_human_message(message: Any) -> bool:
    role = _message_role(message).lower()
    return role in {"human", "humanmessage", "user"} or role.endswith("humanmessage")


def _latest_turn_messages(messages: list[Any]) -> list[Any]:
    """Messages after the last human turn (full history confuses Slack formatting)."""
    if not messages:
        return []
    start = 0
    for index, message in enumerate(messages):
        if _is_human_message(message):
            start = index
    return messages[start:]


def _browse_list_text(messages: list[Any]) -> str | None:
    # Only the latest human turn — older browse tool JSON must not override a later recommend.
    for message in reversed(_latest_turn_messages(messages)):
        text, name = _message_content(message)
        role = _message_role(message)
        is_tool = "tool" in role.lower() or name == "browse_studies"
        if not is_tool and name != "browse_studies":
            continue
        if name and name != "browse_studies" and "browse_studies" not in text:
            continue
        payload_raw = text
        if payload_raw.startswith("browse_studies:"):
            payload_raw = payload_raw.split(":", 1)[1].strip()
        try:
            payload = json.loads(payload_raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or payload.get("mode") != "browse":
            continue
        studies = payload.get("studies") or []
        if not studies:
            return "No matching studies found."
        order = {"high": 0, "medium": 1, "low": 2}
        sorted_studies = sorted(
            studies,
            key=lambda s: (
                order.get(str((s or {}).get("relevancy") or "").lower(), 1),
                (s or {}).get("rank") or 0,
            ),
        )
        lines = ["*Browse results*"]
        for study in sorted_studies:
            rank = study.get("rank", "")
            category = (study.get("category") or "").strip()
            title = (study.get("title") or "Untitled").strip()
            why = (study.get("why_matched") or "").strip()
            relevancy = str(study.get("relevancy") or "").strip().lower()
            labels = {
                "high": "Strong match",
                "medium": "Partial match",
                "low": "Weak match",
            }
            fit = f" ({labels[relevancy]})" if relevancy in labels else ""
            header = f"{rank}. *{title}*{fit}"
            if category:
                header = f"{header} _{category}_"
            lines.append(header)
            if why:
                lines.append(why)
        return "\n".join(lines)
    return None


def _assistant_text(messages: list[Any]) -> str:
    for message in reversed(_latest_turn_messages(messages)):
        if isinstance(message, dict):
            role = str(message.get("type") or message.get("role") or "")
            if role in {"tool", "ToolMessage", "human", "HumanMessage", "user"}:
                continue
            if "tool" in role.lower() and "ai" not in role.lower():
                continue
        elif message.__class__.__name__ in {"ToolMessage", "HumanMessage"}:
            continue
        text, _name = _message_content(message)
        if text.strip():
            return text.strip()
    return ""


def _reply_from_result(result: dict[str, Any], pitch_id: UUID) -> tuple[str, bool]:
    values = result.get("values") if isinstance(result.get("values"), dict) else result
    messages = list((values or {}).get("messages") or [])
    # Saved recommend shortlist always wins over browse text formatting.
    if awaiting_selection(pitch_id):
        return _assistant_text(messages), True
    browse = _browse_list_text(messages)
    if browse:
        return browse, False
    return _assistant_text(messages), False


async def run_opening_turn(*, pitch_id: UUID, user_id: UUID, email: str) -> tuple[str, bool]:
    from src.aegra_client import create_thread, run_turn

    await create_thread(user_id=user_id, email=email, pitch_id=pitch_id)
    opening = pitch_service.opening_turn_text(pitch_id)
    result = await run_turn(user_id=user_id, email=email, pitch_id=pitch_id, text=opening)
    return _reply_from_result(result, pitch_id)


async def run_follow_up(
    *, pitch_id: UUID, user_id: UUID, email: str, message: str
) -> tuple[str, bool]:
    from src.aegra_client import run_turn

    result = await run_turn(user_id=user_id, email=email, pitch_id=pitch_id, text=message)
    return _reply_from_result(result, pitch_id)


async def run_generate(
    *, pitch_id: UUID, user_id: UUID, email: str, study_ids: list[UUID]
) -> str:
    from src.aegra_client import resume_selection

    selected = pitch_service.apply_selection(
        pitch_id=pitch_id, user_id=user_id, study_ids=study_ids
    )
    result = await resume_selection(
        user_id=user_id,
        email=email,
        pitch_id=pitch_id,
        study_ids=selected,
    )
    text, _ = _reply_from_result(result, pitch_id)
    if text.strip():
        return text
    return f"Pitch ready: {view_url(pitch_id)}"


def selection_error_message(exc: Exception) -> str:
    if isinstance(exc, EmptySelectionError):
        return PICK_ONE
    if isinstance(exc, UnknownSelectionError):
        return "One of the selected studies is not on this shortlist."
    if isinstance(exc, ConflictError):
        return "A pitch page already exists for this thread."
    if isinstance(exc, NotFoundError):
        return "Pitch not found."
    return TURN_FAILED


def reply_chunks(text: str) -> list[str]:
    return split_text(to_mrkdwn(text))


def oauth_env_path() -> str:
    return str(settings.model_config.get("env_file") or ".env")
