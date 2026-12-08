from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class AnalyzeRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=40)
    timeframe: str = Field(pattern=r"^(1m|5m|15m|30m|1h|2h|4h|6h|12h|1d|1w)$")
    deposit: float = Field(gt=0)
    risk_pct: float = Field(default=0.01, gt=0, le=1)
    save: bool = False
    strategy: Literal["fibdiv", "fib_reaction"] = "fibdiv"

    @model_validator(mode="after")
    def save_is_fibdiv_only(self) -> "AnalyzeRequest":
        if self.save and self.strategy != "fibdiv":
            raise ValueError("save mode is only available for fibdiv")
        return self


class AnalyzeAccepted(BaseModel):
    id: UUID
    status: Literal["queued"]


class AnalysisResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    symbol: str
    timeframe: str
    save: bool
    strategy: str
    status: str
    result: dict[str, Any] | None
    error: str | None
    created_at: datetime


class BacktestJobRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=40)
    timeframe: Literal["1h", "1D", "1W"]
    strategy: Literal["fibdiv", "fib_reaction"]

    @model_validator(mode="after")
    def normalize_symbol(self) -> "BacktestJobRequest":
        self.symbol = self.symbol.strip().upper().replace("-", "/")
        return self


class BacktestRunSummary(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    symbol: str
    timeframe: str
    strategy: str
    params: dict[str, Any]
    metrics: dict[str, Any]
    created_at: datetime


class BacktestResponse(BaseModel):
    symbol: str
    runs: list[BacktestRunSummary]
    best: BacktestRunSummary | None = None
    selection_metric: str = "expectancy_r"
