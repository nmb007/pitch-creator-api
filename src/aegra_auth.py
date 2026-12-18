"""Aegra auth: same product JWT as /v1 routes; threads scoped to the user."""

from __future__ import annotations

from langgraph_sdk import Auth

from src.auth.exceptions import InvalidCredentials
from src.auth.service import get_user_from_token

auth = Auth()


def _bearer_token(headers: dict) -> str:
    raw = headers.get("authorization") or headers.get("Authorization") or ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    value = str(raw).strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return value


@auth.authenticate
async def authenticate(headers: dict) -> dict:
    token = _bearer_token(headers)
    if not token:
        raise Auth.exceptions.HTTPException(status_code=401, detail="Missing token")
    try:
        user = get_user_from_token(token)
    except InvalidCredentials as exc:
        raise Auth.exceptions.HTTPException(status_code=401, detail="Invalid token") from exc
    return {
        "identity": str(user.id),
        "display_name": user.name or user.username,
        "is_authenticated": True,
    }


def _owner_filter(ctx: Auth.types.AuthContext) -> dict:
    return {"metadata": {"owner": ctx.user.identity}}


@auth.on.threads.create
async def on_thread_create(ctx: Auth.types.AuthContext, value: dict):
    metadata = value.setdefault("metadata", {})
    metadata["owner"] = ctx.user.identity
    metadata["user_id"] = ctx.user.identity
    return value


@auth.on.threads.create_run
async def on_thread_create_run(ctx: Auth.types.AuthContext, value: dict):
    return _owner_filter(ctx)


@auth.on.threads.read
async def on_thread_read(ctx: Auth.types.AuthContext, value: dict):
    return _owner_filter(ctx)


@auth.on.threads.update
async def on_thread_update(ctx: Auth.types.AuthContext, value: dict):
    return _owner_filter(ctx)


@auth.on.threads.delete
async def on_thread_delete(ctx: Auth.types.AuthContext, value: dict):
    return _owner_filter(ctx)


@auth.on.threads.search
async def on_thread_search(ctx: Auth.types.AuthContext, value: dict):
    return _owner_filter(ctx)


@auth.on.assistants
async def on_assistants(ctx: Auth.types.AuthContext, value: dict):
    """Default graph assistants (e.g. pitch) are shared. Any signed-in user may use them."""
    if ctx.action in {"create", "update"} and isinstance(value, dict):
        metadata = value.setdefault("metadata", {})
        metadata["owner"] = ctx.user.identity
        return value
    return True


@auth.on
async def deny_other_resources(ctx: Auth.types.AuthContext, value: dict):
    """Require auth for every Agent Protocol resource; scope store/crons to owner."""
    if ctx.resource == "threads":
        return _owner_filter(ctx)
    if ctx.resource in {"store", "crons"}:
        if ctx.action in {"create", "update"}:
            metadata = value.setdefault("metadata", {}) if isinstance(value, dict) else None
            if metadata is not None:
                metadata["owner"] = ctx.user.identity
            return value if isinstance(value, dict) else True
        return _owner_filter(ctx)
    return True
