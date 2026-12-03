"""LLM expansion of short case-study search queries for vector/keyword recall."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from src.config import settings
from src.costs.scope import usage_scope
from src.llm import complete_json, model_name_for, provider_for
from src.tracing import span

logger = logging.getLogger(__name__)

_MIN_EXPANDED_TERMS = 3
_MAX_EXPANDED_TERMS = 6
# Longer queries are already specific; expanding them crowds the candidate pool.
_MAX_QUERY_WORDS_TO_EXPAND = 2
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#_-]*")

EXPAND_SYSTEM_PROMPT = """\
You expand a short search query for Arbisoft / Edly case-study retrieval.

Given the user's search_query, return an expanded_query: a single line of \
4 to 6 space-separated search terms.

Rules:
- Repeat every word from the user's search_query.
- Add only close synonyms of those words (healthcare → medical health clinical).
- Do not add new sub-topics, industries, products, or features the user did not say \
(do not turn marketplace into payment, vendor, or order management).
- No full sentences. No company names. No explanations.
- Reply with JSON only: {"expanded_query":"<terms>"}.
"""

EXPAND_JSON_SCHEMA: dict[str, Any] = {
    "title": "ExpandedSearchQuery",
    "type": "object",
    "properties": {
        "expanded_query": {"type": "string"},
    },
    "required": ["expanded_query"],
    "additionalProperties": False,
}


def expand_search_query(query: str) -> str:
    """Return an LLM-expanded query for recall, or the original on failure."""
    original = query.strip()
    with span(
        "expand_search_query",
        inputs={"search_query": original},
    ) as outputs:
        if not original:
            outputs["outcome"] = "skipped"
            outputs["expanded_query"] = original
            return original
        if len(_WORD.findall(original)) > _MAX_QUERY_WORDS_TO_EXPAND:
            outputs["outcome"] = "skipped"
            outputs["expanded_query"] = original
            return original
        try:
            payload, from_cache = _cached_complete(original)
            expanded = normalize_expanded_query(payload.get("expanded_query", ""), original)
            if expanded is None:
                logger.warning("Query expand rejected model output; using original %r", original)
                outputs["outcome"] = "fallback"
                outputs["expanded_query"] = original
                return original
            if expanded != original:
                logger.info("Query expand: %r -> %r", original, expanded)
            outputs["outcome"] = "cache" if from_cache else "expanded"
            outputs["expanded_query"] = expanded
            return expanded
        except Exception:
            logger.exception("Query expand failed for %r; using original", original)
            outputs["outcome"] = "fallback"
            outputs["expanded_query"] = original
            return original


def normalize_expanded_query(raw: object, original: str) -> str | None:
    """Accept a model expansion or return None when it is unusable."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    # First line only; models sometimes add commentary.
    text = text.splitlines()[0].strip().strip("\"'`")
    words = _WORD.findall(text)
    if len(words) < _MIN_EXPANDED_TERMS:
        return None
    if len(words) > _MAX_EXPANDED_TERMS:
        words = words[:_MAX_EXPANDED_TERMS]
    expanded = " ".join(words)
    # Every original word must survive so the expansion stays on the user's topic.
    original_words = {word.lower() for word in _WORD.findall(original)}
    expanded_words = {word.lower() for word in words}
    if original_words and not original_words.issubset(expanded_words):
        return None
    return expanded


def _cached_complete(user_query: str) -> tuple[dict[str, Any], bool]:
    cache_path = _cache_path_for(user_query)
    if cache_path.exists():
        logger.info("Query expand: cache hit (%s…)", cache_path.stem[:12])
        return json.loads(cache_path.read_text()), True

    with usage_scope(feature="expand_query"):
        payload = complete_json(
            system=EXPAND_SYSTEM_PROMPT,
            user=f"search_query: {user_query}",
            schema=EXPAND_JSON_SCHEMA,
            role="structure",
            tags=["query_expand"],
            metadata={"search_query": user_query},
            run_name="expand_search_query",
        )
    if not isinstance(payload, dict):
        raise ValueError("Query expand JSON must be an object")
    cache_path.write_text(json.dumps(payload))
    logger.info("Query expand: cached (%s…)", cache_path.stem[:12])
    return payload, False


def _cache_path_for(user_query: str) -> Path:
    provider = provider_for("structure")
    model = model_name_for("structure")
    reasoning = settings.STRUCTURE_LLM_REASONING_EFFORT.strip()
    max_tokens = settings.STRUCTURE_LLM_MAX_TOKENS
    schema_key = hashlib.sha256(
        json.dumps(EXPAND_JSON_SCHEMA, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    cache_key = hashlib.sha256(
        f"{provider}\n{model}\n{reasoning}\n{max_tokens}\n"
        f"json_schema_strict\n{schema_key}\n{EXPAND_SYSTEM_PROMPT}\n{user_query}".encode()
    ).hexdigest()
    root = Path.home() / ".cache" / "pitch-query-expand"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{cache_key}.json"
