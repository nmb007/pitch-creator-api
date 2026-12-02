"""Build a shareable feature cost Excel workbook from model_usage rows."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from src.config import settings
from src.costs.prices import (
    GROQ_GPT_OSS_120B_INPUT_PER_1M_USD,
    GROQ_GPT_OSS_120B_OUTPUT_PER_1M_USD,
    GROQ_PRICE_AS_OF,
    GROQ_PRICE_SOURCE,
    TOKEN_PRICES,
)

_INGEST_FEATURES = ("outline", "client_name", "embed", "deck_ingest")
_REVISE_TOOL_FEATURES = ("update_body", "add_study", "remove_study", "regenerate_page")
_RECOMMEND_FEATURES = ("recommend_pitch_studies", "draft_reason", "pitch_generate")


def write_cost_workbook(
    *,
    path: Path,
    rows: Sequence[Any],
    slide_count: int | None = None,
    study_count: int | None = None,
    case_studies_note: int | None = 150,
) -> Path:
    """Write Cost Summary, Assumptions, and Call Detail sheets."""
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    _write_cost_summary(
        book.active,
        rows,
        slide_count=slide_count,
        study_count=study_count,
        case_studies_note=case_studies_note,
    )
    _write_assumptions(
        book.create_sheet("Assumptions"),
        slide_count=slide_count,
        study_count=study_count,
        case_studies_note=case_studies_note,
    )
    _write_calls(book.create_sheet("Call Detail"), rows)
    book.save(path)
    return path


def _cost_of(rows: Sequence[Any]) -> float:
    return float(sum(float(item.cost_usd) for item in rows if item.cost_usd is not None))


def _by_feature(rows: Sequence[Any]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        grouped[row.feature or ""].append(row)
    return grouped


def _rows_for_features(by_feature: dict[str, list[Any]], names: Sequence[str]) -> list[Any]:
    return [row for name in names for row in by_feature.get(name, [])]


def _pitch_ids(rows: Sequence[Any]) -> list[Any]:
    seen: list[Any] = []
    for row in rows:
        if row.pitch_id is None:
            continue
        if row.pitch_id not in seen:
            seen.append(row.pitch_id)
    return seen


def _aggregate_lines(rows: Sequence[Any]) -> list[tuple[str, float, str]]:
    """Return shareable cost lines: (label, usd, notes)."""
    by_feature = _by_feature(rows)
    ingest_rows = _rows_for_features(by_feature, _INGEST_FEATURES)
    ingest_cost = _cost_of(ingest_rows)

    # Prefer a pitch that only browsed (has browse_studies, no recommend/generate).
    browse_pitch = None
    recommend_pitch = None
    for pitch_id in _pitch_ids(rows):
        features = {row.feature for row in rows if row.pitch_id == pitch_id}
        if "browse_studies" in features and "recommend_pitch_studies" not in features:
            browse_pitch = pitch_id
        if "recommend_pitch_studies" in features or "pitch_generate" in features:
            recommend_pitch = pitch_id

    browse_features = {"browse_studies", "pitch_policy_gate", "pitch_agent"}
    if browse_pitch is not None:
        browse_rows = [
            row
            for row in rows
            if row.pitch_id == browse_pitch and row.feature in browse_features
        ]
        browse_note = "Full turn: policy gate + agent + browse_studies (embed + rerank)"
    else:
        browse_rows = by_feature.get("browse_studies", [])
        browse_note = "Tool-only costs (browse_studies feature)"
    browse_cost = _cost_of(browse_rows)

    if recommend_pitch is not None:
        # Include recommend/generate/draft/agent; only the first policy gate
        # (later gates usually belong to revise turns).
        policy = [
            row
            for row in rows
            if row.pitch_id == recommend_pitch and row.feature == "pitch_policy_gate"
        ]
        policy = sorted(policy, key=lambda r: r.created_at)[:1] if policy else []
        recommend_rows = [
            row
            for row in rows
            if row.pitch_id == recommend_pitch
            and row.feature in {"pitch_agent", *_RECOMMEND_FEATURES}
        ] + policy
        recommend_note = (
            "Recommend turn (1× policy + agent + retrieval/rerank + reason drafts) "
            "+ one pitch_generate"
        )
    else:
        recommend_rows = _rows_for_features(by_feature, _RECOMMEND_FEATURES)
        recommend_note = "recommend_pitch_studies + draft_reason + pitch_generate"
    recommend_cost = _cost_of(recommend_rows)

    revise_lines: list[tuple[str, float, str]] = []
    revise_total = 0.0
    for name in _REVISE_TOOL_FEATURES:
        tool_rows = by_feature.get(name, [])
        if not tool_rows:
            continue
        cost = _cost_of(tool_rows)
        revise_total += cost
        revise_lines.append(
            (
                f"  • {name} (one call)",
                cost,
                "Model call(s) for this revise tool only",
            )
        )

    lines: list[tuple[str, float, str]] = [
        (
            "Ingestion of PPTX file",
            ingest_cost,
            "Outline labeling + client-name extraction + local embeddings",
        ),
        ("browse_studies call", browse_cost, browse_note),
        ("recommend + pitch creation", recommend_cost, recommend_note),
    ]
    if revise_lines:
        lines.append(
            (
                "Revise tools (one call each)",
                revise_total,
                "Sum of one update_body / add_study / remove_study / regenerate_page when present",
            )
        )
        lines.extend(revise_lines)
    return lines


def _write_cost_summary(
    sheet,  # noqa: ANN001
    rows: Sequence[Any],
    *,
    slide_count: int | None,
    study_count: int | None,
    case_studies_note: int | None,
) -> None:
    sheet.title = "Cost Summary"
    title_font = Font(bold=True, size=14)
    header_font = Font(bold=True)
    money = '"$"#,##0.000000'

    sheet["A1"] = "Pitch Creator — model cost estimate"
    sheet["A1"].font = title_font
    sheet.merge_cells("A1:C1")

    corpus = case_studies_note if case_studies_note is not None else study_count
    sheet["A3"] = (
        "Purpose: share current measured model costs under the conditions and pricing "
        "assumptions listed on the Assumptions sheet."
    )
    sheet.merge_cells("A3:C3")
    sheet["A3"].alignment = Alignment(wrap_text=True)
    sheet.row_dimensions[3].height = 35

    if corpus is not None:
        measured = ""
        if study_count is not None:
            measured = f" (this run measured {study_count} active studies"
            if slide_count is not None:
                measured += f", {slide_count} slides"
            measured += ")"
        elif slide_count is not None:
            measured = f" ({slide_count} slides measured)"
        sheet["A4"] = f"This data is accumulated on {corpus} case studies{measured}."
        sheet.merge_cells("A4:C4")
        sheet["A4"].alignment = Alignment(wrap_text=True)

    sheet["A6"] = "Cost area"
    sheet["B6"] = "USD"
    sheet["C6"] = "What is included"
    for cell in ("A6", "B6", "C6"):
        sheet[cell].font = header_font

    lines = _aggregate_lines(rows)
    row_idx = 7
    total = 0.0
    for label, cost, note in lines:
        sheet.cell(row_idx, 1, label)
        cell = sheet.cell(row_idx, 2, cost)
        cell.number_format = money
        sheet.cell(row_idx, 3, note)
        # Sub-lines under revise are indented; only top-level revise total + other
        # top lines count once toward grand total.
        if not label.startswith("  •"):
            total += cost
        row_idx += 1

    row_idx += 1
    sheet.cell(row_idx, 1, "Total").font = header_font
    total_cell = sheet.cell(row_idx, 2, total)
    total_cell.font = header_font
    total_cell.number_format = money
    sheet.cell(row_idx, 3, "Sum of the cost areas above (revise sub-lines are already in the revise total)")

    sheet.column_dimensions["A"].width = 36
    sheet.column_dimensions["B"].width = 14
    sheet.column_dimensions["C"].width = 72


def _write_assumptions(
    sheet,  # noqa: ANN001
    *,
    slide_count: int | None,
    study_count: int | None,
    case_studies_note: int | None,
) -> None:
    sheet["A1"] = "Assumptions and facts used for this sheet"
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.merge_cells("A1:B1")

    hourly = settings.MACHINE_HOURLY_USD
    lines = [
        ("Corpus size (stated for sharing)", f"{case_studies_note} case studies"),
        (
            "Measured corpus in this export",
            (
                f"{study_count} studies"
                + (f", {slide_count} slides" if slide_count is not None else "")
                if study_count is not None
                else "not provided"
            ),
        ),
        (
            "External chat / structure model",
            "Groq openai/gpt-oss-120b (structure calls may go via LiteLLM as groq/openai/gpt-oss-120b)",
        ),
        (
            "Groq input price",
            f"${GROQ_GPT_OSS_120B_INPUT_PER_1M_USD} per 1M input tokens (as of {GROQ_PRICE_AS_OF})",
        ),
        (
            "Groq output price",
            f"${GROQ_GPT_OSS_120B_OUTPUT_PER_1M_USD} per 1M output tokens (as of {GROQ_PRICE_AS_OF})",
        ),
        ("Groq price source", GROQ_PRICE_SOURCE),
        (
            "Local models",
            f"{settings.EMBEDDING_MODEL} (embeddings) and {settings.RERANK_MODEL} (rerank)",
        ),
        (
            "Local machine rate",
            (
                f"${hourly} per hour of wall-clock time "
                f"(cost = duration_seconds × {hourly} / 3600). "
                "Chosen for a small cloud CPU box."
                if hourly is not None
                else "MACHINE_HOURLY_USD unset — local CPU dollars left blank"
            ),
        ),
        (
            "What is priced",
            "Only model calls (API tokens or local embed/rerank/optional GGUF CPU time). "
            "PPTX parse and database work are excluded.",
        ),
        (
            "How browse is measured",
            "One full browse turn: policy gate + agent + browse_studies tool.",
        ),
        (
            "How recommend + pitch is measured",
            "Recommend retrieval/rerank, per-study reason drafts, search agent, "
            "one policy gate, and one pitch_generate.",
        ),
        (
            "How revise is measured",
            "One invocation each of the revise tools that call a model "
            "(update_body, add_study with rewrite, remove_study with rewrite, "
            "regenerate_page when present).",
        ),
    ]
    sheet["A3"] = "Item"
    sheet["B3"] = "Value"
    sheet["A3"].font = Font(bold=True)
    sheet["B3"].font = Font(bold=True)
    for index, (item, value) in enumerate(lines, start=4):
        sheet.cell(index, 1, item)
        sheet.cell(index, 2, value)
        sheet.cell(index, 2).alignment = Alignment(wrap_text=True)
    sheet.column_dimensions["A"].width = 34
    sheet.column_dimensions["B"].width = 90

    # Keep rate table rows for traceability.
    start = 4 + len(lines) + 2
    sheet.cell(start, 1, "Token price table entries").font = Font(bold=True)
    sheet.cell(start + 1, 1, "model")
    sheet.cell(start + 1, 2, "input_usd_per_1m")
    sheet.cell(start + 1, 3, "output_usd_per_1m")
    for offset, price in enumerate(TOKEN_PRICES.values(), start=start + 2):
        sheet.cell(offset, 1, price.model)
        sheet.cell(offset, 2, price.input_per_1m_usd)
        sheet.cell(offset, 3, price.output_per_1m_usd)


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
