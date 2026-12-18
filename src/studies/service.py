"""Study catalog reads."""

from __future__ import annotations

from uuid import UUID

from sqlmodel import select

from src.database import get_sync_session
from src.decks.models import Study, StudyVersion
from src.exceptions import NotFoundError


def version_sections(version: StudyVersion) -> dict[str, str]:
    """Structured fields from a version. raw_text only when all sections are empty."""
    background = (version.background or "").strip()
    challenge = (version.challenge or "").strip()
    approach = (version.approach or "").strip()
    solution = (version.solution or "").strip()
    outcome = (version.outcome or "").strip()
    tech_stack = (version.tech_stack or "").strip()
    has_structured = any((background, challenge, approach, solution, outcome, tech_stack))
    return {
        "background": background,
        "challenge": challenge,
        "approach": approach,
        "solution": solution,
        "outcome": outcome,
        "tech_stack": tech_stack,
        "raw_text": "" if has_structured else (version.raw_text or "").strip(),
    }


def list_active_studies() -> list[Study]:
    with get_sync_session() as session:
        studies = list(session.exec(select(Study).where(Study.status == "active")).all())
        for study in studies:
            session.expunge(study)
        return studies


def get_active_study(study_id: UUID) -> dict:
    with get_sync_session() as session:
        study = session.get(Study, study_id)
        if study is None or study.status != "active":
            raise NotFoundError()
        version = session.exec(
            select(StudyVersion)
            .where(StudyVersion.study_id == study_id)
            .where(StudyVersion.is_current.is_(True))
        ).first()
        if version is None:
            raise NotFoundError()
        return {
            "id": study.id,
            "section": study.section,
            "title": study.title,
            "client_name": study.client_name,
            **version_sections(version),
        }
