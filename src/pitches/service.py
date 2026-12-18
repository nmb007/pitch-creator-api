"""Pitch persistence and page/match helpers."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from sqlalchemy import func
from sqlmodel import select

from src.config import settings
from src.database import get_sync_session
from src.decks.models import Study, StudyVersion
from src.exceptions import ConflictError, NotFoundError
from src.models import utcnow
from src.pitches.exceptions import EmptyInputError, EmptySelectionError, UnknownSelectionError
from src.pitches.extract import ALLOWED_EXTENSIONS, extract_text
from src.pitches.generate import append_page_revision, draft_page_content
from src.pitches.models import Pitch, PitchInput, PitchMatch, PitchPage, PitchRevision
from src.pitches.retrieval import escape_like

TITLE_MAX = 80


def thread_title(*, kind: str, body: str | None, file_name: str | None) -> str:
    if kind == "file" and file_name:
        return file_name[:200]
    text = (body or "").strip().replace("\n", " ")
    if len(text) <= TITLE_MAX:
        return text[:200]
    return text[: TITLE_MAX - 1].rstrip() + "…"


def create_from_message(*, user_id: UUID, message: str) -> Pitch:
    text = message.strip()
    if not text:
        raise EmptyInputError()
    return _insert(
        user_id=user_id,
        kind="message",
        body=text,
        file_name=None,
        storage_key=None,
        title=thread_title(kind="message", body=text, file_name=None),
    )


def create_from_file(*, user_id: UUID, file_name: str, data: bytes) -> Pitch:
    suffix = Path(file_name).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS or not data:
        raise EmptyInputError()
    safe_name = Path(file_name).name
    scratch = Path(settings.STORAGE_DIR) / "prospects" / "incoming"
    scratch.mkdir(parents=True, exist_ok=True)
    scratch_path = scratch / safe_name
    scratch_path.write_bytes(data)
    try:
        extracted = extract_text(scratch_path)
    finally:
        scratch_path.unlink(missing_ok=True)
    if not extracted:
        raise EmptyInputError()
    pitch = _insert(
        user_id=user_id,
        kind="file",
        body=extracted,
        file_name=safe_name,
        storage_key=None,
        title=thread_title(kind="file", body=extracted, file_name=safe_name),
    )
    folder = Path(settings.STORAGE_DIR) / "prospects" / str(pitch.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / safe_name).write_bytes(data)
    relative = f"prospects/{pitch.id}/{safe_name}"
    with get_sync_session() as session:
        incoming = session.exec(select(PitchInput).where(PitchInput.pitch_id == pitch.id)).one()
        incoming.storage_key = relative
        session.add(incoming)
        session.commit()
    return pitch


def opening_turn_text(pitch_id: UUID) -> str:
    """Opening brief from pitch_inputs (no PitchMessage write)."""
    with get_sync_session() as session:
        incoming = session.exec(select(PitchInput).where(PitchInput.pitch_id == pitch_id)).first()
        if incoming is None or not incoming.body:
            raise EmptyInputError()
        if incoming.kind == "file" and incoming.file_name:
            return f"Uploaded {incoming.file_name}\n\n{incoming.body}"
        return incoming.body


async def create_aegra_thread(*, pitch_id: UUID, user_id: UUID, email: str) -> None:
    from src.aegra_client import create_thread

    await create_thread(user_id=user_id, email=email, pitch_id=pitch_id)


def _insert(
    *,
    user_id: UUID,
    kind: str,
    body: str | None,
    file_name: str | None,
    storage_key: str | None,
    title: str,
) -> Pitch:
    with get_sync_session() as session:
        pitch = Pitch(created_by=user_id, title=title[:200])
        session.add(pitch)
        session.flush()
        session.add(
            PitchInput(
                pitch_id=pitch.id,
                kind=kind,
                body=body,
                file_name=file_name,
                storage_key=storage_key,
                created_by=user_id,
            )
        )
        session.commit()
        session.refresh(pitch)
        session.expunge(pitch)
        return pitch


def get_pitch(pitch_id: UUID, user_id: UUID) -> Pitch:
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        session.expunge(pitch)
        return pitch


def list_pitches(user_id: UUID) -> list[tuple[Pitch, bool]]:
    """List the user's pitches with has_page from a LEFT JOIN + aggregate."""
    with get_sync_session() as session:
        rows = list(
            session.exec(
                select(Pitch, (func.count(PitchPage.id) > 0).label("has_page"))
                .join(PitchRevision, PitchRevision.pitch_id == Pitch.id, isouter=True)
                .join(PitchPage, PitchPage.revision_id == PitchRevision.id, isouter=True)
                .where(Pitch.created_by == user_id)
                .group_by(Pitch.id)
                .order_by(Pitch.updated_at.desc())
            ).all()
        )
        result: list[tuple[Pitch, bool]] = []
        for pitch, page_exists in rows:
            session.expunge(pitch)
            result.append((pitch, bool(page_exists)))
        return result


def has_matches(pitch_id: UUID) -> bool:
    with get_sync_session() as session:
        row = session.exec(
            select(PitchMatch.id).where(PitchMatch.pitch_id == pitch_id).limit(1)
        ).first()
        return row is not None


def has_page(pitch_id: UUID) -> bool:
    with get_sync_session() as session:
        row = session.exec(
            select(PitchPage.id)
            .join(PitchRevision, PitchRevision.id == PitchPage.revision_id)
            .where(PitchRevision.pitch_id == pitch_id)
            .limit(1)
        ).first()
        return row is not None


def apply_selection(*, pitch_id: UUID, user_id: UUID, study_ids: list[UUID]) -> list[str]:
    """Validate and mark selected matches. Returns study id strings for graph resume."""
    unique_ids = list(dict.fromkeys(study_ids))
    if not unique_ids:
        raise EmptySelectionError()
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        page_exists = (
            session.exec(
                select(PitchPage.id)
                .join(PitchRevision, PitchRevision.id == PitchPage.revision_id)
                .where(PitchRevision.pitch_id == pitch_id)
                .limit(1)
            ).first()
            is not None
        )
        if page_exists:
            raise ConflictError()
        matches = list(
            session.exec(select(PitchMatch).where(PitchMatch.pitch_id == pitch_id)).all()
        )
        if not matches:
            raise NotFoundError()
        by_study = {match.study_id: match for match in matches}
        unknown = [study_id for study_id in unique_ids if study_id not in by_study]
        if unknown:
            raise UnknownSelectionError()
        selected = set(unique_ids)
        for match in matches:
            match.selected = match.study_id in selected
            session.add(match)
        pitch.updated_at = utcnow()
        session.add(pitch)
        session.commit()
    return [str(study_id) for study_id in unique_ids]


def get_page(pitch_id: UUID, user_id: UUID) -> dict:
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        page = _latest_page(session, pitch_id)
        if page is None:
            raise NotFoundError()
        return {
            "title": page.title,
            "body": page.body,
            "studies": _selected_study_details(session, pitch_id),
        }


def update_page(
    *,
    pitch_id: UUID,
    user_id: UUID,
    title: str,
    body: str,
    source: str = "edit",
) -> dict:
    """Append a revision and a new pitch_pages row."""
    clean_title = title.strip()[:200]
    clean_body = body.strip()
    if not clean_title or not clean_body:
        raise EmptyInputError()
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        if _latest_page(session, pitch_id) is None:
            raise NotFoundError()
    append_page_revision(
        pitch_id=pitch_id,
        user_id=user_id,
        title=clean_title,
        body=clean_body,
        source=source,
        bump_updated_at=True,
    )
    return get_page(pitch_id, user_id)


def remove_page_study(
    *,
    pitch_id: UUID,
    user_id: UUID,
    study_id: UUID,
    rewrite: bool = False,
    source: str = "edit",
) -> dict:
    """Deselect a study on the pitch page. Optionally rewrite title/body."""
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        if _latest_page(session, pitch_id) is None:
            raise NotFoundError()
        match = session.exec(
            select(PitchMatch)
            .where(PitchMatch.pitch_id == pitch_id)
            .where(PitchMatch.study_id == study_id)
            .where(PitchMatch.selected.is_(True))
        ).first()
        if match is None:
            raise NotFoundError()
        match.selected = False
        session.add(match)
        session.commit()

    if rewrite:
        drafted = draft_page_content(pitch_id)
        append_page_revision(
            pitch_id=pitch_id,
            user_id=user_id,
            title=drafted["title"],
            body=drafted["body"],
            source=source,
            bump_updated_at=False,
        )
    return get_page(pitch_id, user_id)


def add_page_study(
    *,
    pitch_id: UUID,
    user_id: UUID,
    study_id: UUID,
    rewrite: bool = False,
    source: str = "edit",
) -> dict:
    """Select a shortlisted study on the pitch page. Optionally rewrite title/body."""
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        if _latest_page(session, pitch_id) is None:
            raise NotFoundError()
        match = session.exec(
            select(PitchMatch)
            .where(PitchMatch.pitch_id == pitch_id)
            .where(PitchMatch.study_id == study_id)
        ).first()
        if match is None:
            raise NotFoundError()
        if match.selected:
            raise ConflictError()
        match.selected = True
        session.add(match)
        session.commit()

    if rewrite:
        drafted = draft_page_content(pitch_id)
        append_page_revision(
            pitch_id=pitch_id,
            user_id=user_id,
            title=drafted["title"],
            body=drafted["body"],
            source=source,
            bump_updated_at=False,
        )
    return get_page(pitch_id, user_id)


def find_pitch_match_studies(*, pitch_id: UUID, query: str) -> list[dict]:
    """Match query against titles of pitch_matches for this pitch (title only, in SQL)."""
    needle = query.strip()
    if not needle:
        return []
    pattern = f"%{escape_like(needle)}%"
    with get_sync_session() as session:
        rows = session.exec(
            select(PitchMatch, Study)
            .join(Study, Study.id == PitchMatch.study_id)
            .where(PitchMatch.pitch_id == pitch_id)
            .where(Study.title.ilike(pattern, escape="\\"))
            .order_by(PitchMatch.rank)
        ).all()
        return [
            {
                "study_id": str(study.id),
                "title": study.title or "",
                "section": study.section,
                "selected": bool(match.selected),
            }
            for match, study in rows
        ]


def pitch_owner_id(pitch_id: UUID) -> UUID:
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None:
            raise NotFoundError()
        return pitch.created_by


def regenerate_page(*, pitch_id: UUID, user_id: UUID, source: str = "chat") -> dict:
    """Rewrite title/body from current selection and append a revision."""
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        if _latest_page(session, pitch_id) is None:
            raise NotFoundError()
    drafted = draft_page_content(pitch_id)
    append_page_revision(
        pitch_id=pitch_id,
        user_id=user_id,
        title=drafted["title"],
        body=drafted["body"],
        source=source,
        bump_updated_at=True,
    )
    return get_page(pitch_id, user_id)


def _latest_page(session, pitch_id: UUID) -> PitchPage | None:  # noqa: ANN001
    return session.exec(
        select(PitchPage)
        .join(PitchRevision, PitchRevision.id == PitchPage.revision_id)
        .where(PitchRevision.pitch_id == pitch_id)
        .order_by(PitchRevision.created_at.desc())
    ).first()


def _selected_study_details(session, pitch_id: UUID) -> list[dict]:  # noqa: ANN001
    studies = []
    for match, study, version in session.exec(
        select(PitchMatch, Study, StudyVersion)
        .join(Study, Study.id == PitchMatch.study_id)
        .join(StudyVersion, StudyVersion.id == PitchMatch.study_version_id)
        .where(PitchMatch.pitch_id == pitch_id)
        .where(PitchMatch.selected.is_(True))
        .order_by(PitchMatch.rank)
    ).all():
        background = (version.background or "").strip()
        challenge = (version.challenge or "").strip()
        approach = (version.approach or "").strip()
        solution = (version.solution or "").strip()
        outcome = (version.outcome or "").strip()
        tech_stack = (version.tech_stack or "").strip()
        has_structured = any((background, challenge, approach, solution, outcome, tech_stack))
        studies.append(
            {
                "study_id": study.id,
                "rank": match.rank,
                "section": study.section,
                "title": study.title,
                "background": background,
                "challenge": challenge,
                "approach": approach,
                "solution": solution,
                "outcome": outcome,
                "tech_stack": tech_stack,
                "raw_text": "" if has_structured else (version.raw_text or "").strip(),
            }
        )
    return studies


def list_matches(pitch_id: UUID, user_id: UUID) -> list[dict]:
    with get_sync_session() as session:
        pitch = session.get(Pitch, pitch_id)
        if pitch is None or pitch.created_by != user_id:
            raise NotFoundError()
        return list_matches_public(pitch_id)


_RELEVANCY_ORDER = {"high": 0, "medium": 1, "low": 2}


def list_matches_public(pitch_id: UUID) -> list[dict]:
    with get_sync_session() as session:
        rows = session.exec(
            select(PitchMatch, Study)
            .join(Study, Study.id == PitchMatch.study_id)
            .where(PitchMatch.pitch_id == pitch_id)
            .order_by(PitchMatch.rank)
        ).all()
        payload = [
            {
                "rank": match.rank,
                "reason": match.reason,
                "source_quote": match.source_quote,
                "section": study.section,
                "title": study.title,
                "study_id": study.id,
                "selected": match.selected,
                "relevancy": match.relevancy,
            }
            for match, study in rows
        ]
        payload.sort(
            key=lambda row: (
                _RELEVANCY_ORDER.get(str(row.get("relevancy") or ""), 99),
                int(row.get("rank") or 0),
            )
        )
        return payload
