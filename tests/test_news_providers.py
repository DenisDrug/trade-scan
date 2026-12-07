import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx

from app.news import GDELTNewsSource, NewsSourceConfig, RSSNewsSource, aggregate_sources

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
RECENT = "2026-01-01T11:30:00+00:00"


def async_test(function):
    def run() -> None:
        asyncio.run(function())

    return run


def client(body: str | bytes, *, status: int = 200) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, request=request)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@async_test
async def test_rss_atom_normalization_vader_sentiment_and_dedupe() -> None:
    xml = f"""<rss><channel><item><title> Bitcoin surges </title>
    <description>Investors celebrate strong gains</description>
    <link>https://EXAMPLE.com/a?utm_x=z</link><pubDate>{RECENT}</pubDate></item>
    <item><title>bitcoin surges</title><link>https://example.com/a</link><pubDate>{RECENT}</pubDate></item></channel></rss>"""
    atom = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom story</title>
      <link href="https://example.com/b"/><updated>{RECENT}</updated></entry></feed>"""
    async with client(xml) as rss_client, client(atom) as atom_client:
        rss = RSSNewsSource(
            rss_client, NewsSourceConfig("feed", "https://configured/rss", reference_time=NOW)
        )
        atom_source = RSSNewsSource(
            atom_client, NewsSourceConfig("atom", "https://configured/atom", reference_time=NOW)
        )
        context, meta = await aggregate_sources([rss, atom_source], now=NOW)
    assert len(context.events) == 2
    assert context.news_bias == "buy"
    rss_item = next(event for event in context.events if event.url == "https://example.com/a")
    assert rss_item.provenance == "feed"
    assert rss_item.sentiment_provenance == "vaderSentiment/3.3.2"
    assert rss_item.summary == "Investors celebrate strong gains"
    assert rss_item.bias == "buy" and rss_item.impact is None
    assert [x.freshness for x in meta] == ["fresh", "fresh"]


@async_test
async def test_gdelt_invalid_dates_missing_fields_freshness_and_limit() -> None:
    articles = [
        {"title": "Recent", "url": "https://example.com/1", "seendate": "20260101T110000Z"},
        {"title": "Old", "url": "https://example.com/2", "seendate": "20251231T110000Z"},
        {"title": "No date", "url": "https://example.com/3"},
        {"title": "Bad date", "url": "https://example.com/5", "seendate": "not-a-date"},
        {"title": "Naive date", "url": "https://example.com/6", "seendate": "2026-01-01T11:00:00"},
        {"title": "No URL", "seendate": "20260101T110000Z"},
        {"title": "Second", "url": "https://example.com/4", "seendate": "20260101T110000Z"},
    ]
    async with client(json.dumps({"articles": articles})) as http:
        source = GDELTNewsSource(
            http,
            NewsSourceConfig(
                "gdelt",
                "https://configured/query",
                freshness=timedelta(hours=6),
                max_items=10,
                reference_time=NOW,
            ),
        )
        result = await source.fetch()
    assert result.freshness == "fresh" and len(result.items) == 2
    assert {item.title for item in result.items} == {"Recent", "Second"}
    assert all(item.provenance == "gdelt" for item in result.items)


@async_test
async def test_bad_data_and_one_source_failure_do_not_drop_other_results() -> None:
    bad = RSSNewsSource(
        client(b"<broken"), NewsSourceConfig("bad", "https://configured/bad", reference_time=NOW)
    )
    good_body = f"<rss><channel><item><title>ok</title><link>https://example.com</link><pubDate>{RECENT}</pubDate></item></channel></rss>"
    good = RSSNewsSource(
        client(good_body), NewsSourceConfig("good", "https://configured/good", reference_time=NOW)
    )
    context, metadata = await aggregate_sources([bad, good], now=NOW)
    assert len(context.events) == 1 and metadata[0].error and metadata[1].error is None
    assert context.freshness == "fresh"


@async_test
async def test_http_timeout_and_empty_result_freshness_metadata() -> None:
    async def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as http:
        source = GDELTNewsSource(
            http, NewsSourceConfig("timeout", "https://configured", reference_time=NOW)
        )
        context, metadata = await aggregate_sources([source], now=NOW)
    assert context.freshness == "unknown"
    assert metadata[0].freshness == "unknown" and "timed out" in (metadata[0].error or "")


@async_test
async def test_stale_only_feed_marks_context_stale() -> None:
    body = (
        "<rss><channel><item><title>old</title><link>https://example.com</link>"
        "<pubDate>Tue, 30 Dec 2025 00:00:00 GMT</pubDate></item></channel></rss>"
    )
    async with client(body) as http:
        source = RSSNewsSource(
            http, NewsSourceConfig("old", "https://configured", reference_time=NOW)
        )
        context, metadata = await aggregate_sources([source], now=NOW)
    assert not context.events and context.freshness == "unknown"
    assert metadata[0].freshness == "stale"
