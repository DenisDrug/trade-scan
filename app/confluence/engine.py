"""Pure confluence evaluation; this module performs no provider or network calls."""

from dataclasses import dataclass, field
from typing import Literal

from app.strategies.contracts import StrategySignal

Bias = Literal["buy", "sell", "neutral"]
NewsRisk = Literal["low", "medium", "high"]
Recommendation = Literal["recommended", "caution", "not_recommended", "rejected"]


@dataclass(frozen=True)
class ConfluenceContext:
    """Evidence already computed by the caller; unknown evidence stays absent."""

    strategy_weights: dict[str, float] = field(default_factory=dict)
    indicator_evidence: dict[str, float] = field(default_factory=dict)
    indicator_weights: dict[str, float] = field(default_factory=dict)
    trend_bias: Bias | None = None
    news_risk: NewsRisk | None = None
    news_bias: Bias | None = None
    news_score: float | None = None
    news_provenance: tuple[str, ...] = ()
    news_sentiment_provenance: tuple[str, ...] = ()
    news_event_window: bool = False
    young_asset: bool = False
    near_trendline: bool = False
    contradictions: tuple[str, ...] = ()
    contradiction_penalty: float | None = None
    rr: float | None = None


@dataclass(frozen=True)
class ConfluenceConfig:
    min_rr: float = 3.0
    young_asset_penalty: float = 0.10
    near_trendline_penalty: float = 0.10
    contradiction_penalty: float = 0.10
    caution_threshold: float = 0.5
    recommendation_threshold: float = 0.7
    hard_filter_fibdiv_bias: bool = True
    hard_filter_rr: bool = True
    hard_filter_news: bool = True


@dataclass(frozen=True)
class ConfluenceResult:
    score: float
    reasons: tuple[str, ...]
    recommendation: Recommendation
    accepted: bool
    rr: float | None


def _calculated_rr(signal: StrategySignal) -> float | None:
    if signal.entry is None or signal.sl is None or not signal.tp:
        return None
    risk = abs(signal.entry - signal.sl)
    if risk == 0:
        return None
    reward = (
        signal.tp[-1] - signal.entry
        if signal.direction == "long"
        else signal.entry - signal.tp[-1]
    )
    return reward / risk


def evaluate_confluence(
    signal: StrategySignal,
    context: ConfluenceContext,
    config: ConfluenceConfig = ConfluenceConfig(),
) -> ConfluenceResult:
    """Score a signal from explicit evidence and apply hard filters first."""
    rr = context.rr if context.rr is not None else _calculated_rr(signal)
    reasons: list[str] = []

    if (
        config.hard_filter_fibdiv_bias
        and signal.strategy == "fibdiv"
        and context.trend_bias in {"buy", "sell"}
        and ((signal.direction == "long" and context.trend_bias == "sell")
             or (signal.direction == "short" and context.trend_bias == "buy"))
    ):
        reasons.append("fibdiv_bias_conflict")
    if config.hard_filter_rr and rr is not None and rr < config.min_rr:
        reasons.append("rr_below_minimum")
    if config.hard_filter_news and context.news_risk == "high" and context.news_event_window:
        reasons.append("high_news_risk_in_event_window")
    if reasons:
        return ConfluenceResult(0.0, tuple(reasons), "rejected", False, rr)

    strategy_weight = context.strategy_weights.get(signal.strategy, 1.0)
    weighted_sum = signal.confidence * strategy_weight
    weight_sum = strategy_weight
    for name, value in sorted(context.indicator_evidence.items()):
        weight = context.indicator_weights.get(name, 1.0)
        weighted_sum += value * weight
        weight_sum += weight
    score = weighted_sum / weight_sum if weight_sum > 0 else 0.0

    penalty = 0.0
    if context.young_asset:
        penalty += config.young_asset_penalty
        reasons.append("young_asset_penalty")
    if context.near_trendline:
        penalty += config.near_trendline_penalty
        reasons.append("near_trendline_penalty")
    if context.contradictions:
        penalty += (
            config.contradiction_penalty
            if context.contradiction_penalty is None
            else context.contradiction_penalty
        )
        reasons.extend(f"contradiction:{item}" for item in context.contradictions)
    score = min(1.0, max(0.0, score - penalty))
    if not reasons:
        reasons.append("evidence_scored")

    recommendation: Recommendation
    if score >= config.recommendation_threshold:
        recommendation = "recommended"
    elif score >= config.caution_threshold:
        recommendation = "caution"
    else:
        recommendation = "not_recommended"
    return ConfluenceResult(score, tuple(reasons), recommendation, True, rr)
