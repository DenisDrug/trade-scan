import pytest

from app.confluence import ConfluenceConfig, ConfluenceContext, evaluate_confluence
from app.strategies.contracts import StrategySignal


def signal(
    *, strategy: str = "fibdiv", direction: str = "long", confidence: float = 0.8
) -> StrategySignal:
    return StrategySignal(
        strategy=strategy, direction=direction, entry=100, sl=90, tp=[130], confidence=confidence
    )  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("context", "reason"),
    [
        (ConfluenceContext(trend_bias="sell"), "fibdiv_bias_conflict"),
        (ConfluenceContext(rr=2.99), "rr_below_minimum"),
        (
            ConfluenceContext(news_risk="high", news_event_window=True),
            "high_news_risk_in_event_window",
        ),
    ],
)
def test_hard_filters_reject_before_scoring(context: ConfluenceContext, reason: str) -> None:
    result = evaluate_confluence(signal(), context)
    assert not result.accepted
    assert result.score == 0
    assert result.recommendation == "rejected"
    assert result.reasons == (reason,)


def test_neutral_and_missing_evidence_is_deterministic() -> None:
    assert evaluate_confluence(signal(), ConfluenceContext()) == evaluate_confluence(
        signal(), ConfluenceContext(trend_bias="neutral", news_risk=None)
    )


def test_rr_calculated_and_boundary_is_accepted() -> None:
    result = evaluate_confluence(signal(), ConfluenceContext())
    assert result.rr == 3.0
    assert result.accepted
    assert 0 <= result.score <= 1


def test_score_clamps_to_zero_and_one() -> None:
    high = evaluate_confluence(signal(confidence=1), ConfluenceContext())
    low = evaluate_confluence(
        signal(confidence=0), ConfluenceContext(young_asset=True, near_trendline=True)
    )
    assert high.score == 1
    assert low.score == 0


def test_custom_weights_are_applied_reproducibly() -> None:
    ctx = ConfluenceContext(
        strategy_weights={"fibdiv": 3},
        indicator_evidence={"rsi": 0.2},
        indicator_weights={"rsi": 1},
    )
    result = evaluate_confluence(signal(confidence=0.8), ctx)
    assert result.score == pytest.approx(0.65)
    assert result == evaluate_confluence(signal(confidence=0.8), ctx)


def test_penalties_and_contradictions_reduce_score() -> None:
    plain = evaluate_confluence(signal(), ConfluenceContext())
    penalized = evaluate_confluence(
        signal(),
        ConfluenceContext(
            young_asset=True,
            near_trendline=True,
            contradictions=("indicator_disagrees",),
        ),
    )
    assert penalized.score == pytest.approx(plain.score - 0.3)
    assert "contradiction:indicator_disagrees" in penalized.reasons


@pytest.mark.parametrize(("direction", "bias"), [("long", "sell"), ("short", "buy")])
def test_fibdiv_bias_filter_mirrors_direction(direction: str, bias: str) -> None:
    assert not evaluate_confluence(
        signal(direction=direction), ConfluenceContext(trend_bias=bias)  # type: ignore[arg-type]
    ).accepted


def test_bias_filter_is_specific_to_fibdiv() -> None:
    result = evaluate_confluence(
        signal(strategy="fib_reaction"), ConfluenceContext(trend_bias="sell")
    )
    assert result.accepted


def test_news_only_filters_high_risk_inside_event_window() -> None:
    result = evaluate_confluence(
        signal(), ConfluenceContext(news_risk="high", news_event_window=False)
    )
    assert result.accepted


def test_custom_penalty_overrides_default() -> None:
    result = evaluate_confluence(
        signal(), ConfluenceContext(contradictions=("x",), contradiction_penalty=0.25)
    )
    assert result.score == pytest.approx(0.55)


def test_custom_thresholds_control_recommendation() -> None:
    result = evaluate_confluence(
        signal(),
        ConfluenceContext(),
        ConfluenceConfig(caution_threshold=0.85, recommendation_threshold=0.9),
    )
    assert result.recommendation == "not_recommended"
