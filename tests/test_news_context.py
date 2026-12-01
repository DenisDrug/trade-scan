from datetime import UTC, datetime, timedelta

import pytest

from app.confluence import evaluate_confluence
from app.news import (
    MacroEvent,
    NewsContextConfig,
    NewsItem,
    aggregate_news_context,
    to_confluence_context,
)
from app.strategies.contracts import StrategySignal

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def item(
    id: str,
    *,
    age: timedelta = timedelta(minutes=1),
    impact: str = "medium",
    source: str = "wire",
    bias: str | None = None,
) -> NewsItem:
    return NewsItem(id, id, NOW - age, source, impact, bias)  # type: ignore[arg-type]


def macro(*, delta: timedelta = timedelta(0)) -> MacroEvent:
    return MacroEvent("cpi", "CPI", NOW + delta, "calendar", "high")


@pytest.mark.parametrize(
    "delta",
    [
        timedelta(minutes=31),
        timedelta(minutes=30),
        timedelta(0),
        timedelta(minutes=-30),
        timedelta(minutes=-31),
    ],
)
def test_macro_window_includes_boundaries_and_excludes_outside(delta: timedelta) -> None:
    ctx = aggregate_news_context([], [macro(delta=delta)], now=NOW)
    assert ctx.macro_event_window is (abs(delta) <= timedelta(minutes=30))


def test_news_freshness_boundary_and_old_input_unknown() -> None:
    boundary = item("boundary", age=timedelta(hours=6))
    assert aggregate_news_context([boundary], [], now=NOW).freshness == "fresh"
    old = aggregate_news_context([item("old", age=timedelta(hours=6, seconds=1))], [], now=NOW)
    assert old.freshness == "stale"
    assert old.news_risk is None and old.news_bias is None


def test_empty_inputs_are_unknown() -> None:
    ctx = aggregate_news_context([], [], now=NOW)
    assert (ctx.news_risk, ctx.news_bias, ctx.macro_event_window, ctx.freshness) == (
        None,
        None,
        None,
        "unknown",
    )


def test_risk_aggregation_and_source_weights() -> None:
    ctx = aggregate_news_context(
        [item("low", impact="low"), item("high", impact="high", source="major")], [], now=NOW,
        config=NewsContextConfig(source_weights={"wire": 1, "major": 3}),
    )
    assert ctx.news_risk == "high"
    assert aggregate_news_context([item("low", impact="low")], [], now=NOW).news_risk == "low"


def test_bias_conflict_and_tie_are_neutral_and_sort_is_stable() -> None:
    first = item("b", bias="buy")
    second = item("s", bias="sell")
    result = aggregate_news_context([second, first], [], now=NOW)
    assert result.news_bias == "neutral"
    assert [event.id for event in result.events] == ["b", "s"]
    macro_result = aggregate_news_context(
        [], [macro(delta=timedelta(minutes=1)), macro()], now=NOW
    )
    assert [event.occurs_at for event in macro_result.macro_events] == [
        NOW,
        NOW + timedelta(minutes=1),
    ]
    stronger = aggregate_news_context(
        [first, item("s2", bias="sell", source="major")], [], now=NOW,
        config=NewsContextConfig(source_weights={"wire": 1, "major": 2}),
    )
    assert stronger.news_bias == "sell"


def test_adapter_triggers_confluence_news_hard_filter() -> None:
    context = aggregate_news_context([item("high", impact="high")], [macro()], now=NOW)
    signal = StrategySignal("fibdiv", "long", 100, 90, [130], 0.8)  # type: ignore[arg-type]
    result = evaluate_confluence(signal, to_confluence_context(context))
    assert result.reasons == ("high_news_risk_in_event_window",)
    unknown = aggregate_news_context([], [], now=NOW)
    assert evaluate_confluence(signal, to_confluence_context(unknown)).accepted


def test_future_news_is_not_fresh() -> None:
    future = NewsItem("future", "future", NOW + timedelta(seconds=1), "wire", "high")
    assert aggregate_news_context([future], [], now=NOW).news_risk is None
