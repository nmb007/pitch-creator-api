"""Measure feature model costs and write an Excel workbook.

Run manually from apps/api (this plan does not auto-run the script):

  uv run python -m scripts.cost_sheet

Before scenarios, the script warns and waits for a typed ``yes``. That answer
deletes studies and related pitch rows, clears ``~/.cache/pitch-structure``,
then ingests docs/Master Case Studies.pptx and runs browse / recommend+generate /
revise model calls. Results go to apps/api/cost-sheet.xlsx by default.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import sys
import uuid
from pathlib import Path
from uuid import UUID

from sqlmodel import Session, col, delete, select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import runtime  # noqa: E402
from src.auth import service as auth_service  # noqa: E402
from src.auth.models import User  # noqa: E402
from src.config import configure_tracing, settings  # noqa: E402
from src.costs.models import ModelUsage  # noqa: E402
from src.costs.scope import usage_scope  # noqa: E402
from src.costs.workbook import write_cost_workbook  # noqa: E402
from src.database import get_sync_session, sync_engine  # noqa: E402
from src.decks import service as deck_service  # noqa: E402
from src.decks.models import (  # noqa: E402
    DeckImport,
    Study,
    StudyChunk,
    StudyImage,
    StudyVersion,
)
from src.pitches import service as pitch_service  # noqa: E402
from src.pitches.generate import revise_body_content  # noqa: E402
from src.pitches.graph import compile_graph  # noqa: E402
from src.pitches.models import (  # noqa: E402
    Pitch,
    PitchInput,
    PitchMatch,
    PitchPage,
    PitchRevision,
)
from src.slack.models import SlackThread  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_XLSX = ROOT / "cost-sheet.xlsx"
STRUCTURE_CACHE = Path.home() / ".cache" / "pitch-structure"


def master_pptx_path() -> Path:
    """Host repo uses docs/ next to apps/; Docker mounts that tree at /app/docs."""
    candidates = (
        ROOT / "docs" / "Master Case Studies.pptx",
        ROOT.parent.parent / "docs" / "Master Case Studies.pptx",
    )
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]

BOOKME_BRIEF = (
    "We are preparing a pitch for a travel company “Bookme.pk” that needs a "
    "faster mobile app for flight and hotel search. They serve millions of "
    "users across many countries and want a cross-platform build, preferably "
    "React Native, with stronger search performance and a secure mobile "
    "experience."
)

BROWSE_QUERY = "Find case studies about React Native mobile apps and search performance."

WARNING = """\
WARNING: Continuing will DELETE data from this database and clear the ingest cache.

Tables emptied (foreign-key order):
  slack_threads, pitch_pages, pitch_revisions, pitch_messages, pitch_inputs,
  pitch_matches, pitches that reference studies,
  study_chunks, study_images, study_versions, studies, deck_imports

Also removed:
  {cache}

users and brand_assets stay. Existing model_usage rows stay.
Type yes to continue, anything else to abort: """.format(cache=STRUCTURE_CACHE)


def confirm_destructive_reset(prompt_input=input) -> bool:  # noqa: ANN001
    answer = prompt_input(WARNING)
    return str(answer).strip().lower() == "yes"


def clear_structure_cache() -> None:
    if STRUCTURE_CACHE.exists():
        shutil.rmtree(STRUCTURE_CACHE)
        logger.info("Removed structure cache at %s", STRUCTURE_CACHE)
    STRUCTURE_CACHE.mkdir(parents=True, exist_ok=True)


def clear_studies_and_related_pitches(session: Session) -> None:
    """Delete studies, deck imports, and every pitch that references a study."""
    pitch_ids = list(session.exec(select(PitchMatch.pitch_id).distinct()).all())
    if pitch_ids:
        session.execute(delete(SlackThread).where(col(SlackThread.pitch_id).in_(pitch_ids)))
        revision_ids = list(
            session.exec(
                select(PitchRevision.id).where(col(PitchRevision.pitch_id).in_(pitch_ids))
            ).all()
        )
        if revision_ids:
            session.execute(
                delete(PitchPage).where(col(PitchPage.revision_id).in_(revision_ids))
            )
        session.execute(
            delete(PitchRevision).where(col(PitchRevision.pitch_id).in_(pitch_ids))
        )
        session.execute(delete(PitchInput).where(col(PitchInput.pitch_id).in_(pitch_ids)))
        session.execute(delete(PitchMatch).where(col(PitchMatch.pitch_id).in_(pitch_ids)))
        session.execute(delete(Pitch).where(col(Pitch.id).in_(pitch_ids)))

    session.execute(delete(StudyChunk))
    session.execute(delete(StudyImage))
    session.execute(delete(StudyVersion))
    session.execute(delete(Study))
    session.execute(delete(DeckImport))
    session.commit()
    logger.info("Cleared studies, deck imports, and related pitches")


def resolve_user_id() -> UUID:
    email = (settings.SEED_USER_EMAIL or "").strip()
    password = (settings.SEED_USER_PASSWORD or "").strip()
    if email and password:
        user = auth_service.ensure_user(
            username=email,
            password=password,
            name=settings.SEED_USER_NAME or email,
        )
        return user.id
    with get_sync_session() as session:
        user = session.exec(select(User).order_by(User.created_at)).first()
        if user is None:
            raise RuntimeError(
                "No user found. Set SEED_USER_EMAIL and SEED_USER_PASSWORD, or create a user."
            )
        return user.id


def create_deck_and_import(*, user_id: UUID, path: Path) -> UUID:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    with get_sync_session() as session:
        deck = DeckImport(
            uploaded_by=user_id,
            file_name=path.name,
            sha256=digest,
            status="queued",
        )
        session.add(deck)
        session.commit()
        session.refresh(deck)
        deck_id = deck.id
    deck_service.save_deck_file(deck_id, data)
    deck_service.run_import(deck_id)
    return deck_id


async def run_graph_turn(*, pitch_id: UUID, text: str) -> None:
    from langchain_core.messages import HumanMessage

    graph = runtime.graph
    if graph is None:
        raise RuntimeError("runtime.graph is not set")
    config = {"configurable": {"thread_id": str(pitch_id)}}
    await graph.ainvoke(
        {
            "pitch_id": str(pitch_id),
            "messages": [HumanMessage(content=text)],
            "awaiting_selection": False,
        },
        config,
    )


async def resume_graph_selection(*, pitch_id: UUID, study_ids: list[str]) -> None:
    from langgraph.types import Command

    graph = runtime.graph
    if graph is None:
        raise RuntimeError("runtime.graph is not set")
    config = {"configurable": {"thread_id": str(pitch_id)}}
    await graph.ainvoke(Command(resume=study_ids), config)


async def run_browse(*, user_id: UUID, scenario_id: str) -> UUID:
    pitch = pitch_service.create_from_message(user_id=user_id, message=BROWSE_QUERY)
    with usage_scope(scenario_id=scenario_id, pitch_id=pitch.id, feature="browse_studies"):
        await run_graph_turn(pitch_id=pitch.id, text=BROWSE_QUERY)
    return pitch.id


async def run_recommend_and_generate(*, user_id: UUID, scenario_id: str) -> UUID:
    pitch = pitch_service.create_from_message(user_id=user_id, message=BOOKME_BRIEF)
    with usage_scope(
        scenario_id=scenario_id,
        pitch_id=pitch.id,
        feature="recommend_pitch_studies",
    ):
        try:
            await run_graph_turn(pitch_id=pitch.id, text=BOOKME_BRIEF)
        except Exception as exc:
            # Selection interrupt is expected after recommend.
            if type(exc).__name__ != "GraphInterrupt":
                raise
    matches = pitch_service.list_matches_public(pitch.id)
    study_ids = [UUID(str(item["study_id"])) for item in matches]
    if not study_ids:
        logger.warning("Recommend returned no studies; skipping generate")
        return pitch.id
    selected = pitch_service.apply_selection(
        pitch_id=pitch.id,
        user_id=user_id,
        study_ids=study_ids,
    )
    with usage_scope(scenario_id=scenario_id, pitch_id=pitch.id, feature="pitch_generate"):
        await resume_graph_selection(pitch_id=pitch.id, study_ids=selected)
    return pitch.id


async def run_revise_tools(*, pitch_id: UUID, user_id: UUID, scenario_id: str) -> None:
    page = pitch_service.get_page(pitch_id, user_id)
    matches = pitch_service.list_matches_public(pitch_id)
    selected = [item for item in matches if item.get("selected")]
    unselected = [item for item in matches if not item.get("selected")]

    with usage_scope(scenario_id=scenario_id, pitch_id=pitch_id, feature="update_body"):
        new_body = revise_body_content(
            pitch_id=pitch_id,
            current_title=page["title"],
            current_body=page["body"],
            instruction="Tighten the opening paragraph slightly.",
            section=None,
        )
        pitch_service.update_page(
            pitch_id=pitch_id,
            user_id=user_id,
            title=page["title"],
            body=new_body,
            source="chat",
        )

    if unselected:
        with usage_scope(scenario_id=scenario_id, pitch_id=pitch_id, feature="add_study"):
            pitch_service.add_page_study(
                pitch_id=pitch_id,
                user_id=user_id,
                study_id=UUID(str(unselected[0]["study_id"])),
                rewrite=True,
                source="chat",
            )
    else:
        logger.warning("No unselected study for add_study rewrite; skipping")

    page = pitch_service.get_page(pitch_id, user_id)
    selected = list(page["studies"])
    if len(selected) >= 2:
        with usage_scope(scenario_id=scenario_id, pitch_id=pitch_id, feature="remove_study"):
            pitch_service.remove_page_study(
                pitch_id=pitch_id,
                user_id=user_id,
                study_id=UUID(str(selected[-1]["study_id"])),
                rewrite=True,
                source="chat",
            )
    else:
        logger.warning("Need at least two selected studies for remove_study rewrite; skipping")

    with usage_scope(scenario_id=scenario_id, pitch_id=pitch_id, feature="regenerate_page"):
        pitch_service.regenerate_page(pitch_id=pitch_id, user_id=user_id, source="chat")


def load_scenario_rows(scenario_id: str) -> list[ModelUsage]:
    with get_sync_session() as session:
        rows = list(
            session.exec(
                select(ModelUsage)
                .where(ModelUsage.scenario_id == scenario_id)
                .order_by(ModelUsage.created_at)
            ).all()
        )
        for row in rows:
            session.expunge(row)
        return rows


def ingest_stats(deck_id: UUID) -> tuple[int, int]:
    with get_sync_session() as session:
        study_count = len(
            list(
                session.exec(
                    select(StudyVersion).where(StudyVersion.deck_import_id == deck_id)
                ).all()
            )
        )
        versions = list(
            session.exec(
                select(StudyVersion).where(StudyVersion.deck_import_id == deck_id)
            ).all()
        )
        slides: set[int] = set()
        for version in versions:
            for number in version.slide_numbers or []:
                slides.add(int(number))
        return len(slides), study_count


async def run_scenarios(*, output: Path) -> Path:
    configure_tracing()
    pptx = master_pptx_path()
    if not pptx.is_file():
        raise FileNotFoundError(f"Missing deck file: {pptx}")

    scenario_id = str(uuid.uuid4())
    logger.info("scenario_id=%s", scenario_id)

    from langgraph.checkpoint.memory import MemorySaver

    runtime.graph = compile_graph(MemorySaver())
    try:
        user_id = resolve_user_id()
        with usage_scope(scenario_id=scenario_id):
            deck_id = create_deck_and_import(user_id=user_id, path=pptx)
            slide_count, study_count = ingest_stats(deck_id)
            logger.info(
                "Ingested deck %s (%s slides, %s studies)",
                deck_id,
                slide_count,
                study_count,
            )
            await run_browse(user_id=user_id, scenario_id=scenario_id)
            pitch_id = await run_recommend_and_generate(
                user_id=user_id,
                scenario_id=scenario_id,
            )
            if pitch_service.has_page(pitch_id):
                await run_revise_tools(
                    pitch_id=pitch_id,
                    user_id=user_id,
                    scenario_id=scenario_id,
                )
            else:
                logger.warning("No pitch page after generate; skipping revise tools")
    finally:
        runtime.graph = None

    rows = load_scenario_rows(scenario_id)
    path = write_cost_workbook(
        path=output,
        rows=rows,
        slide_count=slide_count,
        study_count=study_count,
    )
    logger.info("Wrote %s (%s model_usage rows)", path, len(rows))
    return path


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = list(argv if argv is not None else sys.argv[1:])
    output = Path(args[0]) if args else DEFAULT_XLSX

    if not confirm_destructive_reset():
        print("Aborted. No data was deleted.")
        return 1

    clear_structure_cache()
    with Session(sync_engine) as session:
        clear_studies_and_related_pitches(session)

    asyncio.run(run_scenarios(output=output))
    print(f"Cost workbook written to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
