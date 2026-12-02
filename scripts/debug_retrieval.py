"""Trace a search query through each hybrid-retrieval stage.

Run manually from apps/api (or the API/worker container):

  python -m scripts.debug_retrieval "healthcare"
  python -m scripts.debug_retrieval "healthcare" --eval
  python -m scripts.debug_retrieval "healthcare" --title Orthodontics --title Cheetay
  python -m scripts.debug_retrieval "React Native" --study-id <uuid>

Without --title / --study-id / --eval, the script still prints pool sizes and the
final shortlist. Watched studies get a per-stage present/absent table.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.resolve import load_labels, normalize, normalize_title  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlmodel import select  # noqa: E402
from src.config import settings  # noqa: E402
from src.database import get_sync_session  # noqa: E402
from src.decks.models import Study  # noqa: E402
from src.embeddings import embed_texts  # noqa: E402
from src.pitches.query_expand import expand_search_query  # noqa: E402
from src.pitches.retrieval import (  # noqa: E402
    cap_chunks_per_study,
    chunk_part_name,
    group_studies_by_best_chunk,
    keyword_or_tsquery_sql,
    phrase_match_sql,
    query_phrases,
    rerank_document_text,
    rrf_merge,
)
from src.pitches.tools import _CHUNK_SELECT, _vector_literal  # noqa: E402
from src.rerank import rerank_texts  # noqa: E402

STAGES = (
    "vector",
    "keyword",
    "rrf",
    "fused_pool",
    "reranked",
    "final",
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Debug which retrieval stage drops watched case studies.",
    )
    parser.add_argument("search_query", help="Query string passed to retrieval (search_query).")
    parser.add_argument(
        "--title",
        action="append",
        default=[],
        help="Watch studies whose title contains this text (repeatable).",
    )
    parser.add_argument(
        "--study-id",
        action="append",
        default=[],
        help="Watch this study UUID (repeatable).",
    )
    parser.add_argument(
        "--eval",
        action="store_true",
        help="Also watch every relevant study labeled for this query in case_study_search.json.",
    )
    return parser.parse_args(argv)


def study_ids_from_titles(substrings: list[str]) -> dict[UUID, Study]:
    if not substrings:
        return {}
    needles = [normalize_title(item) for item in substrings]
    found: dict[UUID, Study] = {}
    with get_sync_session() as session:
        studies = session.exec(select(Study).where(Study.status == "active")).all()
    for study in studies:
        title = normalize_title(study.title)
        if any(needle in title for needle in needles):
            found[study.id] = study
    return found


def study_ids_from_uuids(raw_ids: list[str]) -> dict[UUID, Study]:
    if not raw_ids:
        return {}
    wanted = {UUID(item) for item in raw_ids}
    found: dict[UUID, Study] = {}
    with get_sync_session() as session:
        studies = session.exec(select(Study).where(Study.id.in_(wanted))).all()
    for study in studies:
        found[study.id] = study
    missing = wanted - found.keys()
    if missing:
        raise SystemExit(f"Unknown study id(s): {', '.join(str(item) for item in sorted(missing))}")
    return found


def study_ids_from_eval(search_query: str) -> dict[UUID, Study]:
    want = normalize(search_query)
    for row in load_labels():
        if normalize(str(row["search_query"])) != want:
            continue
        found: dict[UUID, Study] = {}
        with get_sync_session() as session:
            studies = {
                study.id: study
                for study in session.exec(select(Study).where(Study.status == "active")).all()
            }
        for item in row["relevant"]:
            section = normalize(str(item["section"]))
            title = normalize_title(str(item["title"]))
            matches = [
                study
                for study in studies.values()
                if normalize(study.section) == section and normalize_title(study.title) == title
            ]
            if not matches:
                matches = [
                    study for study in studies.values() if normalize_title(study.title) == title
                ]
            if len(matches) == 1:
                found[matches[0].id] = matches[0]
            elif len(matches) > 1:
                # Prefer the labeled section when several share a title.
                for study in matches:
                    if normalize(study.section) == section:
                        found[study.id] = study
                if not any(normalize(study.section) == section for study in matches):
                    for study in matches:
                        found[study.id] = study
            else:
                print(
                    f"warning: eval label not in DB: section={item['section']!r} "
                    f"title={item['title']!r}",
                    file=sys.stderr,
                )
        return found
    raise SystemExit(f"No eval labels for search_query={search_query!r}")


def resolve_watch_list(args: argparse.Namespace) -> dict[UUID, Study]:
    watched: dict[UUID, Study] = {}
    watched.update(study_ids_from_uuids(args.study_id))
    watched.update(study_ids_from_titles(args.title))
    if args.eval:
        watched.update(study_ids_from_eval(args.search_query))
    return watched


def unique_study_ids(rows: Iterable[Any], *, id_attr: str = "study_id") -> list[str]:
    seen: list[str] = []
    for row in rows:
        study_id = str(getattr(row, id_attr) if hasattr(row, id_attr) else row[id_attr])
        if study_id not in seen:
            seen.append(study_id)
    return seen


def chunk_rows_to_dicts(rows: list[Any]) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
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
    return by_id


def best_chunk_for_study(
    scored: list[dict[str, Any]],
    study_id: str,
) -> dict[str, Any] | None:
    matches = [item for item in scored if item["study_id"] == study_id]
    if not matches:
        return None
    return max(matches, key=lambda item: float(item["score"]))


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    query = args.search_query.strip()
    if len(query) < 2:
        print("search_query is too short", file=sys.stderr)
        return 1

    watched = resolve_watch_list(args)
    watch_ids = {str(study_id) for study_id in watched}

    expanded = expand_search_query(query)
    print(f"search_query: {query!r}")
    print(f"expanded_query: {expanded!r}")
    print(
        "settings: "
        f"VECTOR_K={settings.RETRIEVAL_VECTOR_K} "
        f"KEYWORD_K={settings.RETRIEVAL_KEYWORD_K} "
        f"FUSED_POOL={settings.RETRIEVAL_FUSED_POOL} "
        f"MAX_CHUNKS_PER_STUDY={settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY} "
        f"STUDY_LIMIT={settings.RETRIEVAL_STUDY_LIMIT} "
        f"RERANK_MIN_SCORE={settings.RERANK_MIN_SCORE}"
    )
    phrases = query_phrases(expanded)
    print(f"keyword phrases: {phrases or '(none)'}")
    if watched:
        print(f"watching {len(watched)} studies:")
        for study in sorted(watched.values(), key=lambda item: (item.section, item.title)):
            print(f"  - {study.id} | {study.section} | {study.title}")
    else:
        print("watching: (none — pass --eval, --title, or --study-id)")

    vector = embed_texts([expanded])[0]
    literal = _vector_literal(vector)
    presence: dict[str, dict[str, Any]] = {}
    for study_id, study in watched.items():
        row = {stage: False for stage in STAGES}
        row["title"] = study.title
        row["section"] = study.section
        presence[str(study_id)] = row

    with get_sync_session() as session:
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
        or_tsquery = keyword_or_tsquery_sql()
        phrase_sql, phrase_params = phrase_match_sql(phrases)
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
            {"q": expanded, "limit": settings.RETRIEVAL_KEYWORD_K, **phrase_params},
        ).all()

    vector_study_ids = unique_study_ids(vector_rows)
    keyword_study_ids = unique_study_ids(keyword_rows)
    print(f"\n== vector: {len(vector_rows)} chunks, {len(vector_study_ids)} studies")
    print(f"== keyword: {len(keyword_rows)} chunks, {len(keyword_study_ids)} studies")

    for study_id in watch_ids:
        if study_id in vector_study_ids:
            presence[study_id]["vector"] = True
            # Best (lowest) distance among that study's vector chunks.
            distances = [
                float(row.distance)
                for row in vector_rows
                if str(row.study_id) == study_id
            ]
            presence[study_id]["vector_best_distance"] = min(distances) if distances else None
            presence[study_id]["vector_rank"] = vector_study_ids.index(study_id) + 1
        if study_id in keyword_study_ids:
            presence[study_id]["keyword"] = True
            presence[study_id]["keyword_rank"] = keyword_study_ids.index(study_id) + 1

    by_id = chunk_rows_to_dicts([*vector_rows, *keyword_rows])
    vector_ids = [str(row.chunk_id) for row in vector_rows]
    keyword_ids = [str(row.chunk_id) for row in keyword_rows]
    fused_ids = rrf_merge(vector_ids, keyword_ids, k=settings.RETRIEVAL_RRF_K)
    rrf_study_ids = unique_study_ids(
        [{"study_id": by_id[chunk_id]["study_id"]} for chunk_id in fused_ids if chunk_id in by_id]
    )
    print(f"== rrf: {len(fused_ids)} chunk ids, {len(rrf_study_ids)} studies")
    for study_id in watch_ids:
        if study_id in rrf_study_ids:
            presence[study_id]["rrf"] = True
            presence[study_id]["rrf_rank"] = rrf_study_ids.index(study_id) + 1

    capped_ids = cap_chunks_per_study(
        fused_ids,
        {chunk_id: by_id[chunk_id]["study_id"] for chunk_id in by_id},
        pool_limit=settings.RETRIEVAL_FUSED_POOL,
        max_per_study=settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY,
    )
    candidates = [by_id[chunk_id] for chunk_id in capped_ids if chunk_id in by_id]
    pool_study_ids = unique_study_ids(candidates)
    per_study = settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY
    pool = settings.RETRIEVAL_FUSED_POOL
    print(
        f"== fused_pool: {len(candidates)} chunks, {len(pool_study_ids)} studies "
        f"(cap {per_study}/study, pool {pool})"
    )
    for study_id in watch_ids:
        if study_id in pool_study_ids:
            presence[study_id]["fused_pool"] = True
            presence[study_id]["fused_pool_rank"] = pool_study_ids.index(study_id) + 1

    if not candidates:
        print("\nNo candidates after fused pool. Stopping before rerank.")
        _print_watch_table(presence)
        return 0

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
    best_by_study: dict[str, float] = {}
    for item in scored:
        study_id = item["study_id"]
        score = float(item["score"])
        if study_id not in best_by_study or score > best_by_study[study_id]:
            best_by_study[study_id] = score
    rerank_study_order = sorted(
        best_by_study,
        key=lambda sid: best_by_study[sid],
        reverse=True,
    )
    print(f"== reranked: {len(scored)} chunks, {len(rerank_study_order)} studies")
    for study_id in watch_ids:
        if study_id in best_by_study:
            presence[study_id]["reranked"] = True
            presence[study_id]["best_score"] = best_by_study[study_id]
            presence[study_id]["rerank_rank"] = rerank_study_order.index(study_id) + 1
            best = best_chunk_for_study(scored, study_id)
            if best is not None:
                presence[study_id]["best_part"] = best["part"]
                presence[study_id]["best_text"] = best["text"][:180]

    shortlist = group_studies_by_best_chunk(
        scored,
        study_limit=settings.RETRIEVAL_STUDY_LIMIT,
        max_chunks_per_study=settings.RETRIEVAL_MAX_CHUNKS_PER_STUDY,
        min_score=settings.RERANK_MIN_SCORE,
    )
    print(f"== final: {len(shortlist)} studies (limit {settings.RETRIEVAL_STUDY_LIMIT})")
    for rank, item in enumerate(shortlist, start=1):
        marker = " <-- watched" if item["study_id"] in watch_ids else ""
        score = item["best_score"]
        title = item["title"]
        print(f"  {rank}. score={score:.4f} | {item['category']} | {title}{marker}")
        if item["study_id"] in watch_ids:
            presence[item["study_id"]]["final"] = True
            presence[item["study_id"]]["final_rank"] = rank
            presence[item["study_id"]]["best_score"] = item["best_score"]

    for _study_id, info in presence.items():
        if info.get("reranked") and not info.get("final"):
            score = info.get("best_score")
            if score is not None and score < settings.RERANK_MIN_SCORE:
                info["dropped_reason"] = f"below RERANK_MIN_SCORE ({settings.RERANK_MIN_SCORE})"
            elif info.get("rerank_rank", 0) > settings.RETRIEVAL_STUDY_LIMIT:
                info["dropped_reason"] = (
                    f"outside top STUDY_LIMIT ({settings.RETRIEVAL_STUDY_LIMIT}); "
                    f"rerank_rank={info.get('rerank_rank')}"
                )
            else:
                info["dropped_reason"] = "not in final shortlist"
        elif not info.get("fused_pool") and (info.get("vector") or info.get("keyword")):
            info["dropped_reason"] = "lost between RRF and fused pool cap"
        elif not info.get("vector") and not info.get("keyword"):
            info["dropped_reason"] = "never entered vector top-K or keyword top-K"

    _print_watch_table(presence)
    return 0


def _print_watch_table(presence: dict[str, dict[str, Any]]) -> None:
    if not presence:
        return
    print("\n== watched studies by stage")
    header = (
        f"{'study':<36} {'vec':>3} {'kw':>3} {'rrf':>3} {'pool':>4} "
        f"{'rerank':>6} {'final':>5}  detail"
    )
    print(header)
    print("-" * len(header))
    for study_id, info in sorted(
        presence.items(),
        key=lambda item: (
            item[1].get("final_rank") or 999,
            item[1].get("rerank_rank") or 999,
            item[1]["title"],
        ),
    ):
        detail_parts: list[str] = []
        if info.get("vector_rank"):
            detail_parts.append(f"vec#{info['vector_rank']}")
        if info.get("vector_best_distance") is not None:
            detail_parts.append(f"dist={info['vector_best_distance']:.4f}")
        if info.get("keyword_rank"):
            detail_parts.append(f"kw#{info['keyword_rank']}")
        if info.get("best_score") is not None:
            detail_parts.append(f"score={info['best_score']:.4f}")
        if info.get("rerank_rank"):
            detail_parts.append(f"rr#{info['rerank_rank']}")
        if info.get("final_rank"):
            detail_parts.append(f"final#{info['final_rank']}")
        if info.get("dropped_reason"):
            detail_parts.append(f"DROP: {info['dropped_reason']}")
        detail = ", ".join(detail_parts)
        print(
            f"{study_id:<36} "
            f"{_yn(info.get('vector')):>3} "
            f"{_yn(info.get('keyword')):>3} "
            f"{_yn(info.get('rrf')):>3} "
            f"{_yn(info.get('fused_pool')):>4} "
            f"{_yn(info.get('reranked')):>6} "
            f"{_yn(info.get('final')):>5}  "
            f"{info['title'][:60]}"
        )
        if detail:
            print(f"{'':36}       {detail}")
        if info.get("best_text"):
            print(f"{'':36}       part={info.get('best_part')} text={info['best_text']!r}")


def _yn(value: Any) -> str:
    return "Y" if value else "."


if __name__ == "__main__":
    raise SystemExit(main())
