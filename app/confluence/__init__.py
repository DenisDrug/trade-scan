"""Deterministic confluence scoring over caller-provided evidence."""

from app.confluence.engine import (
    ConfluenceConfig,
    ConfluenceContext,
    ConfluenceResult,
    Recommendation,
    evaluate_confluence,
)

__all__ = [
    "ConfluenceConfig",
    "ConfluenceContext",
    "ConfluenceResult",
    "Recommendation",
    "evaluate_confluence",
]
