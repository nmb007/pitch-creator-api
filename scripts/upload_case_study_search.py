"""Upload case-study search labels to the LangSmith dataset ``case-study-search``.

Run manually from apps/api after the Master Case Studies deck is imported:

  uv run python -m scripts.upload_case_study_search

Resolves each labeled section+title to an active study id. Stops and prints
nearby titles when a headline does not match. Re-running replaces every
example on the dataset.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.resolve import DATASET_NAME, resolve_labels  # noqa: E402
from langsmith import Client  # noqa: E402
from src.config import configure_tracing, settings  # noqa: E402


def main() -> int:
    configure_tracing()
    if not settings.LANGSMITH_API_KEY.strip():
        print("LANGSMITH_API_KEY is empty. Set it in apps/api/.env", file=sys.stderr)
        return 1

    try:
        resolved = resolve_labels()
    except (LookupError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    client = Client()
    if client.has_dataset(dataset_name=DATASET_NAME):
        dataset = client.read_dataset(dataset_name=DATASET_NAME)
        for example in client.list_examples(dataset_id=dataset.id):
            client.delete_example(example.id)
        print(f"Cleared existing examples on dataset {DATASET_NAME!r}")
    else:
        dataset = client.create_dataset(
            dataset_name=DATASET_NAME,
            description="Search queries and the case studies that count as correct for each query.",
        )
        print(f"Created dataset {DATASET_NAME!r}")

    examples = [
        {
            "inputs": {"search_query": row["search_query"]},
            "outputs": {"relevant_studies": row["relevant_studies"]},
        }
        for row in resolved
    ]
    client.create_examples(dataset_id=dataset.id, examples=examples)

    print(f"Uploaded {len(examples)} examples to {DATASET_NAME!r}")
    for row in resolved:
        print(f"  {row['search_query']!r}: {len(row['relevant_studies'])} relevant studies")
    print(f"Dataset URL: {getattr(dataset, 'url', dataset.id)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
