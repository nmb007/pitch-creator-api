"""HTTP routes for Slack events and one-time OAuth install."""

from __future__ import annotations

import logging
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from src.config import settings, slack_signing_ready
from src.slack import app as slack_app
from src.slack import oauth as slack_oauth

logger = logging.getLogger(__name__)

router = APIRouter(tags=["slack"])


@router.post("/slack/events")
async def slack_events(request: Request):
    if not slack_signing_ready():
        raise HTTPException(status_code=503, detail="Slack is not configured")
    handler = slack_app.get_request_handler()
    if handler is None:
        raise HTTPException(status_code=503, detail="Slack is not configured")
    return await handler.handle(request)


@router.get("/slack/oauth/callback")
async def slack_oauth_callback(
    code: Annotated[str | None, Query()] = None,
    error: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h1>Slack install failed</h1><p>{error}</p>",
            status_code=400,
        )
    if not code:
        raise HTTPException(status_code=400, detail="Missing code")
    client_id = settings.SLACK_CLIENT_ID.strip()
    client_secret = settings.SLACK_CLIENT_SECRET.strip()
    redirect = settings.SLACK_REDIRECT_URI.strip()
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=503,
            detail="SLACK_CLIENT_ID and SLACK_CLIENT_SECRET are required for install",
        )
    if not redirect:
        raise HTTPException(
            status_code=503,
            detail="SLACK_REDIRECT_URI is required for the OAuth callback",
        )
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            "https://slack.com/api/oauth.v2.access",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect,
            },
        )
    payload = response.json()
    if not payload.get("ok"):
        logger.error("oauth.v2.access failed: %s", payload)
        return HTMLResponse(
            f"<h1>Slack install failed</h1><pre>{payload}</pre>",
            status_code=400,
        )
    bot_token = payload.get("access_token") or ""
    if not bot_token:
        return HTMLResponse(
            "<h1>Slack install failed</h1><p>No bot token</p>",
            status_code=400,
        )
    slack_oauth.upsert_env({"SLACK_BOT_TOKEN": bot_token})
    slack_oauth.apply_runtime_settings({"SLACK_BOT_TOKEN": bot_token})
    slack_app.reset_bolt_app()
    # Rebuild Bolt with the new token so mentions work without a process restart.
    slack_app.get_bolt_app()
    channel_ids = [
        part.strip() for part in settings.SLACK_ALLOWED_CHANNEL_IDS.split(",") if part.strip()
    ]
    joined = []
    async with httpx.AsyncClient(timeout=30) as http:
        for channel_id in channel_ids:
            join = await http.post(
                "https://slack.com/api/conversations.join",
                headers={"Authorization": f"Bearer {bot_token}"},
                data={"channel": channel_id},
            )
            body = join.json()
            joined.append(
                {
                    "channel": channel_id,
                    "ok": body.get("ok"),
                    "error": body.get("error"),
                }
            )
    return HTMLResponse(
        "<h1>Pitch Bot installed</h1>"
        "<p>Bot token saved. You can close this tab and mention the bot in demo-channel.</p>"
        f"<pre>{joined}</pre>"
    )


@router.get("/slack/health")
async def slack_health() -> JSONResponse:
    return JSONResponse(
        {
            "signing_secret": bool(settings.SLACK_SIGNING_SECRET.strip()),
            "bot_token": bool(settings.SLACK_BOT_TOKEN.strip()),
            "channels": [
                part.strip()
                for part in settings.SLACK_ALLOWED_CHANNEL_IDS.split(",")
                if part.strip()
            ],
        }
    )
