"""Run a backtest over stored candles.

Example:
    python -m app.backtest.cli --symbol BTC/USDT --timeframe 1h --strategy fib_reaction
"""

import argparse
import json
from collections.abc import Sequence

from app.backtest.engine import BacktestConfig
from app.backtest.store import run_stored_backtest
from app.db import SessionLocal


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a causal backtest over cached candles")
    parser.add_argument("--symbol", required=True, help="BASE/QUOTE, for example BTC/USDT")
    parser.add_argument("--timeframe", required=True, help="working timeframe, for example 1h")
    parser.add_argument(
        "--strategy", choices=("fibdiv", "fib_reaction"), default="fibdiv"
    )
    parser.add_argument("--deposit", type=float, default=10_000)
    parser.add_argument("--risk-pct", type=float, default=0.01)
    parser.add_argument("--warmup-bars", type=int, default=2)
    parser.add_argument("--in-sample-ratio", type=float, default=0.7)
    parser.add_argument("--walk-forward-folds", type=int, default=3)
    parser.add_argument("--candle-limit", type=int, default=5000)
    parser.add_argument("--save", action="store_true", help="FibDiv Save mode")
    parser.add_argument("--shorts", action="store_true", help="enable fib_reaction shorts")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = BacktestConfig(
        symbol=args.symbol,
        timeframe=args.timeframe,
        strategy=args.strategy,
        deposit=args.deposit,
        risk_pct=args.risk_pct,
        save=args.save,
        shorts_enabled=args.shorts,
        warmup_bars=args.warmup_bars,
        in_sample_ratio=args.in_sample_ratio,
        walk_forward_folds=args.walk_forward_folds,
    )
    with SessionLocal() as session:
        run = run_stored_backtest(session, config, candle_limit=args.candle_limit)
    print(
        json.dumps(
            {
                "id": str(run.id),
                "symbol": run.symbol,
                "timeframe": run.timeframe,
                "strategy": run.strategy,
                "metrics": run.metrics,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
