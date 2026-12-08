import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

import httpx
from arq import func as arq_func
from arq.connections import RedisSettings
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.backtest.engine import BacktestConfig
from app.backtest.jobs import (
    BACKTEST_CANDLE_LIMIT,
    BACKTEST_DEPOSIT,
    BACKTEST_RISK_PCT,
    BACKTEST_WALK_FORWARD_FOLDS,
    release_lock,
    write_status,
)
from app.backtest.store import run_stored_backtest
from app.config import settings
from app.confluence import ConfluenceContext, evaluate_confluence
from app.db import SessionLocal
from app.models import Analysis, Candle, NewsItemRecord, Symbol
from app.news import (
    GDELTNewsSource,
    NewsContext,
    NewsSource,
    NewsSourceConfig,
    RSSNewsSource,
    aggregate_sources,
)
from app.news.context import (
    Impact,
    NewsBias,
    NewsContextConfig,
    NewsItem,
    aggregate_news_context,
    to_confluence_context,
)
from app.news.macro_config import load_macro_events
from app.news.sentiment import classify_sentiment
from app.patterns.confirmations import detect_confirmations
from app.providers.ccxt_provider import CCXTProvider
from app.strategies.contracts import StrategySignal
from app.strategies.fib_reaction import analyze as analyze_fib_reaction
from app.strategies.fibdiv.orchestrator import analyze, closed_candles


def no_strategy_result(candles_loaded: int) -> dict[str, object]:
    return {
        "status": "no_trade",
        "reason": "strategy_not_enabled",
        "candles_loaded": candles_loaded,
        "as_of": datetime.now(UTC).isoformat(),
        "disclaimer": "Not financial advice.",
    }


def _timeframes(worker_timeframe: str) -> list[str]:
    return list(dict.fromkeys((worker_timeframe, "1M", "1D", "1W")))


def count_available_candles(session: object, symbol_id: int, timeframe: str) -> int:
    count = session.scalar(  # type: ignore[attr-defined]
        select(func.count())
        .select_from(Candle)
        .where(Candle.symbol_id == symbol_id, Candle.timeframe == timeframe)
    )
    return count or 0


async def _news_context(
    now: datetime, session: Session | None = None
) -> tuple[NewsContext | None, list[dict[str, object]]]:
    urls = [url.strip() for url in settings.news_rss_urls if url.strip()]
    gdelt_url = (settings.news_gdelt_url or "").strip()
    freshness = timedelta(hours=settings.news_freshness_hours)
    cutoff = now - freshness
    cached: list[NewsItem] = []
    cache_updated = False
    if session is not None and hasattr(session, "execute"):
        db_session = session
        # Bound both the retention cleanup and each worker read.
        db_session.execute(
            delete(NewsItemRecord).where(NewsItemRecord.published_at < now - timedelta(days=30))
        )
        rows = db_session.scalars(
            select(NewsItemRecord)
            .where(NewsItemRecord.published_at >= cutoff, NewsItemRecord.published_at <= now)
            .order_by(NewsItemRecord.published_at.desc())
            .limit(settings.news_max_items)
        )
        for row in rows:
            sentiment = classify_sentiment(row.title, row.summary) if row.bias is None else None
            bias = sentiment.bias if sentiment is not None else row.bias
            score = sentiment.score if sentiment is not None else row.sentiment_score
            sentiment_provenance = (
                sentiment.provenance if sentiment is not None else row.sentiment_provenance
            )
            if sentiment is not None and bias is not None:
                row.bias = bias
                row.sentiment_score = score
                row.sentiment_provenance = sentiment_provenance
                cache_updated = True
            cached.append(
                NewsItem(
                    row.item_id,
                    row.title,
                    row.published_at,
                    row.source,
                    cast(Impact | None, row.impact),
                    cast(NewsBias | None, bias),
                    row.url,
                    row.provenance,
                    sentiment_provenance,
                    score,
                    row.summary,
                )
            )
    if not urls and not gdelt_url:
        if cache_updated and session is not None:
            session.commit()
        macro = load_macro_events("config/macro_events.yaml")
        return (
            aggregate_news_context(
                cached, macro, now=now, config=NewsContextConfig(freshness=freshness)
            )
            if cached or macro
            else None
        ), []
    config = NewsSourceConfig
    sources: list[NewsSource] = []
    async with httpx.AsyncClient() as client:
        for index, url in enumerate(urls):
            sources.append(
                RSSNewsSource(
                    client,
                    config(
                        f"rss_{index + 1}",
                        url,
                        timeout=settings.news_timeout_seconds,
                        freshness=freshness,
                        max_items=settings.news_max_items,
                        reference_time=now,
                    ),
                )
            )
        if gdelt_url:
            sources.append(
                GDELTNewsSource(
                    client,
                    config(
                        "gdelt",
                        gdelt_url,
                        timeout=settings.news_timeout_seconds,
                        freshness=freshness,
                        max_items=settings.news_max_items,
                        reference_time=now,
                    ),
                )
            )
        fetched_context, metadata = await aggregate_sources(
            sources,
            now=now,
            config=NewsContextConfig(freshness=freshness),
        )
    by_id = {item.id: item for item in cached}
    for result in metadata:
        for item in result.items:
            existing = by_id.get(item.id)
            if existing is None or (existing.bias is None and item.bias is not None):
                by_id[item.id] = item
    fresh_items = [item for item in by_id.values() if cutoff <= item.occurred_at <= now]
    fresh_items = sorted(fresh_items, key=lambda item: item.occurred_at, reverse=True)[
        : settings.news_max_items
    ]
    cached_ids = {item.id for item in cached}
    if session is not None and hasattr(session, "execute"):
        db_session = session
        for item in fresh_items:
            if item.id not in cached_ids:
                db_session.add(
                    NewsItemRecord(
                        item_id=item.id,
                        source=item.source,
                        title=item.title,
                        summary=item.summary,
                        url=item.url,
                        published_at=item.occurred_at,
                        impact=item.impact,
                        bias=item.bias,
                        sentiment_score=item.score,
                        provenance=item.provenance,
                        sentiment_provenance=item.sentiment_provenance,
                    )
                )
        db_session.commit()
    macro = load_macro_events("config/macro_events.yaml")
    context = aggregate_news_context(
        fresh_items, macro, now=now, config=NewsContextConfig(freshness=freshness)
    )
    if not context.events and not context.macro_events and fetched_context is None:
        return None, []
    return context, [
        {
            "source": item.source,
            "freshness": item.freshness,
            "error": item.error,
            "items": len(item.items),
        }
        for item in metadata
    ]


def _apply_confluence(
    result: dict[str, object],
    strategy: str,
    news: NewsContext | None,
    source_metadata: list[dict[str, object]],
) -> dict[str, object]:
    if not isinstance(result.get("trade"), dict):
        return result
    raw = result["trade"]
    assert isinstance(raw, dict)
    direction = raw.get("direction")
    signal = StrategySignal(
        strategy=strategy,
        direction=direction if direction in {"long", "short"} else "none",
        entry=raw.get("entry") if isinstance(raw.get("entry"), (int, float)) else None,
        sl=raw.get("sl") if isinstance(raw.get("sl"), (int, float)) else None,
        tp=list(raw.get("tp", [])),
        confidence=float(raw.get("confidence", 0)),
    )
    meta_value = raw.get("metadata")
    meta: dict[str, object] = meta_value if isinstance(meta_value, dict) else {}
    bias_value = meta.get("bias")
    bias: Literal["buy", "sell", "neutral"] | None = None
    if bias_value in {"Buy", "buy"}:
        bias = "buy"
    elif bias_value in {"Sell", "sell"}:
        bias = "sell"
    risk_data = result.get("risk")
    rr = risk_data.get("rr") if isinstance(risk_data, dict) else None
    base = ConfluenceContext(trend_bias=bias, rr=rr if isinstance(rr, (int, float)) else None)
    context = to_confluence_context(news, base=base) if news is not None else base
    evaluated = evaluate_confluence(signal, context)
    confluence = {
        "score": evaluated.score,
        "reasons": list(evaluated.reasons),
        "recommendation": evaluated.recommendation,
        "accepted": evaluated.accepted,
        "rr": evaluated.rr,
    }
    metadata = {
        "news": (
            {
                "risk": getattr(news, "news_risk", None),
                "bias": getattr(news, "news_bias", None),
                "score": getattr(news, "news_score", None),
                "source_provenance": list(getattr(news, "source_provenance", ())),
                "sentiment_provenance": list(getattr(news, "sentiment_provenance", ())),
                "items": [
                    {
                        "id": item.id,
                        "source": item.source,
                        "title": item.title,
                        "summary": item.summary,
                        "impact": item.impact,
                        "bias": item.bias,
                        "score": item.score,
                        "provenance": item.provenance,
                        "sentiment_provenance": item.sentiment_provenance,
                    }
                    for item in news.events
                ],
                "event_window": getattr(news, "macro_event_window", None),
                "freshness": getattr(news, "freshness", "unknown"),
                "sources": source_metadata,
            }
            if news is not None
            else {
                "risk": None,
                "bias": None,
                "score": None,
                "source_provenance": [],
                "sentiment_provenance": [],
                "items": [],
                "event_window": None,
                "freshness": "unknown",
                "sources": source_metadata,
            }
        )
    }
    if not evaluated.accepted:
        return {
            "status": "no_trade",
            "reason": evaluated.reasons[0],
            "strategy": strategy,
            "timeframe": result.get("timeframe") or raw.get("timeframe"),
            "trade": None,
            "risk": result.get("risk"),
            "signal": raw,
            "confluence": confluence,
            "news": metadata["news"],
            "disclaimer": result.get("disclaimer", "Not financial advice."),
        }
    result["confluence"] = confluence
    result["news"] = metadata["news"]
    return result


async def run_analysis(ctx: dict[str, object], analysis_id: str) -> None:
    del ctx
    with SessionLocal() as session:
        analysis = session.get(Analysis, UUID(analysis_id))
        if analysis is None:
            return
        analysis.status = "running"
        session.commit()
        try:
            symbol_name, quote = analysis.symbol.split("/", maxsplit=1)
            symbol = session.scalar(select(Symbol).where(Symbol.symbol == analysis.symbol))
            if symbol is None:
                symbol = Symbol(symbol=analysis.symbol, base=symbol_name, quote=quote)
                session.add(symbol)
                session.commit()
                session.refresh(symbol)

            provider = CCXTProvider()
            records: dict[str, list[dict[str, object]]] = {}
            closed_records: dict[str, list[dict[str, object]]] = {}
            now = datetime.now(UTC)
            news, source_metadata = await _news_context(now, session)
            for timeframe in _timeframes(analysis.timeframe):
                cached = list(
                    session.scalars(
                        select(Candle)
                        .where(Candle.symbol_id == symbol.id, Candle.timeframe == timeframe)
                        .order_by(Candle.timestamp.desc())
                        .limit(500)
                    )
                )
                cached.reverse()
                cached = [
                    row
                    for row in cached
                    if closed_candles([{"timestamp": row.timestamp}], timeframe, now)
                ]
                last_timestamp = cached[-1].timestamp if cached else None
                since_ms = int(last_timestamp.timestamp() * 1000) + 1 if last_timestamp else None
                fetched = await asyncio.to_thread(
                    provider.fetch_ohlcv, analysis.symbol, timeframe, since_ms, 500
                )
                # Open exchange bars are usable for a conservative C wick only in
                # the orchestrator input; they must never enter the persistent cache.
                fetched_closed = closed_candles(fetched, timeframe, now)
                known = {row.timestamp for row in cached}
                fresh = []
                for row in fetched_closed:
                    timestamp = row["timestamp"]
                    if timestamp in known or (
                        last_timestamp is not None and timestamp <= last_timestamp
                    ):
                        continue
                    fresh.append(row)
                    known.add(timestamp)
                for row in fresh:
                    session.add(Candle(symbol_id=symbol.id, timeframe=timeframe, **row))
                if fresh:
                    session.commit()
                records[timeframe] = [
                    {
                        "timestamp": row.timestamp,
                        "open": row.open,
                        "high": row.high,
                        "low": row.low,
                        "close": row.close,
                        "volume": row.volume,
                    }
                    for row in cached
                ] + [dict(row) for row in fresh]
                records[timeframe] = records[timeframe][-500:]
                closed_records[timeframe] = list(records[timeframe])
                if timeframe == analysis.timeframe:
                    open_rows = [row for row in fetched if row not in fetched_closed]
                    records[timeframe].extend(dict(row) for row in open_rows[-1:])
                    records[timeframe] = records[timeframe][-500:]
            strategy_name = getattr(analysis, "strategy", "fibdiv")
            if strategy_name == "fibdiv":
                analysis.result = analyze(
                    symbol=analysis.symbol,
                    timeframe=analysis.timeframe,
                    candles=records,
                    deposit=analysis.deposit,
                    risk_pct=analysis.risk_pct,
                    save=analysis.save,
                    now=now,
                )
            elif strategy_name == "fib_reaction":
                analysis.result = analyze_fib_reaction(
                    symbol=analysis.symbol,
                    timeframe=analysis.timeframe,
                    candles=closed_records,
                    deposit=analysis.deposit,
                    risk_pct=analysis.risk_pct,
                    confirmation_provider=detect_confirmations,
                    now=now,
                )
            else:
                raise ValueError("unsupported_strategy")
            if isinstance(analysis.result, dict):
                analysis.result = _apply_confluence(
                    analysis.result, strategy_name, news, source_metadata
                )
            analysis.status = "completed"
        except Exception as exc:
            session.rollback()
            analysis = session.get(Analysis, UUID(analysis_id))
            if analysis is not None:
                analysis.status = "failed"
                analysis.error = type(exc).__name__
        session.commit()


async def run_backtest_job(
    ctx: dict[str, object],
    job_id: str,
    symbol: str,
    timeframe: str,
    strategy: str,
    queued_at: str,
) -> None:
    redis = cast(Any, ctx["redis"])
    status: dict[str, Any] = {
        "id": job_id,
        "state": "running",
        "symbol": symbol,
        "timeframe": timeframe,
        "strategy": strategy,
        "queued_at": queued_at,
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": None,
        "run_id": None,
        "error": None,
    }
    await write_status(redis, status)
    try:
        config = BacktestConfig(
            symbol=symbol,
            timeframe=timeframe,
            strategy=cast(Literal["fibdiv", "fib_reaction"], strategy),
            deposit=BACKTEST_DEPOSIT,
            risk_pct=BACKTEST_RISK_PCT,
            walk_forward_folds=BACKTEST_WALK_FORWARD_FOLDS,
        )

        def run() -> str:
            with SessionLocal() as session:
                record = run_stored_backtest(
                    session, config, candle_limit=BACKTEST_CANDLE_LIMIT
                )
                return str(record.id)

        run_id = await asyncio.to_thread(run)
        status.update(state="completed", run_id=run_id)
    except Exception as exc:
        status.update(state="failed", error=type(exc).__name__)
    finally:
        status["finished_at"] = datetime.now(UTC).isoformat()
        await write_status(redis, status)
        await release_lock(redis, job_id)


class WorkerSettings:
    functions = [
        run_analysis,
        arq_func(run_backtest_job, timeout=settings.backtest_job_timeout_seconds),
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 10
