"""Causal backtest engine for the project strategies."""

from app.backtest.engine import BacktestConfig, BacktestResult, evaluate_bar, run_backtest
from app.backtest.metrics import summarize
from app.backtest.simulation import SimulatedTrade, TradeSignal, simulate_trade
from app.backtest.walk_forward import walk_forward_metrics

__all__ = [
    "BacktestConfig",
    "BacktestResult",
    "SimulatedTrade",
    "TradeSignal",
    "evaluate_bar",
    "run_backtest",
    "simulate_trade",
    "summarize",
    "walk_forward_metrics",
]
