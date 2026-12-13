"""Product directions (Free / Core / Code / Pro) — DISABLED FOR NOW.

Directions will be enabled once the evaluation is finished.
With these empty tables the gateway behaves as before: no new names,
no `X-SF-Replacement` header, legacy names unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Direction:
    id: str
    title: str
    primary: str
    replaces: tuple[str, ...]
    summary: str


DIRECTIONS: dict[str, Direction] = {}
LEGACY: dict[str, str] = {}
# Renamed catalog ids: the old name keeps working and resolves to the new row.
# Fable took the Claude naming scheme on 2026-12-02 (owner's call).
# Sonnet 4.5 has no source left since 2026-12-14: every Kiro account was suspended, Anthropic retired
# the model and the "maxai" route answers any name with one Google model. Its name answers on
# Sonnet 4.6, under Sonnet 4.6's own name and price (owner's call).
RENAMED: dict[str, str] = {"fable-5.1": "claude-fable-5-1", "fable-5.2": "claude-fable-5-2",
                           "claude-sonnet-4-5": "claude-sonnet-4-6"}


def current(model_id):
    """The current catalog id for a renamed one; anything else unchanged."""
    return RENAMED.get(model_id, model_id) if isinstance(model_id, str) else model_id


def resolve(model_id: str) -> tuple[str, str]:
    model_id = current(model_id)
    d = DIRECTIONS.get(model_id)
    return (d.primary, d.id) if d else (model_id, model_id)


def listed(enabled_ids: set[str]) -> list[str]:
    return [d.id for d in DIRECTIONS.values() if d.primary in enabled_ids]


def replacement(model_id: str) -> str | None:
    return LEGACY.get(model_id)
