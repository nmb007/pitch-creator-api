"""Build the feature cost Excel workbook from model_usage rows."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

from openpyxl import Workbook

from src.config import settings
from src.costs.prices import TOKEN_PRICES


def write_cost_workbook(
    *,
    path: Path,
    rows: Sequence[Any],
    slide_count: int | None = None,
    study_count: int | None = None,
) -> Path:
    """Write Summary, Calls, and Rates sheets. ``rows`` are ModelUsage-like objects."""
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    _write_summary(book.active, rows, slide_count=slide_count, study_count=study_count)
    _write_calls(book.create_sheet("Calls"), rows)
    _write_rates(book.create_sheet("Rates"))
    book.save(path)
    return path


def _write_summary(
    sheet,  # noqa: ANN001
    rows: Sequence[Any],
    *,
    slide_count: int | None,
    study_count: int | None,
) -> None:
    sheet.title = "Summary"
    headers = [
        "feature",
        "call_count",
        "prompt_tokens",
        "completion_tokens",
        "duration_seconds",
        "cost_usd",
        "slide_count",
        "study_count",
        "notes",
    ]
    sheet.append(headers)
    by_feature: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        by_feature[row.feature or ""].append(row)

    # Prefer a stable order for the features we care about; append any others.
    preferred = [
        "deck_ingest",
        "outline",
        "client_name",
        "embed",
        "browse_studies",
        "recommend_pitch_studies",
        "pitch_generate",
        "update_body",
        "add_study",
        "remove_study",
        "regenerate_page",
        "pitch_policy_gate",
        "pitch_agent",
        "pitch_revise_agent",
        "draft_reason",
    ]
    seen: set[str] = set()
    ordered = [name for name in preferred if name in by_feature]
    for name in ordered:
        seen.add(name)
    for name in sorted(by_feature):
        if name not in seen:
            ordered.append(name)

    for feature in ordered:
        group = by_feature[feature]
        prompt = sum(int(item.prompt_tokens or 0) for item in group)
        completion = sum(int(item.completion_tokens or 0) for item in group)
        duration_ms = sum(int(item.duration_ms or 0) for item in group)
        costs = [item.cost_usd for item in group if item.cost_usd is not None]
        cost = sum(costs) if costs else None
        notes = ""
        slides = ""
        studies = ""
        if feature == "deck_ingest":
            slides = slide_count if slide_count is not None else ""
            studies = study_count if study_count is not None else ""
            if slide_count and study_count:
                notes = (
                    f"outline batches ≈ ceil(slides/{settings.STRUCTURE_BATCH_SLIDES}); "
                    f"client_name × studies; one embed batch"
                )
        sheet.append(
            [
                feature,
                len(group),
                prompt,
                completion,
                round(duration_ms / 1000.0, 3),
                cost,
                slides,
                studies,
                notes,
            ]
        )

    # Combined revise total for model-calling revise tools.
    revise_features = ("update_body", "add_study", "remove_study", "regenerate_page")
    revise_rows = [row for name in revise_features for row in by_feature.get(name, [])]
    if revise_rows:
        costs = [item.cost_usd for item in revise_rows if item.cost_usd is not None]
        sheet.append(
            [
                "revise_tools_total",
                len(revise_rows),
                sum(int(item.prompt_tokens or 0) for item in revise_rows),
                sum(int(item.completion_tokens or 0) for item in revise_rows),
                round(sum(int(item.duration_ms or 0) for item in revise_rows) / 1000.0, 3),
                sum(costs) if costs else None,
                "",
                "",
                "Sum of update_body, add_study, remove_study, regenerate_page",
            ]
        )


def _write_calls(sheet, rows: Sequence[Any]) -> None:  # noqa: ANN001
    sheet.append(
        [
            "feature",
            "call_name",
            "provider",
            "model",
            "prompt_tokens",
            "completion_tokens",
            "duration_ms",
            "cost_usd",
            "cost_basis",
            "pitch_id",
            "deck_id",
            "created_at",
        ]
    )
    for row in rows:
        sheet.append(
            [
                row.feature,
                row.call_name,
                row.provider,
                row.model,
                row.prompt_tokens,
                row.completion_tokens,
                row.duration_ms,
                row.cost_usd,
                row.cost_basis,
                str(row.pitch_id) if row.pitch_id else "",
                str(row.deck_id) if row.deck_id else "",
                row.created_at.isoformat() if row.created_at else "",
            ]
        )


def _write_rates(sheet) -> None:  # noqa: ANN001
    sheet.append(
        [
            "model",
            "input_usd_per_1m",
            "output_usd_per_1m",
            "machine_hourly_usd",
            "as_of",
            "source",
        ]
    )
    hourly = settings.MACHINE_HOURLY_USD
    for price in TOKEN_PRICES.values():
        sheet.append(
            [
                price.model,
                price.input_per_1m_usd,
                price.output_per_1m_usd,
                hourly if hourly is not None else "",
                price.as_of,
                price.source,
            ]
        )
    if not TOKEN_PRICES:
        sheet.append(["", "", "", hourly if hourly is not None else "", "", ""])
