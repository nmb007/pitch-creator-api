"""LangGraph SDK client for the local Aegra server (product API + Slack)."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from langgraph_sdk import get_client
from langgraph_sdk.client import LangGraphClient

from src.auth.utils import create_access_token
from src.config import settings

logger = logging.getLogger(__name__)

ASSISTANT_ID = "pitch"


def aegra_base_url() -> str:
    return (getattr(settings, "AEGRA_URL", None) or "http://localhost:2026").rstrip("/")


def client_for_token(token: str) -> LangGraphClient:
    return get_client(url=aegra_base_url(), headers={"Authorization": f"Bearer {token}"})


def client_for_user(*, user_id: UUID, email: str) -> LangGraphClient:
    token = create_access_token(user_id=user_id, email=email)
    return client_for_token(token)


async def create_thread(*, user_id: UUID, email: str, pitch_id: UUID) -> None:
    client = client_for_user(user_id=user_id, email=email)
    await client.threads.create(
        thread_id=str(pitch_id),
        if_exists="do_nothing",
        metadata={"user_id": str(user_id), "owner": str(user_id)},
    )


async def delete_thread(*, user_id: UUID, email: str, pitch_id: UUID) -> None:
    client = client_for_user(user_id=user_id, email=email)
    try:
        await client.threads.delete(str(pitch_id))
    except Exception:
        logger.exception("Failed to delete Aegra thread %s", pitch_id)


async def run_turn(
    *,
    user_id: UUID,
    email: str,
    pitch_id: UUID,
    text: str,
) -> dict[str, Any]:
    """Start a wait run and return the final thread state values."""
    client = client_for_user(user_id=user_id, email=email)
    result = await client.runs.wait(
        str(pitch_id),
        ASSISTANT_ID,
        input={
            "pitch_id": str(pitch_id),
            "messages": [{"role": "human", "content": text}],
            "awaiting_selection": False,
        },
        config={"configurable": {"thread_id": str(pitch_id)}},
    )
    return result if isinstance(result, dict) else {}


async def resume_selection(
    *,
    user_id: UUID,
    email: str,
    pitch_id: UUID,
    study_ids: list[str],
) -> dict[str, Any]:
    client = client_for_user(user_id=user_id, email=email)
    result = await client.runs.wait(
        str(pitch_id),
        ASSISTANT_ID,
        command={"resume": study_ids},
        config={"configurable": {"thread_id": str(pitch_id)}},
    )
    return result if isinstance(result, dict) else {}
