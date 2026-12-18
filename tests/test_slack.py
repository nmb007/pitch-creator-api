"""Slack domain tests use fake payloads; they never call Slack's network."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from sqlmodel import select
from src.auth import service as auth_service
from src.auth.models import User
from src.config import settings
from src.decks.models import DeckImport, Study, StudyVersion
from src.pitches import service as pitch_service
from src.pitches.models import Pitch, PitchInput, PitchMatch
from src.slack import format as slack_format
from src.slack import service as slack_service
from src.slack.app import reset_bolt_app


@pytest.fixture(autouse=True)
def _slack_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SLACK_SIGNING_SECRET", "test-signing-secret")
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setattr(settings, "SLACK_ALLOWED_CHANNEL_IDS", "C_ALLOWED")
    reset_bolt_app()
    yield
    reset_bolt_app()


@pytest.fixture(autouse=True)
def _patch_slack_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slack_service, "get_sync_session", pitch_service.get_sync_session)


def _seed_pitch_with_matches(user_id, *, study_count: int = 2):  # noqa: ANN001
    with pitch_service.get_sync_session() as session:
        pitch = Pitch(created_by=user_id, title="Travel prospect")
        session.add(pitch)
        session.flush()
        session.add(
            PitchInput(
                pitch_id=pitch.id,
                kind="message",
                body="A travel company needs a faster mobile app.",
                created_by=user_id,
            )
        )
        deck = DeckImport(
            uploaded_by=user_id,
            file_name="deck.pptx",
            sha256="a" * 64,
            status="completed",
        )
        session.add(deck)
        session.flush()
        study_ids = []
        for index in range(study_count):
            study = Study(
                section="Mobile",
                title=f"Study {index + 1}-{uuid4().hex[:8]}",
                status="active",
            )
            session.add(study)
            session.flush()
            version = StudyVersion(
                study_id=study.id,
                deck_import_id=deck.id,
                slide_numbers=[index + 1],
                content_hash=f"hash-{uuid4().hex}",
                background="Background text.",
                challenge="Challenge text.",
                approach="Approach text.",
                solution="Solution text.",
                outcome="Outcome text.",
                tech_stack="React Native",
                raw_text="Full study text.",
                is_current=True,
            )
            session.add(version)
            session.flush()
            session.add(
                PitchMatch(
                    pitch_id=pitch.id,
                    study_id=study.id,
                    study_version_id=version.id,
                    rank=index + 1,
                    reason="Fits the brief.",
                    source_quote="Source quote.",
                    selected=False,
                )
            )
            study_ids.append(study.id)
        session.commit()
        return pitch.id, study_ids


def test_channel_allow_list() -> None:
    assert slack_service.channel_allowed("C_ALLOWED") is True
    assert slack_service.channel_allowed("C_OTHER") is False


def test_remember_event_dedupes() -> None:
    assert slack_service.remember_event("E1") is True
    assert slack_service.remember_event("E1") is False
    assert slack_service.remember_event("E2") is True


def test_strip_mention() -> None:
    assert slack_service.strip_mention("<@U123> find fintech") == "find fintech"


def test_unknown_email_creates_no_pitch() -> None:
    user = slack_service.resolve_user_from_email(
        slack_user_id="U_UNKNOWN",
        email="nobody@example.com",
    )
    assert user is None


def test_matched_user_creates_pitch_and_thread() -> None:
    auth_service.ensure_user(
        username="goodnav@gmail.com",
        password="secret",
        name="Naveed",
    )
    user = slack_service.resolve_user_from_email(
        slack_user_id="U_NAV",
        email="goodnav@gmail.com",
    )
    assert user is not None
    bound = slack_service.get_user_by_slack_id("U_NAV")
    assert bound is not None
    assert bound.username == "goodnav@gmail.com"

    pitch = pitch_service.create_from_message(user_id=user.id, message="Find fintech studies")
    thread = slack_service.save_thread(
        channel_id="C_ALLOWED",
        thread_ts="111.222",
        pitch_id=pitch.id,
    )
    again = slack_service.get_thread(channel_id="C_ALLOWED", thread_ts="111.222")
    assert again is not None
    assert again.pitch_id == pitch.id
    assert thread.pitch_id == pitch.id


def test_later_message_reuses_thread() -> None:
    auth_service.ensure_user(username="a@example.com", password="x", name="A")
    user = slack_service.resolve_user_from_email(slack_user_id="U_A", email="a@example.com")
    assert user is not None
    pitch = pitch_service.create_from_message(user_id=user.id, message="hello")
    slack_service.save_thread(channel_id="C_ALLOWED", thread_ts="1.1", pitch_id=pitch.id)
    mapped = slack_service.get_thread(channel_id="C_ALLOWED", thread_ts="1.1")
    assert mapped is not None
    assert mapped.pitch_id == pitch.id


def test_shortlist_blocks_one_checkbox_per_study() -> None:
    user = auth_service.ensure_user(username="b@example.com", password="x", name="B")
    pitch_id, study_ids = _seed_pitch_with_matches(user.id, study_count=2)
    blocks = slack_service.shortlist_blocks(pitch_id)
    checkboxes = [b for b in blocks if b.get("accessory", {}).get("type") == "checkboxes"]
    assert len(checkboxes) == 2
    values = [c["accessory"]["options"][0]["value"] for c in checkboxes]
    assert values == [str(study_ids[0]), str(study_ids[1])]
    assert any(
        e.get("action_id") == slack_service.ACTION_GENERATE
        for b in blocks
        if b.get("type") == "actions"
        for e in b.get("elements") or []
    )


def test_reply_prefers_shortlist_over_older_browse_in_history() -> None:
    """Recommend after browse must show Include checkboxes, not stale Browse results."""
    user = auth_service.ensure_user(username="browse-then-rfp@example.com", password="x", name="B")
    pitch_id, _study_ids = _seed_pitch_with_matches(user.id, study_count=2)
    browse_payload = json.dumps(
        {
            "ok": True,
            "mode": "browse",
            "study_count": 1,
            "studies": [
                {
                    "rank": 1,
                    "title": "Old browse hit",
                    "category": "Education",
                    "why_matched": "Earlier browse.",
                    "relevancy": "high",
                }
            ],
        }
    )
    recommend_payload = json.dumps(
        {
            "ok": True,
            "mode": "pitch",
            "study_count": 2,
            "studies": [{"rank": 1, "title": "RFP study", "relevancy": "high"}],
        }
    )
    result = {
        "values": {
            "messages": [
                {"type": "human", "content": "case studies in education"},
                {"type": "ai", "content": "", "tool_calls": [{"name": "browse_studies"}]},
                {"type": "tool", "name": "browse_studies", "content": browse_payload},
                {"type": "human", "content": "need to build RFP for education client"},
                {
                    "type": "ai",
                    "content": "",
                    "tool_calls": [{"name": "recommend_pitch_studies"}],
                },
                {
                    "type": "tool",
                    "name": "recommend_pitch_studies",
                    "content": recommend_payload,
                },
            ]
        }
    }
    reply, needs_shortlist = slack_service._reply_from_result(result, pitch_id)
    assert needs_shortlist is True
    assert "Browse results" not in reply


def test_browse_list_only_uses_latest_human_turn() -> None:
    browse_payload = json.dumps(
        {
            "ok": True,
            "mode": "browse",
            "study_count": 1,
            "studies": [
                {
                    "rank": 1,
                    "title": "Stale browse",
                    "category": "X",
                    "why_matched": "old",
                    "relevancy": "high",
                }
            ],
        }
    )
    messages = [
        {"type": "human", "content": "find education"},
        {"type": "tool", "name": "browse_studies", "content": browse_payload},
        {"type": "human", "content": "thanks"},
        {"type": "ai", "content": "Happy to help."},
    ]
    assert slack_service._browse_list_text(messages) is None


def test_checkbox_tick_updates_initial_options_without_selection() -> None:
    study_id = str(uuid4())
    blocks = [
        {
            "type": "section",
            "block_id": f"study_{study_id}",
            "text": {"type": "mrkdwn", "text": "Study"},
            "accessory": {
                "type": "checkboxes",
                "action_id": slack_service.ACTION_INCLUDE,
                "options": [
                    {
                        "text": {"type": "plain_text", "text": "Include"},
                        "value": study_id,
                    }
                ],
            },
        }
    ]
    selected = [{"text": {"type": "plain_text", "text": "Include"}, "value": study_id}]
    body = {
        "state": {
            "values": {
                f"study_{study_id}": {
                    slack_service.ACTION_INCLUDE: {
                        "type": "checkboxes",
                        "selected_options": selected,
                    }
                }
            }
        }
    }
    updated = slack_service.apply_checkbox_ticks(blocks, body)
    assert updated[0]["accessory"]["initial_options"] == selected


def test_generate_reads_selected_study_ids() -> None:
    a = str(uuid4())
    b = str(uuid4())
    body = {
        "state": {
            "values": {
                f"study_{a}": {
                    slack_service.ACTION_INCLUDE: {
                        "type": "checkboxes",
                        "selected_options": [{"value": a}],
                    }
                },
                f"study_{b}": {
                    slack_service.ACTION_INCLUDE: {
                        "type": "checkboxes",
                        "selected_options": [{"value": b}],
                    }
                },
            }
        }
    }
    ids = {str(x) for x in slack_service.selected_study_ids(body)}
    assert ids == {a, b}


def test_generate_with_no_ticks() -> None:
    assert slack_service.selected_study_ids({"state": {"values": {}}}) == []


def test_to_mrkdwn_and_split() -> None:
    assert "*bold*" in slack_format.to_mrkdwn("**bold**")
    parts = slack_format.split_text("a" * 8000, limit=3000)
    assert len(parts) >= 3
    assert all(len(p) <= 3000 for p in parts)


def test_to_mrkdwn_tables_and_html() -> None:
    raw = """# Fintech Payments Case Studies

| Study | Details |
| --- | --- |
| **Delivering a Secure Digital Wallet** | • Key Challenge: payments<br>• Outcome: shipped |
| Second Study | Category: Fintech |
"""
    out = slack_format.to_mrkdwn(raw)
    assert "<br>" not in out
    assert "| --- |" not in out
    assert "*Delivering a Secure Digital Wallet*" in out
    assert "Key Challenge" in out
    assert "*Fintech Payments Case Studies*" in out
    assert "•" in out


def test_apply_selection_from_slack_ids() -> None:
    user = auth_service.ensure_user(username="sel@example.com", password="x", name="S")
    pitch_id, study_ids = _seed_pitch_with_matches(user.id, study_count=3)
    chosen = [study_ids[0], study_ids[2]]
    result = pitch_service.apply_selection(
        pitch_id=pitch_id,
        user_id=user.id,
        study_ids=chosen,
    )
    assert result == [str(study_ids[0]), str(study_ids[2])]
    matches = pitch_service.list_matches_public(pitch_id)
    by_id = {str(m["study_id"]): m["selected"] for m in matches}
    assert by_id[str(study_ids[0])] is True
    assert by_id[str(study_ids[1])] is False
    assert by_id[str(study_ids[2])] is True


@pytest.mark.asyncio
async def test_events_route_rejects_without_secret(
    monkeypatch: pytest.MonkeyPatch,
    client,  # noqa: ANN001
) -> None:
    monkeypatch.setattr(settings, "SLACK_SIGNING_SECRET", "")
    reset_bolt_app()
    response = await client.post(
        "/slack/events",
        json={"type": "url_verification", "challenge": "x"},
    )
    assert response.status_code == 503


def test_bind_slack_user_id_persists() -> None:
    auth_service.ensure_user(username="c@example.com", password="x", name="C")
    with pitch_service.get_sync_session() as session:
        user = session.exec(select(User).where(User.username == "c@example.com")).one()
        user_id = user.id
    slack_service.bind_slack_user_id(user_id=user_id, slack_user_id="U_C")
    bound = slack_service.get_user_by_slack_id("U_C")
    assert bound is not None
    assert bound.id == user_id
