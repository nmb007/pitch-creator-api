"""Create Pitch Bot from a Slack app configuration token.

Usage (from apps/api, with the API tunnel URL ready):

  SLACK_CONFIG_TOKEN=xoxe.xoxp-... \\
  SLACK_TUNNEL_HOST=https://xxxx.trycloudflare.com \\
  python -m scripts.create_slack_app

Writes SLACK_SIGNING_SECRET, SLACK_CLIENT_ID, SLACK_CLIENT_SECRET,
and SLACK_REDIRECT_URI into .env. Prints the Allow URL for one-click install.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCOPES = [
    "app_mentions:read",
    "chat:write",
    "channels:history",
    "groups:history",
    "channels:read",
    "channels:join",
    "users:read",
    "users:read.email",
]


def manifest(*, redirect_uri: str, events_url: str | None) -> dict:
    body: dict = {
        "display_information": {
            "name": "Pitch Bot",
            "description": "Search case studies and create pitches from Slack",
            "background_color": "#1a1a2e",
        },
        "features": {
            "bot_user": {
                "display_name": "Pitch Bot",
                "always_online": True,
            }
        },
        "oauth_config": {
            "redirect_urls": [redirect_uri],
            "scopes": {"bot": SCOPES},
        },
        "settings": {
            "org_deploy_enabled": False,
            "socket_mode_enabled": False,
            "token_rotation_enabled": False,
        },
    }
    if events_url:
        body["settings"]["interactivity"] = {
            "is_enabled": True,
            "request_url": events_url,
        }
        body["settings"]["event_subscriptions"] = {
            "request_url": events_url,
            "bot_events": [
                "app_mention",
                "message.channels",
                "message.groups",
            ],
        }
    else:
        body["settings"]["interactivity"] = {"is_enabled": False}
    return body


def upsert_env(values: dict[str, str]) -> Path:
    import re

    path = ROOT / ".env"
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
    return path


def main() -> int:
    token = os.environ.get("SLACK_CONFIG_TOKEN", "").strip()
    host = os.environ.get("SLACK_TUNNEL_HOST", "").strip().rstrip("/")
    if not token:
        print("Set SLACK_CONFIG_TOKEN to an app configuration access token.", file=sys.stderr)
        return 1
    if not host.startswith("https://"):
        print("Set SLACK_TUNNEL_HOST to an https:// tunnel URL.", file=sys.stderr)
        return 1
    redirect_uri = f"{host}/slack/oauth/callback"
    # Create without events URL first so Slack does not verify yet.
    create_body = {"manifest": json.dumps(manifest(redirect_uri=redirect_uri, events_url=None))}
    with httpx.Client(timeout=30) as http:
        created = http.post(
            "https://slack.com/api/apps.manifest.create",
            headers={"Authorization": f"Bearer {token}"},
            data=create_body,
        ).json()
    if not created.get("ok"):
        print(f"apps.manifest.create failed: {created}", file=sys.stderr)
        return 1
    app_id = created["app_id"]
    creds = created["credentials"]
    authorize = created["oauth_authorize_url"]
    values = {
        "SLACK_SIGNING_SECRET": creds["signing_secret"],
        "SLACK_CLIENT_ID": creds["client_id"],
        "SLACK_CLIENT_SECRET": creds["client_secret"],
        "SLACK_REDIRECT_URI": redirect_uri,
        "SLACK_ALLOWED_CHANNEL_IDS": os.environ.get("SLACK_ALLOWED_CHANNEL_IDS", "C0CMADTSQTD"),
    }
    path = upsert_env(values)
    print(f"Created app {app_id}")
    print(f"Wrote secrets to {path}")
    print()
    print("1. Restart / reload the API so it loads SLACK_SIGNING_SECRET.")
    print("2. Run with events enabled:")
    print(
        f"   SLACK_CONFIG_TOKEN=... SLACK_APP_ID={app_id} "
        f"SLACK_TUNNEL_HOST={host} python -m scripts.enable_slack_events"
    )
    print("3. Open the Allow URL (append redirect_uri if needed):")
    sep = "&" if "?" in authorize else "?"
    print(f"   {authorize}{sep}redirect_uri={redirect_uri}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
