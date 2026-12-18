"""Retrieval tools for the pitch agent. Embed tool args, never pitches.title."""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from typing import Annotated, Any, Literal
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from sqlalchemy import text
from sqlmodel import delete

from src.config import settings
from src.costs.scope import usage_scope
from src.database import get_sync_session
from src.embeddings import embed_texts
from src.llm import complete_json, model_name_for
from src.pitches.grounding import ground_reason
from src.pitches.models import PitchMatch
from src.pitches.query_expand import expand_search_query
from src.pitches.retrieval import (
    cap_chunks_per_study,
    chunk_part_name,
    group_studies_by_best_chunk,
    keyword_or_tsquery_sql,
    phrase_match_sql,
    query_phrases,
    rerank_document_text,
    rrf_merge,
)
from src.rerank import rerank_texts
from src.tracing import span

logger = logging.getLogger(__name__)

MIN_QUERY_CHARS = 8

# Kept for tests that still set it. Prefer pitch_id_from_config in tools.
current_pitch_id: ContextVar[str] = ContextVar("current_pitch_id")
# A dict so the tool thread can flip it. ContextVar.set inside that thread is discarded.
awaiting_selection: ContextVar[dict[str, bool]] = ContextVar("awaiting_selection")


def pitch_id_from_config(config: RunnableConfig | None = None) -> UUID:
    if config:
        thread_id = (config.get("configurable") or {}).get("thread_id")
        if thread_id:
            return UUID(str(thread_id))
    try:
        return UUID(current_pitch_id.get())
    except LookupError as exc:
        raise RuntimeError("pitch thread_id is missing from the run config") from exc


def _mark_awaiting_selection(ready: bool) -> None:
    try:
        box = awaiting_selection.get()
    except LookupError:
        return
    box["ready"] = ready


_CHUNK_SELECT = """
    sc.id AS chunk_id,
    sc.text AS chunk_text,
    sv.id AS version_id,
    s.id AS study_id,
    s.title AS title,
    s.section AS category,
    sv.background AS background,
    sv.challenge AS challenge,
    sv.approach AS approach,
    sv.solution AS solution,
    sv.outcome AS outcome,
    sv.tech_stack AS tech_stack
"""


SEARCH_QUERY_RULES = """
search_query (required): 2 to 12 words. Use concrete nouns a case study would actually
contain: industry, product, and platform the user named. Copy those words. Do not add
synonyms. Do not add pitch language. Drop filler such as preparing, pitch, company,
seeking, solutions, case study, case studies, references, for a pitch.
Drop degree words (faster, stronger, best), scale boasts (millions of users), and
unnamed geography ("many countries" is not a region; "MENA" is).
If the user already named a short topic, copy it.
Never put the full sentence or a full RFP into search_query.
Examples:
- "We are preparing a pitch for a company with fintech/digital payments"
  → search_query: "fintech digital payments"
- "RFP for a React Native payments app in MENA"
  → search_query: "React Native payments MENA"
- "Find case studies on fintech or digital payments"
  → search_query: "fintech digital payments"
- "Travel company that needs a faster mobile app for flight and hotel search,
  cross-platform, preferably React Native, stronger search performance, secure
  mobile experience, users in many countries."
  → search_query: "travel mobile app React Native flight hotel"
"""

_BROWSE_DESCRIPTION = f"""Find Arbisoft case studies matching a topic or capability (not a full prospect pitch).

{SEARCH_QUERY_RULES.strip()}

Each study includes a grounded why_matched sentence and a relevancy rating
(high, medium, or low). The app shows those cards."""

_RECOMMEND_DESCRIPTION = f"""Recommend the best case studies for a prospect brief or RFP-style pitch request.

{SEARCH_QUERY_RULES.strip()}

brief (required): the user's message unchanged, including any real constraints.
Do not shorten brief. Do not use brief as the search string. Retrieval uses
search_query only; brief is for explaining why each study fits.

Each study includes a grounded reason and a relevancy rating (high, medium, or low).
The app shows the shortlist. Stop after this tool call."""


@tool(description=_BROWSE_DESCRIPTION)
def browse_studies(
    search_query: str,
    config: Annotated[RunnableConfig, InjectedToolArg],
) -> str:
    """Find Arbisoft case studies matching a topic or capability."""
    cleaned = search_query.strip()
    if len(cleaned) < MIN_QUERY_CHARS:
        return json.dumps({"ok": False, "error": "Query too short", "studies": []})
    pitch_id = pitch_id_from_config(config)
    with usage_scope(feature="browse_studies", pitch_id=pitch_id):
        shortlist = _retrieve(cleaned)
        rows = _browse_rows(cleaned, shortlist, str(pitch_id))
    _mark_awaiting_selection(False)
    return json.dumps({"ok": True, "mode": "browse", "study_count": len(rows), "studies": rows})


@tool(description=_RECOMMEND_DESCRIPTION)
def recommend_pitch_studies(
    search_query: str,
    brief: str,
    config: Annotated[RunnableConfig, InjectedToolArg],
) -> str:
    """Recommend the best case studies for a prospect brief or RFP-style pitch request."""
    cleaned_query = search_query.strip()
    cleaned_brief = brief.strip()
    if len(cleaned_query) < MIN_QUERY_CHARS:
        return json.dumps({"ok": False, "error": "Query too short", "studies": []})
    if len(cleaned_brief) < MIN_QUERY_CHARS:
        return json.dumps({"ok": False, "error": "Brief too short", "studies": []})
    pitch_id = pitch_id_from_config(config)
    with usage_scope(feature="recommend_pitch_studies", pitch_id=pitch_id):
        shortlist = _retrieve(cleaned_query)
        rows = _persist_matches(pitch_id, cleaned_brief, shortlist)
    # An empty shortlist still needs an assistant reply. Only a saved list waits.
    _mark_awaiting_selection(bool(rows))
    return json.dumps({"ok": True, "mode": "pitch", "study_count": len(rows), "studies": rows})


def pitch_tools() -> list[Any]:
    return [browse_studies, recommend_pitch_studies]


def _retrieve(query: str) -> list[dict[str, Any]]:
    # Expanded terms widen vector/keyword recall; rerank keeps the original query.
    expanded = expand_search_query(query)
    vector = embed_texts([expanded])[0]
    literal = _vector_literal(vector)
    with get_sync_session() as session:
        with span(
            "vector_search",
            inputs={"limit": settings.RETRIEVAL_VECTOR_K},
        ) as vector_out:
            vector_rows = session.execute(
                text(
                    f"""
                    SELECT {_CHUNK_SELECT},
                           (sc.embedding <=> CAST(:embedding AS vector)) AS distance
                    FROM study_chunks AS sc
                    JOIN study_versions AS sv
                      ON sv.id = sc.study_version_id AND sv.is_current
                    JOIN studies AS s ON s.id = sv.study_id AND s.status = 'active'
                    ORDER BY sc.embedding <=> CAST(:embedding AS vector)
                    LIMIT :limit
                    """
                ),
                {"embedding": literal, "limit": settings.RETRIEVAL_VECTOR_K},
            ).all()
            vector_out["row_count"] = len(vector_rows)
            vector_out["limit"] = settings.RETRIEVAL_VECTOR_K
        or_tsquery = keyword_or_tsquery_sql()
        # Boost each word pair. Do not ILIKE the whole query: a longer
        # search_query never appears as one contiguous phrase.
        phrase_sql, phrase_params = phrase_match_sql(query_phrases(expanded))
        with span(
            "keyword_search",
            inputs={"limit": settings.RETRIEVAL_KEYWORD_K},
        ) as keyword_out:
            keyword_rows = session.execute(
                text(
                    f"""
                    SELECT {_CHUNK_SELECT},
                           ts_rank_cd(sc.text_search, {or_tsquery}) AS rank,
                           ({phrase_sql}) AS phrase_hit
                    FROM study_chunks AS sc
                    JOIN study_versions AS sv
                      ON sv.id = sc.study_version_id AND sv.is_current
                    JOIN studies AS s ON s.id = sv.study_id AND s.status = 'active'
                    WHERE sc.text_search @@ {or_tsquery}
                    ORDER BY phrase_hit DESC, rank DESC
                    LIMIT :limit
                    """
                ),
                {
                    "q": expanded,
                    "limit": settings.RETRIEVAL_KEYWORD_K,
                    **phrase_params,
                },
            ).all()
            keyword_out["row_count"] = len(keyword_rows)
            keyword_out["limit"] = settings.RETRIEVAL_KEYWORD_K

        by_id: dict[str, Any] = {}
        for row in (*vector_rows, *keyword_rows):
            chunk_id = str(row.chunk_id)
            if chunk_id in by_id:
                continue
            fields = {
                "background": row.background or "",
                "challenge": row.challenge or "",
                "approach": row.approach or "",
                "solution": row.solution or "",
                "outcome": row.outcome or "",
                "tech_stack": row.tech_stack or "",
            }
            by_id[chunk_id] = {
                "chunk_id": chunk_id,
                "study_id": str(row.study_id),
                "version_id": str(row.version_id),
                "title": row.title,
                "category": row.category,
                "text": row.chunk_text,
                "part": chunk_part_name(row.chunk_text, fields),
            }

        vector_ids = [str(row.chunk_id) for row in vector_rows]
        keyword_ids = [str(row.chunk_id) for row in keyword_rows]
        fused_ids = rrf_merge(
            vector_ids,
            keyword_ids,
            k=settings.RETRIEVAL_RRF_K,
        )
        capped_ids = cap_chunks_per_study(
            fused_ids,
            {chunk_id: by_id[chunk_id]["study_id"] for chunk_id in by_id},
            pool_limit=settings.RETRIEVAL_FUSED_POOL,
            max_per_study=settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY,
        )
        candidates = [by_id[chunk_id] for chunk_id in capped_ids if chunk_id in by_id]
        if not candidates:
            return []

        scores = rerank_texts(
            query,
            [
                rerank_document_text(
                    category=item["category"],
                    title=item["title"],
                    text=item["text"],
                )
                for item in candidates
            ],
        )
        scored = [
            {**item, "score": float(score)} for item, score in zip(candidates, scores, strict=True)
        ]
        scored.sort(key=lambda item: item["score"], reverse=True)
        return group_studies_by_best_chunk(
            scored,
            study_limit=settings.RETRIEVAL_STUDY_LIMIT,
            max_chunks_per_study=settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY,
            min_score=settings.RERANK_MIN_SCORE,
        )


def _browse_rows(
    query: str,
    shortlist: list[dict[str, Any]],
    pitch_id: str,
) -> list[dict[str, Any]]:
    """Build browse studies with why_matched + relevancy; omit chunks from JSON."""
    rows: list[dict[str, Any]] = []
    for rank, item in enumerate(shortlist, start=1):
        chunks = list(item["chunks"])
        quote = "\n\n".join(chunk["text"] for chunk in chunks).strip()
        drafted, relevancy = _draft_reason(query, item["title"], quote, pitch_id)
        rows.append(
            {
                "rank": rank,
                "study_id": item["study_id"],
                "category": item["category"],
                "title": item["title"],
                "why_matched": ground_reason(drafted, quote) or _fallback(quote),
                "relevancy": relevancy,
            }
        )
    return rows


def _persist_matches(
    pitch_id: UUID,
    query: str,
    shortlist: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    with get_sync_session() as session:
        session.execute(delete(PitchMatch).where(PitchMatch.pitch_id == pitch_id))
        rows: list[dict[str, Any]] = []
        for rank, item in enumerate(shortlist, start=1):
            chunks = list(item["chunks"])
            quote = "\n\n".join(chunk["text"] for chunk in chunks).strip()
            drafted, relevancy = _draft_reason(query, item["title"], quote, str(pitch_id))
            reason = ground_reason(drafted, quote) or _fallback(quote)
            session.add(
                PitchMatch(
                    pitch_id=pitch_id,
                    study_id=UUID(item["study_id"]),
                    study_version_id=UUID(item["version_id"]),
                    rank=rank,
                    reason=reason,
                    source_quote=quote,
                    relevancy=relevancy,
                    selected=False,
                )
            )
            rows.append(
                {
                    "rank": rank,
                    "study_id": item["study_id"],
                    "category": item["category"],
                    "title": item["title"],
                    "chunks": chunks,
                    "relevancy": relevancy,
                    "why_matched": reason,
                }
            )
        session.commit()
        rows.sort(
            key=lambda row: (
                {"high": 0, "medium": 1, "low": 2}.get(str(row.get("relevancy") or ""), 99),
                int(row.get("rank") or 0),
            )
        )
        return rows


Relevancy = Literal["high", "medium", "low"]

_DRAFT_REASON_SCHEMA: dict[str, Any] = {
    "title": "DraftStudyReason",
    "type": "object",
    "properties": {
        "why_matched": {
            "type": "string",
            "description": "One or two sentences grounded only in the passages",
        },
        "relevancy": {
            "type": "string",
            "enum": ["high", "medium", "low"],
            "description": (
                "How well this study fits the prospect: high = strong direct fit, "
                "medium = partial or adjacent fit, low = weak or tangential fit"
            ),
        },
    },
    "required": ["why_matched", "relevancy"],
    "additionalProperties": False,
}

_DRAFT_REASON_SYSTEM = (
    "Explain why this case study might fit the prospect. "
    "Use only facts that appear in the passages. One or two sentences. "
    "Also rate relevancy as high, medium, or low: high when the study closely "
    "matches the prospect's industry, product, or capability; medium when it "
    "partially matches; low when the link is weak or only tangential. "
    'Reply with JSON only: {"why_matched":"<text>","relevancy":"high|medium|low"}.'
)


def _normalize_relevancy(value: Any) -> Relevancy:
    raw = str(value or "").strip().lower()
    if raw in {"high", "medium", "low"}:
        return raw  # type: ignore[return-value]
    return "medium"


def _draft_reason(
    prospect: str, title: str, quote: str, pitch_id: str
) -> tuple[str, Relevancy]:
    if not quote:
        return "", "medium"
    if not settings.OPENAI_API_KEY:
        return _fallback(quote), "medium"
    user = (
        f"Prospect:\n{prospect[:4000]}\n\n"
        f"Study: {title}\n\n"
        f"Passages:\n{quote[:6000]}"
    )
    try:
        with usage_scope(feature="draft_reason", pitch_id=UUID(pitch_id)):
            payload = complete_json(
                system=_DRAFT_REASON_SYSTEM,
                user=user,
                schema=_DRAFT_REASON_SCHEMA,
                role="pitch",
                tags=[pitch_id, model_name_for("pitch"), "draft_reason"],
                metadata={
                    "pitch_id": pitch_id,
                    "model": model_name_for("pitch"),
                    "feature": "draft_reason",
                },
                run_name="draft_reason",
            )
    except Exception:
        logger.exception("Draft reason failed for pitch %s", pitch_id)
        return _fallback(quote), "medium"
    text = str(payload.get("why_matched") or "").strip()
    relevancy = _normalize_relevancy(payload.get("relevancy"))
    return (text or _fallback(quote)), relevancy


def _fallback(quote: str) -> str:
    sentence = quote.strip().split("\n", maxsplit=1)[0]
    return sentence[:400]


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"
