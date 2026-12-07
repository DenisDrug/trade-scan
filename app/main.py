from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.backtest.store import get_latest_runs, normalize_symbol
from app.config import settings
from app.db import get_session
from app.models import Analysis, Symbol
from app.schemas import (
    AnalysisResponse,
    AnalyzeAccepted,
    AnalyzeRequest,
    BacktestResponse,
    BacktestRunSummary,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    app.state.arq_pool = pool
    yield
    await pool.close()


DbSession = Annotated[Session, Depends(get_session)]

app = FastAPI(title="Trade Scan API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.web_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.get("/health", response_model=None)
def health(session: DbSession) -> JSONResponse:
    session.execute(text("SELECT 1"))
    client = Redis.from_url(settings.redis_url)
    try:
        client.ping()
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "ok", "redis": "unavailable"},
        )
    finally:
        client.close()
    return JSONResponse(
        status_code=200,
        content={"status": "ok", "database": "ok", "redis": "ok"},
    )


@app.get("/symbols")
def symbols(session: DbSession) -> list[dict[str, object]]:
    records = session.scalars(select(Symbol).where(Symbol.active.is_(True)).order_by(Symbol.symbol))
    return [{"symbol": row.symbol, "base": row.base, "quote": row.quote} for row in records]


@app.post("/analyze", response_model=AnalyzeAccepted, status_code=202)
async def analyze(request: AnalyzeRequest, session: DbSession) -> AnalyzeAccepted:
    if "/" not in request.symbol or len(request.symbol.split("/")) != 2:
        raise HTTPException(status_code=422, detail="symbol must use BASE/QUOTE format")
    record = Analysis(
        symbol=request.symbol.upper(), timeframe=request.timeframe,
        deposit=request.deposit, risk_pct=request.risk_pct, save=request.save,
        strategy=request.strategy,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    try:
        await app.state.arq_pool.enqueue_job("run_analysis", str(record.id))
    except Exception:
        record.status = "failed"
        record.error = "worker_queue_unavailable"
        session.commit()
        raise HTTPException(status_code=503, detail="analysis queue unavailable") from None
    return AnalyzeAccepted(id=record.id, status="queued")


@app.get("/analyze/{analysis_id}", response_model=AnalysisResponse)
def get_analysis(analysis_id: UUID, session: DbSession) -> Analysis:
    result = session.get(Analysis, analysis_id)
    if result is None:
        raise HTTPException(status_code=404, detail="analysis not found")
    return result


@app.get("/backtest/{symbol:path}", response_model=BacktestResponse)
def backtest(symbol: str, session: DbSession) -> BacktestResponse:
    normalized = normalize_symbol(symbol)
    if not normalized:
        raise HTTPException(status_code=422, detail="symbol is required")
    runs = [
        BacktestRunSummary.model_validate(record)
        for record in get_latest_runs(session, normalized)
    ]

    def expectancy(run: BacktestRunSummary) -> float:
        value = run.metrics.get("expectancy_r")
        return float(value) if isinstance(value, (int, float)) else 0.0

    traded = [run for run in runs if run.metrics.get("trades", 0)]
    best = max(traded, key=expectancy, default=None)
    return BacktestResponse(symbol=normalized, runs=runs, best=best)
