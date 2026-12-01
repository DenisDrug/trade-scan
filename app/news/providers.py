"""Explicitly configured, async news adapters. No endpoints or clients are created here."""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.news.context import (
    MacroEvent,
    NewsContext,
    NewsContextConfig,
    NewsItem,
    aggregate_news_context,
)
from app.news.sentiment import classify_sentiment


@dataclass(frozen=True)
class NewsSourceConfig:
    name: str
    url: str
    timeout: float = 10.0
    freshness: timedelta = timedelta(hours=6)
    max_items: int = 100
    reference_time: datetime | None = None

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.url.strip():
            raise ValueError("source name and URL are required")
        if self.timeout <= 0 or self.freshness < timedelta(0) or self.max_items < 1:
            raise ValueError("timeout, freshness, and max_items must be positive/non-negative")


@dataclass(frozen=True)
class SourceResult:
    source: str
    items: tuple[NewsItem, ...]
    freshness: str
    error: str | None = None


class NewsSource(Protocol):
    async def fetch(self) -> SourceResult: ...


def _normal_url(value: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError("invalid article URL")
    path = re.sub(r"/+", "/", parts.path).rstrip("/") or "/"
    query = "&".join(
        sorted(
            q for q in parts.query.split("&") if q and not q.lower().startswith(("utm_", "fbclid="))
        )
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def _parse_date(value: str | None, *, gdelt: bool = False) -> datetime:
    if not value or not value.strip():
        raise ValueError("missing publication date")
    raw = value.strip()
    parsed: datetime | None = None
    if gdelt:
        try:
            parsed = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            pass
    if parsed is None:
        try:
            parsed = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError, OverflowError):
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("invalid publication date") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("publication date must include a timezone")
    return parsed.astimezone(UTC)


class _HttpSource:
    source_provenance = "provider"

    def __init__(self, client: httpx.AsyncClient, config: NewsSourceConfig) -> None:
        self.client = client
        self.config = config

    async def _body(self) -> bytes:
        response = await self.client.get(self.config.url, timeout=self.config.timeout)
        response.raise_for_status()
        return response.content

    def _item(
        self, title: str, url: str, date: datetime, source: str, summary: str | None = None
    ) -> NewsItem:
        normalized = _normal_url(url)
        ident = hashlib.sha256(
            (normalized + "\0" + " ".join(title.split()).casefold()).encode()
        ).hexdigest()
        sentiment = classify_sentiment(title, summary)
        return NewsItem(
            id=ident, title=title.strip(), occurred_at=date, source=source,
            impact=None, bias=sentiment.bias, url=normalized,
            provenance=self.source_provenance,
            sentiment_provenance=sentiment.provenance,
            score=sentiment.score, summary=summary,
        )

    def _fresh(self, items: list[NewsItem], now: datetime) -> tuple[NewsItem, ...]:
        if self.config.reference_time is not None:
            now = self.config.reference_time
        eligible = [
            x
            for x in items
            if timedelta(0) <= now.astimezone(UTC) - x.occurred_at <= self.config.freshness
        ]
        unique: dict[tuple[str, str], NewsItem] = {}
        for item in eligible:
            key = (item.url or "", " ".join(item.title.split()).casefold())
            unique.setdefault(key, item)
        return tuple(list(unique.values())[: self.config.max_items])


class RSSNewsSource(_HttpSource):
    source_provenance = "feed"

    def __init__(self, client: httpx.AsyncClient, config: NewsSourceConfig) -> None:
        super().__init__(client, config)

    async def fetch(self) -> SourceResult:
        try:
            root = ET.fromstring(await self._body())
            entries = [
                e for e in root.iter() if e.tag.rsplit("}", 1)[-1].lower() in {"item", "entry"}
            ]
            items: list[NewsItem] = []
            for entry in entries:
                values = {child.tag.rsplit("}", 1)[-1].lower(): child for child in entry}
                title_node = values.get("title")
                title = " ".join(title_node.itertext() if title_node is not None else [])
                summary_node = values.get("summary") or values.get("description")
                summary = " ".join(summary_node.itertext()) if summary_node is not None else ""
                link_node = values.get("link")
                link = (
                    (link_node.attrib.get("href") or link_node.text or "")
                    if link_node is not None
                    else ""
                )
                date_node = next(
                    (
                        values[key]
                        for key in ("pubdate", "published", "updated", "date")
                        if key in values
                    ),
                    None,
                )
                date_text = " ".join(date_node.itertext()) if date_node is not None else ""
                if not title.strip() or not link.strip():
                    continue
                try:
                    items.append(
                        self._item(
                            title, link, _parse_date(date_text), self.config.name, summary
                        )
                    )
                except ValueError:
                    continue
            fresh = self._fresh(items, self.config.reference_time or datetime.now(UTC))
            return SourceResult(self.config.name, fresh, "fresh" if fresh else "stale")
        except (httpx.HTTPError, ET.ParseError, ValueError) as exc:
            return SourceResult(self.config.name, (), "unknown", str(exc))


class GDELTNewsSource(_HttpSource):
    source_provenance = "gdelt"

    def __init__(self, client: httpx.AsyncClient, config: NewsSourceConfig) -> None:
        super().__init__(client, config)

    async def fetch(self) -> SourceResult:
        try:
            payload = (await self._body()).decode("utf-8")
            import json

            data = json.loads(payload)
            records = data.get("articles")
            if not isinstance(records, list):
                raise ValueError("GDELT response must contain an articles list")
            items: list[NewsItem] = []
            for record in records:
                if not isinstance(record, dict):
                    continue
                title, url = record.get("title"), record.get("url")
                date = record.get("seendate") or record.get("date")
                if (
                    not isinstance(title, str)
                    or not title.strip()
                    or not isinstance(url, str)
                    or not date
                ):
                    continue
                try:
                    items.append(
                        self._item(
                            title,
                            url,
                            _parse_date(str(date), gdelt=True),
                            self.config.name,
                            str(record.get("seendescription") or record.get("description") or ""),
                        )
                    )
                except ValueError:
                    continue
            fresh = self._fresh(items, self.config.reference_time or datetime.now(UTC))
            return SourceResult(self.config.name, fresh, "fresh" if fresh else "stale")
        except (httpx.HTTPError, UnicodeDecodeError, ValueError) as exc:
            return SourceResult(self.config.name, (), "unknown", str(exc))


async def aggregate_sources(
    sources: tuple[NewsSource, ...] | list[NewsSource],
    *,
    now: datetime,
    macro: tuple[MacroEvent, ...] | list[MacroEvent] = (),
    config: NewsContextConfig | None = None,
) -> tuple[NewsContext, tuple[SourceResult, ...]]:
    """Fetch independent sources concurrently and preserve source failures in metadata."""
    results = await asyncio.gather(*(source.fetch() for source in sources), return_exceptions=True)
    normalized: list[SourceResult] = []
    for source, result in zip(sources, results, strict=True):
        if isinstance(result, BaseException):
            normalized.append(SourceResult(type(source).__name__, (), "unknown", str(result)))
        else:
            normalized.append(result)
    merged: dict[tuple[str, str], NewsItem] = {}
    for result in normalized:
        for item in result.items:
            key = (item.url or "", " ".join(item.title.split()).casefold())
            merged.setdefault(key, item)
    context = aggregate_news_context(
        tuple(merged.values()), macro, now=now, config=config or NewsContextConfig()
    )
    if not context.events and normalized and any(x.error for x in normalized):
        context = NewsContext(
            context.news_risk,
            context.news_bias,
            context.macro_event_window,
            "unknown",
            context.events,
            context.macro_events,
        )
    return context, tuple(normalized)
