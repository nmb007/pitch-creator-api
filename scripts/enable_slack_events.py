"""Turn on Event Subscriptions + Interactivity after /slack/events can answer Slack."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.create_slack_app import manifest  # noqa: E402


def main() -> int:
    token = os.environ.get("SLACK_CONFIG_TOKEN", "").strip()
    app_id = os.environ.get("SLACK_APP_ID", "").strip()
    host = os.environ.get("SLACK_TUNNEL_HOST", "").strip().rstrip("/")
    if not token or not app_id or not host.startswith("https://"):
        print(
            "Need SLACK_CONFIG_TOKEN, SLACK_APP_ID, and https SLACK_TUNNEL_HOST.",
            file=sys.stderr,
        )
        return 1
    redirect_uri = f"{host}/slack/oauth/callback"
    events_url = f"{host}/slack/events"
    body = {
        "app_id": app_id,
        "manifest": json.dumps(manifest(redirect_uri=redirect_uri, events_url=events_url)),
    }
    with httpx.Client(timeout=30) as http:
        updated = http.post(
            "https://slack.com/api/apps.manifest.update",
            headers={"Authorization": f"Bearer {token}"},
            data=body,
        ).json()
    if not updated.get("ok"):
        print(f"apps.manifest.update failed: {updated}", file=sys.stderr)
        return 1
    print(f"Events + interactivity set to {events_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
