"""Build the Bolt AsyncApp when a Slack signing secret is present."""

from __future__ import annotations

import logging
import os

from src.config import settings, slack_signing_ready

logger = logging.getLogger(__name__)

_bolt_app = None
_handler = None


def get_bolt_app():  # noqa: ANN201
    global _bolt_app
    from src.slack.oauth import load_persisted_slack_secrets

    load_persisted_slack_secrets()
    if not slack_signing_ready():
        return None

    token = settings.SLACK_BOT_TOKEN.strip() or None
    # Rebuild if we previously cached a verification-only / OAuth-mode app.
    if _bolt_app is not None:
        ready = getattr(_bolt_app, "_pitch_handlers_ready", False)
        if token and not ready:
            reset_bolt_app()
        elif _bolt_app is not None:
            return _bolt_app

    from slack_bolt.async_app import AsyncApp

    from src.slack.handlers import register_handlers

    # Bolt enables multi-workspace OAuth whenever SLACK_CLIENT_ID/SECRET are in
    # the process env, which clears the single-workspace bot token. Pop them
    # only while constructing the app.
    saved_client_id = os.environ.pop("SLACK_CLIENT_ID", None)
    saved_client_secret = os.environ.pop("SLACK_CLIENT_SECRET", None)
    try:
        _bolt_app = AsyncApp(
            token=token,
            signing_secret=settings.SLACK_SIGNING_SECRET.strip(),
        )
    finally:
        if saved_client_id is not None:
            os.environ["SLACK_CLIENT_ID"] = saved_client_id
        if saved_client_secret is not None:
            os.environ["SLACK_CLIENT_SECRET"] = saved_client_secret

    if token:
        register_handlers(_bolt_app)
        _bolt_app._pitch_handlers_ready = True  # type: ignore[attr-defined]
        logger.info("Slack Bolt app registered with bot token")
    else:
        _bolt_app._pitch_handlers_ready = False  # type: ignore[attr-defined]
        logger.info("Slack Bolt app registered for URL verification only")
    return _bolt_app


def get_request_handler():  # noqa: ANN201
    global _handler
    bolt = get_bolt_app()
    if bolt is None:
        return None
    # Handler must track the current Bolt app (rebuild after token arrives).
    if _handler is not None and getattr(_handler, "app", None) is bolt:
        return _handler
    from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler

    _handler = AsyncSlackRequestHandler(bolt)
    return _handler


def reset_bolt_app() -> None:
    """Clear cached Bolt app (tests / after OAuth token write)."""
    global _bolt_app, _handler
    _bolt_app = None
    _handler = None
