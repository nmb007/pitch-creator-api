"""Resolve labeled study section+title pairs to active database rows."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlmodel import select
from src.database import get_sync_session
from src.decks.models import Study

LABELS_PATH = Path(__file__).resolve().parent / "case_study_search.json"
DATASET_NAME = "case-study-search"


def load_labels(path: Path = LABELS_PATH) -> list[dict[str, Any]]:
    """Load the hand-labeled search queries and relevant study headlines."""
    return json.loads(path.read_text(encoding="utf-8"))


def normalize(value: str) -> str:
    """Collapse whitespace and case for title and section comparison."""
    return " ".join(value.split()).casefold()


def normalize_title(value: str) -> str:
    """Normalize a study title and drop a leading Case Study: prefix."""
    text = normalize(value)
    prefix = "case study:"
    if text.startswith(prefix):
        return text[len(prefix) :].lstrip()
    return text


def list_active_studies() -> list[Study]:
    with get_sync_session() as session:
        query = select(Study).where(Study.status == "active").order_by(Study.section, Study.title)
        return list(session.exec(query).all())


def resolve_study(
    section: str,
    title: str,
    studies: list[Study],
) -> Study:
    """Find one active study for a labeled section+title.

    Prefer an exact section and title match. If the section in the label file
    does not match the database, fall back to a unique title match. Stop with
    nearby titles when nothing matches.
    """
    want_section = normalize(section)
    want_title = normalize_title(title)
    exact = [
        study
        for study in studies
        if normalize(study.section) == want_section and normalize_title(study.title) == want_title
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise LookupError(
            f"Multiple studies for section={section!r} title={title!r}: "
            + ", ".join(str(study.id) for study in exact)
        )

    by_title = [study for study in studies if normalize_title(study.title) == want_title]
    if len(by_title) == 1:
        return by_title[0]
    if len(by_title) > 1:
        options = "; ".join(f"{study.section!r} / {study.title!r}" for study in by_title)
        raise LookupError(
            f"Title {title!r} matches more than one study; set the section. Matches: {options}"
        )

    catalog = [f"{study.section} | {study.title}" for study in studies]
    near = difflib.get_close_matches(f"{section} | {title}", catalog, n=8, cutoff=0.3)
    if not near:
        near = difflib.get_close_matches(title, [study.title for study in studies], n=8, cutoff=0.3)
    hint = "\n".join(f"  - {item}" for item in near) if near else "  (no close titles)"
    raise LookupError(f"No active study for section={section!r} title={title!r}. Closest:\n{hint}")


def resolve_labels(
    labels: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Turn each label into search_query plus resolved relevant studies."""
    rows = labels if labels is not None else load_labels()
    studies = list_active_studies()
    if not studies:
        raise RuntimeError(
            "No active studies in the database. Import the Master Case Studies deck first."
        )

    resolved: list[dict[str, Any]] = []
    for row in rows:
        query = str(row["search_query"]).strip()
        relevant: list[dict[str, str]] = []
        seen: set[UUID] = set()
        for item in row["relevant"]:
            study = resolve_study(str(item["section"]), str(item["title"]), studies)
            if study.id in seen:
                continue
            seen.add(study.id)
            relevant.append(
                {
                    "study_id": str(study.id),
                    "section": study.section,
                    "title": study.title,
                }
            )
        resolved.append({"search_query": query, "relevant_studies": relevant})
    return resolved
