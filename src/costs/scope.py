"""Nested context for feature / pitch / deck / scenario on model_usage rows."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator
from uuid import UUID

_stack: ContextVar[tuple["UsageContext", ...]] = ContextVar("usage_scope_stack", default=())


@dataclass(frozen=True)
class UsageContext:
    feature: str | None = None
    pitch_id: UUID | None = None
    deck_id: UUID | None = None
    scenario_id: str | None = None


def current_usage() -> UsageContext:
    stack = _stack.get()
    if not stack:
        return UsageContext()
    return stack[-1]


@contextmanager
def usage_scope(
    *,
    feature: str | None = None,
    pitch_id: UUID | None = None,
    deck_id: UUID | None = None,
    scenario_id: str | None = None,
) -> Iterator[UsageContext]:
    """Push a scope. Unset fields inherit from the parent scope."""
    parent = current_usage()
    child = UsageContext(
        feature=feature if feature is not None else parent.feature,
        pitch_id=pitch_id if pitch_id is not None else parent.pitch_id,
        deck_id=deck_id if deck_id is not None else parent.deck_id,
        scenario_id=scenario_id if scenario_id is not None else parent.scenario_id,
    )
    token = _stack.set((*_stack.get(), child))
    try:
        yield child
    finally:
        _stack.reset(token)
