"""Strict dependency-free loader for the JSON-compatible YAML 1.2 subset."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.news.context import MacroEvent


def load_macro_events(path: str | Path) -> tuple[MacroEvent, ...]:
    try:
        value: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("macro calendar must be valid JSON-compatible YAML") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"events"}
        or not isinstance(value["events"], list)
    ):
        raise ValueError("macro calendar must contain only an events list")
    events: list[MacroEvent] = []
    seen: set[str] = set()
    for record in value["events"]:
        if not isinstance(record, dict) or set(record) != {
            "id",
            "name",
            "occurs_at",
            "source",
            "impact",
        }:
            raise ValueError("each macro event requires id, name, occurs_at, source, and impact")
        ident, name, raw_time, source, impact = (
            record[k] for k in ("id", "name", "occurs_at", "source", "impact")
        )
        if not all(isinstance(x, str) and x.strip() for x in (ident, name, raw_time, source)):
            raise ValueError("macro event text fields must be non-empty strings")
        if impact not in {"low", "medium", "high"}:
            raise ValueError("macro event impact must be low, medium, or high")
        if ident in seen:
            raise ValueError("macro event ids must be unique")
        try:
            occurs = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("macro event timestamp must be ISO-8601") from exc
        if occurs.tzinfo is None or occurs.utcoffset() is None:
            raise ValueError("macro event timestamp must include a timezone")
        seen.add(ident)
        events.append(MacroEvent(ident, name, occurs, source, impact))
    return tuple(events)
