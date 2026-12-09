"""Causal bar-by-bar replay the strategies, then forward simulation of their signals."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from app.backtest.data import bar_close, can_resample, is_month, resample
from app.backtest.metrics import summarize
from app.backtest.simulation import SimulatedTrade, TradeSignal, simulate_trade
from app.backtest.walk_forward import walk_forward_metrics
from app.config import settings
from app.patterns.confirmations import detect_confirmations
from app.strategies.fib_reaction import analyze as analyze_fib_reaction
from app.strategies.fibdiv.orchestrator import FibDivReplayCache
from app.strategies.fibdiv.orchestrator import analyze as analyze_fibdiv

Strategy = Literal["fibdiv", "fib_reaction"]
RISK_REASONS = frozenset(
    {
        "deposit_required",
        "invalid_risk_inputs",
        "invalid_stop_distance",
        "invalid_trade_levels",
        "risk_rejected",
        "rr_below_minimum",
    }
)
HIGHER_TIMEFRAMES = ("1D", "1W", "1M")


@dataclass(frozen=True)
class BacktestConfig:
    symbol: str
    timeframe: str
    strategy: Strategy = "fibdiv"
    deposit: float = 10_000.0
    risk_pct: float = 0.01
    save: bool = False
    shorts_enabled: bool = False
    warmup_bars: int = 2
    in_sample_ratio: float = 0.7
    walk_forward_folds: int = 3
    min_rr: float = settings.default_min_rr
    fee_rate: float = settings.default_fee_rate
    slippage_rate: float = settings.default_slippage_rate

    def __post_init__(self) -> None:
        if self.strategy not in {"fibdiv", "fib_reaction"}:
            raise ValueError(f"unsupported strategy: {self.strategy}")
        if self.deposit <= 0:
            raise ValueError("deposit must be positive")
        if not 0 < self.risk_pct <= 1:
            raise ValueError("risk_pct must be in (0, 1]")
        if self.warmup_bars < 0:
            raise ValueError("warmup_bars must not be negative")
        if not 0 < self.in_sample_ratio < 1:
            raise ValueError("in_sample_ratio must be in (0, 1)")
        if not 0 <= self.walk_forward_folds <= 20:
            raise ValueError("walk_forward_folds must be in [0, 20]")
        if self.fee_rate < 0 or self.slippage_rate < 0:
            raise ValueError("costs must not be negative")
        if self.save and self.strategy != "fibdiv":
            raise ValueError("save mode is only available for fibdiv")


@dataclass(frozen=True)
class SetupRejection:
    time: datetime
    reason: str
    rr: float | None = None


@dataclass(frozen=True)
class BacktestResult:
    config: BacktestConfig
    trades: list[SimulatedTrade]
    rejections: list[SetupRejection]
    metrics: dict[str, Any]
    reason_counts: dict[str, int]
    bars: int
    evaluated_bars: int
    split_index: int
    split_time: datetime | None

    def params(self) -> dict[str, Any]:
        values = asdict(self.config)
        values.update(
            {
                "bars": self.bars,
                "evaluated_bars": self.evaluated_bars,
                "split_index": self.split_index,
                "split_time": self.split_time.isoformat() if self.split_time else None,
            }
        )
        return values


@dataclass
class _SignalEvent:
    index: int
    time: datetime
    signal: TradeSignal


def _sorted_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(row) for row in sorted(rows, key=lambda row: row["timestamp"])]


def _canonical_key(key: str) -> str:
    if key in {"1M", "1mo"}:
        return "1M"
    lowered = key.lower()
    if lowered in {"1d", "1w"}:
        return lowered.upper()
    return key


def _find_rows(
    candles: Mapping[str, Sequence[Mapping[str, Any]]], timeframe: str
) -> list[dict[str, Any]]:
    if timeframe in candles:
        return _sorted_rows(candles[timeframe])
    lowered = timeframe.lower()
    for key, rows in candles.items():
        if key.lower() == lowered:
            return _sorted_rows(rows)
    raise ValueError(f"missing candles for timeframe: {timeframe}")


def _higher_rows(
    candles: Mapping[str, Sequence[Mapping[str, Any]]],
    working: Sequence[Mapping[str, Any]],
    source_timeframe: str,
    target_timeframe: str,
) -> list[dict[str, Any]]:
    for key, rows in candles.items():
        if _canonical_key(key) == target_timeframe:
            return _sorted_rows(rows)
    if is_month(target_timeframe) and not is_month(source_timeframe):
        return resample(working, source_timeframe, target_timeframe)
    if can_resample(source_timeframe, target_timeframe):
        return resample(working, source_timeframe, target_timeframe)
    return []


def prepare_frames(
    config: BacktestConfig, candles: Mapping[str, Sequence[Mapping[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """Align inputs, resampling missing higher timeframes for FibDiv when possible."""
    work = _find_rows(candles, config.timeframe)
    if config.strategy == "fib_reaction":
        return {config.timeframe: work}
    frames: dict[str, list[dict[str, Any]]] = {config.timeframe: work}
    for target in HIGHER_TIMEFRAMES:
        frames[target] = _higher_rows(candles, work, config.timeframe, target)
    return frames


def _closed_rows(
    rows: Sequence[Mapping[str, Any]], timeframe: str, now: datetime
) -> list[Mapping[str, Any]]:
    return [row for row in rows if bar_close(row["timestamp"], timeframe) <= now]


def evaluate_bar(
    config: BacktestConfig,
    frames: Mapping[str, Sequence[Mapping[str, Any]]],
    index: int,
    cache: FibDivReplayCache | None = None,
) -> dict[str, Any]:
    """Run the strategy at the close of the working bar at `index`.

    Only rows whose bars closed by that instant are passed. This function is public so tests
    can compare a decision made with a full frame against one made with truncated history.
    """
    work = frames[config.timeframe]
    bar = work[index]
    now = bar_close(bar["timestamp"], config.timeframe)
    if config.strategy == "fibdiv":
        closed = {
            timeframe: _closed_rows(rows, timeframe, now)
            for timeframe, rows in frames.items()
        }
        return analyze_fibdiv(
            symbol=config.symbol,
            timeframe=config.timeframe,
            candles=closed,
            deposit=config.deposit,
            risk_pct=config.risk_pct,
            save=config.save,
            now=now,
            min_rr=config.min_rr,
            fee_rate=config.fee_rate,
            slippage_rate=config.slippage_rate,
            cache=cache,
        )
    rows = [
        row
        for row in work[: index + 1]
        if bar_close(row["timestamp"], config.timeframe) <= now
    ]
    return analyze_fib_reaction(
        symbol=config.symbol,
        timeframe=config.timeframe,
        candles={config.timeframe: rows},
        deposit=config.deposit,
        risk_pct=config.risk_pct,
        shorts_enabled=config.shorts_enabled,
        confirmation_provider=detect_confirmations,
        min_rr=config.min_rr,
        now=now,
    )


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _trade_signal(result: Mapping[str, Any]) -> TradeSignal | None:
    trade = result.get("trade")
    if not isinstance(trade, Mapping):
        return None
    direction = trade.get("direction")
    if direction not in {"long", "short"}:
        return None
    entry = _as_float(trade.get("entry"))
    stop = _as_float(trade.get("sl"))
    raw_targets = trade.get("tp")
    if (
        entry is None
        or stop is None
        or not isinstance(raw_targets, Sequence)
        or isinstance(raw_targets, (str, bytes))
    ):
        return None
    target_values: list[float] = []
    for item in raw_targets:
        target = _as_float(item)
        if target is not None:
            target_values.append(target)
    targets = tuple(target_values)
    if not targets:
        return None
    metadata = trade.get("metadata")
    details = dict(metadata) if isinstance(metadata, Mapping) else {}
    raw_fractions = details.get("tp_fractions")
    fractions: tuple[float, ...] | None = None
    if isinstance(raw_fractions, Sequence) and not isinstance(raw_fractions, (str, bytes)):
        fraction_values: list[float] = []
        for item in raw_fractions:
            fraction = _as_float(item)
            if fraction is not None:
                fraction_values.append(fraction)
        if len(fraction_values) == len(targets):
            fractions = tuple(fraction_values)
    move_to_breakeven = bool(details.get("move_remaining_sl_to_entry_after_tp1")) or bool(
        details.get("save")
    )
    details["signal_entry"] = entry
    risk = result.get("risk")
    if isinstance(risk, Mapping) and risk.get("rr") is not None:
        details["planned_rr"] = risk["rr"]
    return TradeSignal(
        direction=direction,
        entry=entry,
        stop=stop,
        targets=targets,
        fractions=fractions,
        move_stop_to_breakeven=move_to_breakeven,
        metadata=details,
    )


def _risk_rejection(result: Mapping[str, Any], now: datetime) -> SetupRejection | None:
    if result.get("status") != "no_trade":
        return None
    reason = str(result.get("reason") or "unknown")
    signal = result.get("signal")
    metadata = signal.get("metadata") if isinstance(signal, Mapping) else None
    details = metadata if isinstance(metadata, Mapping) else {}
    risk = details.get("risk")
    rejected = reason in RISK_REASONS or (
        isinstance(risk, Mapping) and risk.get("accepted") is False
    )
    if not rejected:
        return None
    raw_rr = risk.get("rr") if isinstance(risk, Mapping) else details.get("rr")
    return SetupRejection(time=now, reason=reason, rr=_as_float(raw_rr))


def _split_metrics(
    trades: Sequence[SimulatedTrade], config: BacktestConfig, split_index: int
) -> dict[str, Any]:
    in_sample = [trade for trade in trades if trade.entry_index < split_index]
    out_of_sample = [trade for trade in trades if trade.entry_index >= split_index]
    return {
        "in_sample": summarize(in_sample, config.deposit),
        "out_of_sample": summarize(out_of_sample, config.deposit),
    }


def run_backtest(
    config: BacktestConfig, candles: Mapping[str, Sequence[Mapping[str, Any]]]
) -> BacktestResult:
    """Replay closed bars, log risk rejections, and simulate accepted signals."""
    frames = prepare_frames(config, candles)
    work = frames[config.timeframe]
    bars = len(work)
    if bars <= config.warmup_bars:
        empty = summarize([], config.deposit)
        empty.update(_split_metrics([], config, 0))
        empty["rejections"] = {}
        empty["no_trade_reasons"] = {}
        empty["bars"] = bars
        empty["evaluated_bars"] = 0
        empty["split_index"] = 0
        empty["split_time"] = None
        empty["walk_forward"] = []
        return BacktestResult(
            config=config,
            trades=[],
            rejections=[],
            metrics=empty,
            reason_counts={},
            bars=bars,
            evaluated_bars=0,
            split_index=0,
            split_time=None,
        )

    split_index = config.warmup_bars + int(
        (bars - config.warmup_bars) * config.in_sample_ratio
    )
    split_index = min(max(split_index, config.warmup_bars), bars - 1)
    split_time = bar_close(work[split_index]["timestamp"], config.timeframe)
    events: list[_SignalEvent] = []
    rejections: list[SetupRejection] = []
    reason_counts: Counter[str] = Counter()

    cache = FibDivReplayCache() if config.strategy == "fibdiv" else None
    for index in range(config.warmup_bars, bars):
        result = evaluate_bar(config, frames, index, cache)
        if result.get("status") == "trade":
            signal = _trade_signal(result)
            if signal is not None:
                now = bar_close(work[index]["timestamp"], config.timeframe)
                events.append(_SignalEvent(index=index, time=now, signal=signal))
            else:
                reason_counts["invalid_trade_payload"] += 1
            continue
        now = bar_close(work[index]["timestamp"], config.timeframe)
        reason = str(result.get("reason") or "unknown")
        reason_counts[reason] += 1
        rejection = _risk_rejection(result, now)
        if rejection is not None:
            rejections.append(rejection)

    trades: list[SimulatedTrade] = []
    blocked_until = -1
    last_attempted: tuple[object, ...] | None = None
    for event in events:
        if event.index <= blocked_until:
            continue
        key = event.signal.key()
        if key == last_attempted:
            continue
        last_attempted = key
        if event.index + 1 >= len(work):
            rejections.append(SetupRejection(time=event.time, reason="no_next_bar"))
            continue
        trade = simulate_trade(
            signal=event.signal,
            bars=work,
            signal_index=event.index,
            deposit=config.deposit,
            risk_pct=config.risk_pct,
            fee_rate=config.fee_rate,
            slippage_rate=config.slippage_rate,
        )
        if trade is None:
            rejections.append(
                SetupRejection(time=event.time, reason="entry_gap_invalid", rr=None)
            )
            continue
        trades.append(trade)
        blocked_until = trade.exit_index

    metrics = summarize(trades, config.deposit)
    metrics.update(_split_metrics(trades, config, split_index))
    metrics["split_index"] = split_index
    metrics["split_time"] = split_time.isoformat()
    metrics["bars"] = bars
    metrics["evaluated_bars"] = bars - config.warmup_bars
    metrics["rejections"] = dict(
        sorted(Counter(rejection.reason for rejection in rejections).items())
    )
    metrics["no_trade_reasons"] = dict(sorted(reason_counts.items()))
    metrics["walk_forward"] = walk_forward_metrics(
        trades,
        deposit=config.deposit,
        bars=work,
        timeframe=config.timeframe,
        start_index=config.warmup_bars,
        split_index=split_index,
        folds=config.walk_forward_folds,
    )
    return BacktestResult(
        config=config,
        trades=trades,
        rejections=rejections,
        metrics=metrics,
        reason_counts=dict(reason_counts),
        bars=bars,
        evaluated_bars=bars - config.warmup_bars,
        split_index=split_index,
        split_time=split_time,
    )
