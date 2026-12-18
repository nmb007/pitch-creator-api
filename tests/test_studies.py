"""Active study list and detail routes."""

from uuid import uuid4

from src.auth import service as auth_service
from src.decks.models import DeckImport, Study, StudyVersion
from src.studies import service as study_service


async def _token(client, *, username: str = "studies@example.com") -> str:  # noqa: ANN001
    auth_service.ensure_user(
        username=username,
        password="correct-password",
        name="Studies Person",
    )
    response = await client.post(
        "/v1/auth/login",
        json={"username": username, "password": "correct-password"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def _seed_study(
    user_id,  # noqa: ANN001
    *,
    title: str = "Fintech platform",
    status: str = "active",
    background: str = "Background text.",
    challenge: str = "Challenge text.",
    approach: str = "",
    solution: str = "",
    outcome: str = "",
    tech_stack: str = "",
    raw_text: str = "Raw study body.",
) -> Study:
    with study_service.get_sync_session() as session:
        deck = DeckImport(
            uploaded_by=user_id,
            file_name="deck.pptx",
            sha256=uuid4().hex + uuid4().hex,
            status="completed",
        )
        session.add(deck)
        session.flush()
        study = Study(
            section="Fintech Design",
            title=f"{title}-{uuid4().hex[:8]}",
            client_name="iFinance",
            status=status,
        )
        session.add(study)
        session.flush()
        session.add(
            StudyVersion(
                study_id=study.id,
                deck_import_id=deck.id,
                slide_numbers=[1],
                content_hash=uuid4().hex,
                background=background,
                challenge=challenge,
                approach=approach,
                solution=solution,
                outcome=outcome,
                tech_stack=tech_stack,
                raw_text=raw_text,
                is_current=True,
            )
        )
        session.commit()
        session.refresh(study)
        session.expunge(study)
        return study


async def test_list_studies_requires_auth(client) -> None:  # noqa: ANN001
    response = await client.get("/v1/studies")
    assert response.status_code == 401


async def test_list_active_studies(client) -> None:  # noqa: ANN001
    token = await _token(client, username="list-studies@example.com")
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    user_id = me.json()["id"]
    from uuid import UUID

    active = _seed_study(UUID(user_id), title="Active study")
    _seed_study(UUID(user_id), title="Hidden study", status="hidden")

    response = await client.get(
        "/v1/studies",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    rows = response.json()
    ids = {row["id"] for row in rows}
    assert str(active.id) in ids
    assert all(row["status"] == "active" for row in rows)
    assert not any(row["title"].startswith("Hidden study") for row in rows)


async def test_get_study_requires_auth(client) -> None:  # noqa: ANN001
    response = await client.get(f"/v1/studies/{uuid4()}")
    assert response.status_code == 401


async def test_get_study_returns_structured_sections(client) -> None:  # noqa: ANN001
    from uuid import UUID

    token = await _token(client, username="get-study@example.com")
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    study = _seed_study(
        UUID(me.json()["id"]),
        background="We built payments.",
        challenge="Legacy rails.",
        approach="API-first BNPL.",
        solution="Installment APIs.",
        outcome="Faster checkout.",
        tech_stack="Python",
        raw_text="Should not appear when structured.",
    )

    response = await client.get(
        f"/v1/studies/{study.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(study.id)
    assert body["section"] == "Fintech Design"
    assert body["client_name"] == "iFinance"
    assert body["background"] == "We built payments."
    assert body["challenge"] == "Legacy rails."
    assert body["approach"] == "API-first BNPL."
    assert body["solution"] == "Installment APIs."
    assert body["outcome"] == "Faster checkout."
    assert body["tech_stack"] == "Python"
    assert body["raw_text"] == ""


async def test_get_study_falls_back_to_raw_text(client) -> None:  # noqa: ANN001
    from uuid import UUID

    token = await _token(client, username="get-study-raw@example.com")
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    study = _seed_study(
        UUID(me.json()["id"]),
        background="",
        challenge="",
        approach="",
        solution="",
        outcome="",
        tech_stack="",
        raw_text="Only the raw case study body.",
    )

    response = await client.get(
        f"/v1/studies/{study.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["raw_text"] == "Only the raw case study body."
    assert body["background"] == ""


async def test_get_study_hidden_or_unknown_is_404(client) -> None:  # noqa: ANN001
    from uuid import UUID

    token = await _token(client, username="get-study-missing@example.com")
    me = await client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    hidden = _seed_study(UUID(me.json()["id"]), title="Hidden detail", status="hidden")

    missing = await client.get(
        f"/v1/studies/{uuid4()}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Study not found"

    hidden_response = await client.get(
        f"/v1/studies/{hidden.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert hidden_response.status_code == 404
    assert hidden_response.json()["detail"] == "Study not found"
