from datetime import UTC, datetime

import pytest

from app.news import context as news_context
from app.news.sentiment import (
    VADER_PROVENANCE,
    VADER_THRESHOLD,
    Sentiment,
    classify_sentiment,
)


@pytest.mark.parametrize(
    ("title", "summary", "expected"),
    [
        ("Bitcoin surges", "Investors celebrate strong gains", "buy"),
        ("Markets plunge", "Investors fear a devastating collapse", "sell"),
        ("Market update", "Trading continues today", "neutral"),
        ("  ", "\n", None),
    ],
)
def test_vader_classifies_combined_article_text(title, summary, expected) -> None:
    result = classify_sentiment(title, summary)
    assert result.bias == expected
    if expected is None:
        assert result.score is None and result.provenance is None
    else:
        assert result.score is not None and result.provenance == VADER_PROVENANCE


def test_vader_threshold_edges_and_unknown_classifier(monkeypatch) -> None:
    class Analyzer:
        def __init__(self, score: float) -> None:
            self.score = score

        def polarity_scores(self, _text: str) -> dict[str, float]:
            return {"compound": self.score}

    for score, expected in (
        (VADER_THRESHOLD, "buy"),
        (-VADER_THRESHOLD, "sell"),
        (VADER_THRESHOLD - 0.001, "neutral"),
        (-VADER_THRESHOLD + 0.001, "neutral"),
    ):
        monkeypatch.setattr("app.news.sentiment._ANALYZER", Analyzer(score))
        assert classify_sentiment("headline").bias == expected
    monkeypatch.setattr("app.news.sentiment._ANALYZER", None)
    assert classify_sentiment("headline") == Sentiment(None, None, None)


def test_vader_is_deterministic() -> None:
    assert classify_sentiment("Bitcoin surges", "Strong gains") == classify_sentiment(
        "Bitcoin surges", "Strong gains"
    )


def test_aggregation_keeps_sentiment_separate_from_impact_and_weights_sources() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    items = [
        news_context.NewsItem("a", "positive", now, "wire-a", None, "buy", score=0.8,
                              provenance="wire-a", sentiment_provenance="vaderSentiment/3.3.2"),
        news_context.NewsItem("b", "negative", now, "wire-b", None, "sell", score=-0.2,
                              provenance="wire-b", sentiment_provenance="vaderSentiment/3.3.2"),
    ]
    result = news_context.aggregate_news_context(
        items,
        [],
        now=now,
        config=news_context.NewsContextConfig(source_weights={"wire-a": 2, "wire-b": 1}),
    )
    assert result.news_bias == "buy"
    assert result.news_score == pytest.approx(0.4666666667)
    assert result.sentiment_provenance == ("vaderSentiment/3.3.2",)
    assert result.source_provenance == ("wire-a", "wire-b")
    assert result.news_risk is None
    confluence = news_context.to_confluence_context(result)
    assert confluence.news_score == result.news_score
    assert confluence.news_provenance == result.source_provenance
    assert confluence.news_sentiment_provenance == result.sentiment_provenance


def test_neutral_bias_is_preserved_and_unknown_bias_stays_unknown() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    neutral = news_context.NewsItem("n", "neutral", now, "wire", None, "neutral", score=0)
    unknown = news_context.NewsItem("u", "unknown", now, "wire", None)
    assert news_context.aggregate_news_context([neutral], [], now=now).news_bias == "neutral"
    assert news_context.aggregate_news_context([unknown], [], now=now).news_bias is None
