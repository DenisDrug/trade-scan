from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class StrategySignal:
    strategy: str
    direction: Literal["long", "short", "none"]
    entry: float | None
    sl: float | None
    tp: list[float] = field(default_factory=list)
    confidence: float = 0.0
    reasons: list[str] = field(default_factory=list)
    invalidation: str | None = None
    timeframe: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
