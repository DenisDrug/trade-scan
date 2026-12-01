"""Pure aggregation for caller-supplied news and macro context; no providers live here."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.confluence import ConfluenceContext

NewsRisk = Literal["low", "medium", "high"]
NewsBias = Literal["buy", "sell", "neutral"]
Impact = Literal["low", "medium", "high"]
Freshness = Literal["fresh", "stale", "unknown"]


@dataclass(frozen=True)
class NewsItem:
    id: str
    title: str
    occurred_at: datetime
    source: str
    impact: Impact | None
    bias: NewsBias | None = None
    url: str | None = None
    provenance: str | None = None
    sentiment_provenance: str | None = None
    score: float | None = None
    summary: str | None = None


@dataclass(frozen=True)
class MacroEvent:
    id: str
    name: str
    occurs_at: datetime
    source: str
    impact: Impact


@dataclass(frozen=True)
class NewsContext:
    news_risk: NewsRisk | None
    news_bias: NewsBias | None
    macro_event_window: bool | None
    freshness: Freshness
    events: tuple[NewsItem, ...]
    macro_events: tuple[MacroEvent, ...]
    news_score: float | None = None
    sentiment_provenance: tuple[str, ...] = ()
    source_provenance: tuple[str, ...] = ()


@dataclass(frozen=True)
class NewsContextConfig:
    freshness: timedelta = timedelta(hours=6)
    macro_before: timedelta = timedelta(minutes=30)
    macro_after: timedelta = timedelta(minutes=30)
    source_weights: dict[str, float] | None = None
    medium_risk_threshold: float = 1.5
    high_risk_threshold: float = 2.5


_IMPACT_SCORE: dict[Impact, float] = {"low": 1.0, "medium": 2.0, "high": 3.0}


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("event timestamps and now must be timezone-aware")
    return value.astimezone(UTC)


def aggregate_news_context(
    news: tuple[NewsItem, ...] | list[NewsItem],
    macro: tuple[MacroEvent, ...] | list[MacroEvent],
    *,
    now: datetime,
    config: NewsContextConfig = NewsContextConfig(),
) -> NewsContext:
    """Aggregate supplied events. Missing or stale news stays unknown (None)."""
    current = _aware(now)
    if (
        config.freshness < timedelta(0)
        or config.macro_before < timedelta(0)
        or config.macro_after < timedelta(0)
    ):
        raise ValueError("time windows must be non-negative")

    fresh_news = tuple(
        item
        for item in news
        if timedelta(0) <= current - _aware(item.occurred_at) <= config.freshness
    )
    ordered_news = tuple(
        sorted(fresh_news, key=lambda item: (_aware(item.occurred_at), item.source, item.id))
    )
    ordered_macro = tuple(
        sorted(macro, key=lambda item: (_aware(item.occurs_at), item.source, item.id))
    )

    if ordered_news:
        weights = config.source_weights or {}
        scored = tuple(item for item in ordered_news if item.score is not None)
        score_weight = sum(max(0.0, weights.get(item.source, 1.0)) for item in scored)
        news_score = (
            sum(
                item.score * max(0.0, weights.get(item.source, 1.0))
                for item in scored
                if item.score is not None
            )
            / score_weight
            if score_weight
            else None
        )
        sentiment_provenance = tuple(
            sorted(
                {
                    item.sentiment_provenance
                    for item in scored
                    if item.sentiment_provenance is not None
                }
            )
        )
        source_provenance = tuple(
            sorted({item.provenance for item in ordered_news if item.provenance})
        )
        known_impact = tuple(item for item in ordered_news if item.impact is not None)
        weighted_impact = sum(
            _IMPACT_SCORE[item.impact] * max(0.0, weights.get(item.source, 1.0))
            for item in known_impact
            if item.impact is not None
        )
        weight_total = sum(max(0.0, weights.get(item.source, 1.0)) for item in known_impact)
        average_impact = weighted_impact / weight_total if weight_total else 0.0
        risk: NewsRisk | None = (
            "high"
            if average_impact >= config.high_risk_threshold
            else "medium"
            if average_impact >= config.medium_risk_threshold
            else "low"
            if weight_total
            else None
        )
        bias_sides: tuple[NewsBias, ...] = ("buy", "sell")
        bias_scores = {
            side: sum(
                max(0.0, weights.get(item.source, 1.0))
                for item in ordered_news
                if item.bias == side
            )
            for side in bias_sides
        }
        bias: NewsBias | None = None
        known_biases = {item.bias for item in ordered_news if item.bias is not None}
        if known_biases:
            directional = [side for side in bias_sides if bias_scores[side] > 0]
            if not directional:
                bias = "neutral"
            else:
                highest = max(bias_scores[side] for side in directional)
                winners = [side for side in directional if bias_scores[side] == highest]
                bias = winners[0] if len(winners) == 1 else "neutral"
    else:
        risk, bias, news_score, sentiment_provenance, source_provenance = None, None, None, (), ()

    in_window = any(
        _aware(event.occurs_at) - config.macro_before
        <= current
        <= _aware(event.occurs_at) + config.macro_after
        for event in ordered_macro
    )
    return NewsContext(
        news_risk=risk,
        news_bias=bias,
        macro_event_window=in_window if ordered_macro else None,
        freshness="fresh" if ordered_news else "stale" if news else "unknown",
        events=ordered_news,
        macro_events=ordered_macro,
        news_score=news_score,
        sentiment_provenance=sentiment_provenance,
        source_provenance=source_provenance,
    )


def to_confluence_context(
    context: NewsContext, *, base: ConfluenceContext | None = None
) -> ConfluenceContext:
    """Overlay known news evidence onto confluence inputs; unknown risk remains absent."""
    original = base or ConfluenceContext()
    return ConfluenceContext(
        strategy_weights=original.strategy_weights,
        indicator_evidence=original.indicator_evidence,
        indicator_weights=original.indicator_weights,
        trend_bias=original.trend_bias,
        news_risk=context.news_risk,
        news_bias=context.news_bias,
        news_score=context.news_score,
        news_provenance=context.source_provenance,
        news_sentiment_provenance=context.sentiment_provenance,
        news_event_window=context.macro_event_window is True,
        young_asset=original.young_asset,
        near_trendline=original.near_trendline,
        contradictions=original.contradictions,
        contradiction_penalty=original.contradiction_penalty,
        rr=original.rr,
    )
