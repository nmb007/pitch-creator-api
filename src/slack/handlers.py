"""Bolt listeners: mentions, thread follow-ups, checkbox ticks, Generate pitch."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from src.exceptions import ConflictError
from src.pitches import service as pitch_service
from src.pitches.generate import view_url
from src.slack import service as slack_service

logger = logging.getLogger(__name__)

STATUS_WORKING = "⏳ Hang tight, we're working on it!"
STATUS_WRITING = "⏳ Writing your pitch…"


def register_handlers(app) -> None:  # noqa: ANN001
    @app.event("app_mention")
    async def on_mention(event, client, logger, body):  # noqa: ANN001, A002
        await _handle_message_event(
            event=event,
            client=client,
            body=body,
            is_mention=True,
        )

    @app.event("message")
    async def on_message(event, client, logger, body, context):  # noqa: ANN001, A002
        # Mentions also arrive as message events; skip duplicates.
        if event.get("subtype"):
            return
        if event.get("bot_id") or event.get("bot_profile"):
            return
        bot_user_id = context.get("bot_user_id") or ""
        text = event.get("text") or ""
        if bot_user_id and f"<@{bot_user_id}>" in text:
            return
        # Only thread follow-ups (replies), not top-level channel messages.
        thread_ts = event.get("thread_ts")
        if not thread_ts or thread_ts == event.get("ts"):
            return
        await _handle_message_event(
            event=event,
            client=client,
            body=body,
            is_mention=False,
        )

    @app.action(slack_service.ACTION_INCLUDE)
    async def on_include(ack, body, client):  # noqa: ANN001
        await ack()
        channel = (body.get("channel") or {}).get("id") or ""
        if not slack_service.channel_allowed(channel):
            return
        message = body.get("message") or {}
        blocks = message.get("blocks") or []
        if not blocks:
            return
        updated = slack_service.apply_checkbox_ticks(blocks, body)
        try:
            await client.chat_update(
                channel=channel,
                ts=message.get("ts"),
                text=message.get("text") or "Recommended studies",
                blocks=updated,
            )
        except Exception:
            logger.exception("Failed to save checkbox ticks")

    @app.action(slack_service.ACTION_GENERATE)
    async def on_generate(ack, body, client):  # noqa: ANN001
        await ack()
        asyncio.create_task(_run_generate(body=body, client=client))


async def _handle_message_event(
    *,
    event: dict[str, Any],
    client: Any,
    body: dict[str, Any],
    is_mention: bool,
) -> None:
    event_id = body.get("event_id")
    if not slack_service.remember_event(event_id):
        return
    channel = event.get("channel") or ""
    if not slack_service.channel_allowed(channel):
        return
    user_slack_id = event.get("user") or ""
    if not user_slack_id:
        return
    text = slack_service.strip_mention(event.get("text") or "")
    thread_ts = event.get("thread_ts") or event.get("ts")
    if not thread_ts:
        return
    asyncio.create_task(
        _run_turn(
            client=client,
            channel=channel,
            thread_ts=thread_ts,
            user_slack_id=user_slack_id,
            text=text,
            is_mention=is_mention,
        )
    )


async def _resolve_user(client: Any, slack_user_id: str):
    user = slack_service.get_user_by_slack_id(slack_user_id)
    if user is not None:
        return user
    try:
        info = await client.users_info(user=slack_user_id)
    except Exception:
        logger.exception("users.info failed for %s", slack_user_id)
        return None
    profile = ((info or {}).get("user") or {}).get("profile") or {}
    email = profile.get("email")
    return slack_service.resolve_user_from_email(slack_user_id=slack_user_id, email=email)


async def _post(client: Any, *, channel: str, thread_ts: str, text: str) -> None:
    for part in slack_service.reply_chunks(text) or ["(empty reply)"]:
        await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=part)


async def _post_status(
    client: Any, *, channel: str, thread_ts: str, text: str
) -> str | None:
    """Post a progress message and return its ts for later chat.update."""
    result = await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)
    return (result or {}).get("ts")


async def _replace_message(
    client: Any,
    *,
    channel: str,
    thread_ts: str,
    status_ts: str | None,
    text: str,
    blocks: list[dict[str, Any]] | None = None,
) -> None:
    """Turn the status bubble into the final reply (or post if update is unavailable)."""
    chunks = slack_service.reply_chunks(text) or ["(empty reply)"]
    if status_ts:
        try:
            kwargs: dict[str, Any] = {
                "channel": channel,
                "ts": status_ts,
                "text": chunks[0],
            }
            if blocks is not None:
                kwargs["blocks"] = blocks
            await client.chat_update(**kwargs)
            for part in chunks[1:]:
                await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=part)
            return
        except Exception:
            logger.exception("chat.update failed; posting a new reply instead")
    if blocks is not None:
        await client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=text,
            blocks=blocks,
        )
        return
    await _post(client, channel=channel, thread_ts=thread_ts, text=text)


async def _run_turn(
    *,
    client: Any,
    channel: str,
    thread_ts: str,
    user_slack_id: str,
    text: str,
    is_mention: bool,
) -> None:
    try:
        user = await _resolve_user(client, user_slack_id)
        if user is None:
            await _post(
                client,
                channel=channel,
                thread_ts=thread_ts,
                text=slack_service.ACCOUNT_REQUIRED,
            )
            return

        mapped = slack_service.get_thread(channel_id=channel, thread_ts=thread_ts)
        if mapped is None:
            if not is_mention:
                return
            if not text:
                await _post(
                    client,
                    channel=channel,
                    thread_ts=thread_ts,
                    text="Send a case-study or pitch request after mentioning me.",
                )
                return
            pitch = pitch_service.create_from_message(user_id=user.id, message=text)
            slack_service.save_thread(channel_id=channel, thread_ts=thread_ts, pitch_id=pitch.id)
            status_ts = await _post_status(
                client, channel=channel, thread_ts=thread_ts, text=STATUS_WORKING
            )
            try:
                reply, needs_shortlist = await slack_service.run_opening_turn(
                    pitch_id=pitch.id,
                    user_id=user.id,
                    email=user.username,
                )
            except ConflictError:
                await _replace_message(
                    client,
                    channel=channel,
                    thread_ts=thread_ts,
                    status_ts=status_ts,
                    text=slack_service.STILL_WORKING,
                )
                return
            except Exception:
                logger.exception("Opening turn failed for pitch %s", pitch.id)
                await _replace_message(
                    client,
                    channel=channel,
                    thread_ts=thread_ts,
                    status_ts=status_ts,
                    text=slack_service.TURN_FAILED,
                )
                return
            await _finish_turn(
                client,
                channel=channel,
                thread_ts=thread_ts,
                status_ts=status_ts,
                pitch_id=pitch.id,
                reply=reply,
                needs_shortlist=needs_shortlist,
            )
            return

        pitch_id = mapped.pitch_id
        if slack_service.awaiting_selection(pitch_id):
            await _post(
                client, channel=channel, thread_ts=thread_ts, text=slack_service.USE_CHECKBOXES
            )
            return
        if not text:
            return
        owner_id = pitch_service.pitch_owner_id(pitch_id)
        status_ts = await _post_status(
            client, channel=channel, thread_ts=thread_ts, text=STATUS_WORKING
        )
        try:
            reply, needs_shortlist = await slack_service.run_follow_up(
                pitch_id=pitch_id,
                user_id=owner_id,
                email=user.username,
                message=text,
            )
        except ConflictError:
            await _replace_message(
                client,
                channel=channel,
                thread_ts=thread_ts,
                status_ts=status_ts,
                text=slack_service.STILL_WORKING,
            )
            return
        except Exception:
            logger.exception("Follow-up failed for pitch %s", pitch_id)
            await _replace_message(
                client,
                channel=channel,
                thread_ts=thread_ts,
                status_ts=status_ts,
                text=slack_service.TURN_FAILED,
            )
            return
        await _finish_turn(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            pitch_id=pitch_id,
            reply=reply,
            needs_shortlist=needs_shortlist,
        )
    except Exception:
        logger.exception("Slack turn crashed")


async def _finish_turn(
    client: Any,
    *,
    channel: str,
    thread_ts: str,
    status_ts: str | None,
    pitch_id: UUID,
    reply: str,
    needs_shortlist: bool,
) -> None:
    if needs_shortlist and slack_service.awaiting_selection(pitch_id):
        blocks = slack_service.shortlist_blocks(pitch_id)
        await _replace_message(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            text="Recommended studies — tick Include, then Generate pitch.",
            blocks=blocks,
        )
        return
    if reply.strip():
        await _replace_message(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            text=reply,
        )
    elif pitch_service.has_page(pitch_id):
        await _replace_message(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            text=f"Updated: {view_url(pitch_id)}",
        )
    elif status_ts:
        # Clear the hang-tight bubble if there is nothing useful to show.
        await _replace_message(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            text="Done.",
        )


async def _run_generate(*, body: dict[str, Any], client: Any) -> None:
    channel = (body.get("channel") or {}).get("id") or ""
    if not slack_service.channel_allowed(channel):
        return
    user_slack_id = (body.get("user") or {}).get("id") or ""
    message = body.get("message") or {}
    thread_ts = message.get("thread_ts") or message.get("ts")
    if not thread_ts:
        return
    user = await _resolve_user(client, user_slack_id)
    if user is None:
        await _post(
            client,
            channel=channel,
            thread_ts=thread_ts,
            text=slack_service.ACCOUNT_REQUIRED,
        )
        return
    mapped = slack_service.get_thread(channel_id=channel, thread_ts=thread_ts)
    if mapped is None:
        await _post(
            client,
            channel=channel,
            thread_ts=thread_ts,
            text="I could not find a pitch for this thread.",
        )
        return
    pitch_id = mapped.pitch_id
    if pitch_service.has_page(pitch_id):
        await _post(
            client,
            channel=channel,
            thread_ts=thread_ts,
            text=slack_service.ALREADY_GENERATED.format(url=view_url(pitch_id)),
        )
        return
    study_ids = slack_service.selected_study_ids(body)
    if not study_ids:
        await _post(client, channel=channel, thread_ts=thread_ts, text=slack_service.PICK_ONE)
        return
    owner_id = pitch_service.pitch_owner_id(pitch_id)
    status_ts = await _post_status(
        client, channel=channel, thread_ts=thread_ts, text=STATUS_WRITING
    )
    try:
        reply = await slack_service.run_generate(
            pitch_id=pitch_id,
            user_id=owner_id,
            email=user.username,
            study_ids=study_ids,
        )
    except Exception as exc:
        logger.exception("Generate failed for pitch %s", pitch_id)
        await _replace_message(
            client,
            channel=channel,
            thread_ts=thread_ts,
            status_ts=status_ts,
            text=slack_service.selection_error_message(exc),
        )
        return
    await _replace_message(
        client,
        channel=channel,
        thread_ts=thread_ts,
        status_ts=status_ts,
        text=reply or view_url(pitch_id),
    )
    blocks = message.get("blocks") or []
    if blocks:
        try:
            await client.chat_update(
                channel=channel,
                ts=message.get("ts"),
                text=message.get("text") or "Recommended studies",
                blocks=slack_service.disable_generate_button(blocks),
            )
        except Exception:
            logger.exception("Failed to disable Generate pitch button")
