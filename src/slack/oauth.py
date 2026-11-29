"""One-time OAuth callback helpers for installing the Slack app."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from src.config import settings

logger = logging.getLogger(__name__)


def slack_secrets_path() -> Path:
    """Mounted storage path so Compose recreates keep the bot token."""
    return Path(settings.STORAGE_DIR) / "slack.env"


def env_file_path() -> Path:
    configured = settings.model_config.get("env_file")
    if configured:
        path = Path(str(configured))
        if path.is_absolute():
            return path
        return Path.cwd() / path
    return Path.cwd() / ".env"


def _upsert_file(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.exists() else ""
    for key, value in values.items():
        pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
        line = f"{key}={value}"
        if pattern.search(text):
            text = pattern.sub(line, text)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += line + "\n"
    path.write_text(text)


def upsert_env(values: dict[str, str]) -> Path:
    """Persist Slack secrets to mounted storage, and to .env when writable."""
    secrets = slack_secrets_path()
    _upsert_file(secrets, values)
    logger.info("Updated %s keys in %s", ", ".join(values), secrets)
    try:
        _upsert_file(env_file_path(), values)
    except OSError:
        logger.warning("Could not update project .env; token kept in %s", secrets)
    return secrets


def apply_runtime_settings(values: dict[str, str]) -> None:
    for key, value in values.items():
        if hasattr(settings, key):
            setattr(settings, key, value)


def load_persisted_slack_secrets() -> None:
    """Load bot token (and any other keys) saved under storage/slack.env."""
    path = slack_secrets_path()
    if not path.exists():
        return
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key and value:
            values[key] = value
    if values:
        apply_runtime_settings(values)
        logger.info("Loaded Slack secrets from %s", path)
