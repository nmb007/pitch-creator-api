"""Grade case-study search precision on the LangSmith dataset ``case-study-search``.

Run manually from apps/api after uploading labels:

  uv run python -m scripts.grade_case_study_search

Calls ``_retrieve`` for each labeled query, scores precision as matches divided
by the number of studies returned (0 when nothing is returned), and writes a
new LangSmith experiment. Precision is stored as a 0-1 fraction so LangSmith
shows it as a percentage.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.resolve import DATASET_NAME  # noqa: E402
from langsmith import Client  # noqa: E402
from src.config import configure_tracing, settings  # noqa: E402
from src.pitches.tools import _retrieve  # noqa: E402


def target(inputs: dict[str, Any]) -> dict[str, Any]:
    """Run the same retrieval path browse and recommend use."""
    query = str(inputs["search_query"]).strip()
    shortlist = _retrieve(query)
    return {
        "study_ids": [item["study_id"] for item in shortlist],
        "studies": [
            {
                "study_id": item["study_id"],
                "title": item["title"],
                "category": item["category"],
            }
            for item in shortlist
        ],
    }


def precision_evaluator(
    outputs: dict[str, Any],
    reference_outputs: dict[str, Any],
) -> list[dict[str, Any]]:
    """Precision = matches / studies returned. Empty result is 0."""
    returned = [str(study_id) for study_id in outputs.get("study_ids") or []]
    relevant = {
        str(item["study_id"])
        for item in (reference_outputs.get("relevant_studies") or [])
        if item.get("study_id")
    }
    count = len(returned)
    if count == 0:
        precision = 0.0
    else:
        matches = sum(1 for study_id in returned if study_id in relevant)
        precision = matches / count
    return [
        {"key": "precision", "score": precision},
        {"key": "returned_count", "score": count},
    ]


def main() -> int:
    configure_tracing()
    if not settings.LANGSMITH_API_KEY.strip():
        print("LANGSMITH_API_KEY is empty. Set it in apps/api/.env", file=sys.stderr)
        return 1

    client = Client()
    if not client.has_dataset(dataset_name=DATASET_NAME):
        print(
            f"Dataset {DATASET_NAME!r} not found. "
            "Run: uv run python -m scripts.upload_case_study_search",
            file=sys.stderr,
        )
        return 1

    print(f"Grading dataset {DATASET_NAME!r}…")
    results = client.evaluate(
        target,
        data=DATASET_NAME,
        evaluators=[precision_evaluator],
        experiment_prefix="case-study-search-precision",
        max_concurrency=1,
    )
    print(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
