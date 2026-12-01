"""Provider agnostic aggregation of explicitly supplied news and macro events."""

from app.news.context import (
    MacroEvent,
    NewsContext,
    NewsContextConfig,
    NewsItem,
    NewsRisk,
    aggregate_news_context,
    to_confluence_context,
)
from app.news.providers import (
    GDELTNewsSource,
    NewsSource,
    NewsSourceConfig,
    RSSNewsSource,
    SourceResult,
    aggregate_sources,
)

__all__ = [
    "MacroEvent",
    "NewsContext",
    "NewsContextConfig",
    "NewsItem",
    "NewsRisk",
    "aggregate_news_context",
    "to_confluence_context",
    "GDELTNewsSource",
    "NewsSource",
    "NewsSourceConfig",
    "RSSNewsSource",
    "SourceResult",
    "aggregate_sources",
]
