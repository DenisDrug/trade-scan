import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

import app.worker as worker
from app.models import NewsItemRecord
from app.news.context import MacroEvent, NewsItem, aggregate_news_context
from app.news.macro_config import load_macro_events


def test_macro_config_empty_and_timezone_validation(tmp_path) -> None:
    path = tmp_path / "macro_events.yaml"
    path.write_text('{"events": []}', encoding="utf-8")
    assert load_macro_events(path) == ()
    path.write_text(
        json.dumps(
            {
                "events": [
                    {
                        "id": "x",
                        "name": "CPI",
                        "occurs_at": "2026-01-01T12:00:00",
                        "source": "test",
                        "impact": "high",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="timezone"):
        load_macro_events(path)
    path.write_text("{malformed", encoding="utf-8")
    with pytest.raises(ValueError, match="valid JSON"):
        load_macro_events(path)


def test_macro_config_accepts_valid_events_and_rejects_bad_impact(tmp_path) -> None:
    path = tmp_path / "calendar.yaml"
    event = {
        "id": "cpi",
        "name": "CPI",
        "occurs_at": "2026-01-01T12:00:00Z",
        "source": "test",
        "impact": "high",
    }
    path.write_text(json.dumps({"events": [event]}), encoding="utf-8")
    assert load_macro_events(path)[0].impact == "high"
    event["impact"] = "extreme"
    path.write_text(json.dumps({"events": [event]}), encoding="utf-8")
    with pytest.raises(ValueError, match="impact"):
        load_macro_events(path)


def test_worker_reuses_only_fresh_cache_and_caps_query(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    cached = NewsItemRecord()
    cached.item_id, cached.title, cached.published_at = (
        "stable-id",
        "Bitcoin surges",
        now - timedelta(minutes=1),
    )
    cached.source, cached.impact, cached.bias, cached.url, cached.provenance = (
        "wire",
        "high",
        None,
        None,
        "provider",
    )
    cached.summary = "Investors celebrate strong gains"
    stale = NewsItemRecord()
    stale.item_id, stale.title, stale.published_at = "stale-id", "Old", now - timedelta(hours=7)
    stale.source, stale.impact, stale.bias, stale.url, stale.provenance = (
        "wire",
        "high",
        None,
        None,
        "provider",
    )

    class Session:
        def __init__(self):
            self.added = []
            self.statement = None

        def execute(self, statement):
            self.statement = statement

        def scalars(self, statement):
            self.statement = statement
            return [cached]

        def add(self, row):
            self.added.append(row)

        def commit(self):
            pass

    session = Session()
    monkeypatch.setattr(worker.settings, "news_rss_urls", [])
    monkeypatch.setattr(worker.settings, "news_gdelt_url", None)
    monkeypatch.setattr(worker, "load_macro_events", lambda _path: ())
    context, _ = asyncio.run(worker._news_context(now, session))
    assert context is not None and [item.id for item in context.events] == ["stable-id"]
    assert context.news_risk == "high"
    assert context.news_bias == "buy"
    assert context.events[0].score is not None
    assert cached.bias == "buy" and cached.sentiment_score == context.events[0].score
    assert cached.provenance == "provider"
    assert cached.sentiment_provenance == "vaderSentiment/3.3.2"
    assert context.events[0].summary == "Investors celebrate strong gains"
    assert session.added == []
    assert session.statement._limit_clause.value == worker.settings.news_max_items

    def should_not_reclassify(_title: str, _summary: str | None = None):
        raise AssertionError("classified cache entries should be reused")

    monkeypatch.setattr(worker, "classify_sentiment", should_not_reclassify)
    reused, _ = asyncio.run(worker._news_context(now, session))
    assert reused is not None and reused.events[0].bias == "buy"
    assert reused.events[0].summary == "Investors celebrate strong gains"


def test_worker_applies_high_impact_macro_hard_filter() -> None:
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    news = aggregate_news_context(
        [NewsItem("n1", "impact", now, "wire", "high")],
        [MacroEvent("m1", "CPI", now, "calendar", "high")],
        now=now,
    )
    result = worker._apply_confluence(
        {
            "status": "trade",
            "timeframe": "1h",
            "trade": {
                "direction": "long",
                "entry": 100,
                "sl": 90,
                "tp": [140],
                "confidence": 0.8,
                "metadata": {"bias": "Buy"},
            },
            "risk": {"rr": 4},
        },
        "fibdiv",
        news,
        [],
    )
    assert result["status"] == "no_trade"
    assert result["reason"] == "high_news_risk_in_event_window"
    assert result["news"]["items"][0]["impact"] == "high"
