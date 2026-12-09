# Trade Scan

Python 3.12/FastAPI service for market analysis. It stores public OHLCV data and submits requests to an ARQ worker. FibDiv is enabled by default; a completed analysis can return `no_trade` with a reason when no valid setup is present. Results are analytics only, not financial advice.

## Start

From the project root, copy `.env.example` to `.env` once, then start the local stack with `docker compose up --build -d`. Apply the database schema with `docker compose exec api alembic upgrade head`. Open the web UI at `http://localhost:8080`; it calls the API through same-origin `/health`, `/symbols`, and `/analyze` routes served by Nginx. The API's port 8000 is bound to localhost for local diagnostics only. `docker compose ps` shows service health and `docker compose logs -f api worker` follows application logs. Stop the stack with `docker compose down`; this keeps the local `postgres_data` volume and its data. Do not add `-v` if you want to retain that data. Restart with `docker compose up -d`.

For a server trial, both web and API host ports are bound to loopback. The server `.env` must use a unique `POSTGRES_PASSWORD` matching the password in `DATABASE_URL`; do not reuse the development password. From your computer, open a private SSH tunnel with `ssh -L 8080:127.0.0.1:8080 deploy@148.253.210.198`, then visit `http://localhost:8080`.

## API

- `GET /health` — process and database availability.
- `GET /symbols` — cached symbols.
- `POST /analyze` — `{ "symbol": "BTC/USDT", "timeframe": "1h", "deposit": 1000, "risk_pct": 0.01, "strategy": "fibdiv", "save": false }`; a positive `deposit` is required for Risk Engine position sizing. Strategy defaults to `fibdiv` and may be `fib_reaction`. Save remains FibDiv-only. Returns a queued analysis ID and enqueues an ARQ task.
- `GET /analyze/{id}` — `queued`, `running`, `completed`, or `failed` analysis, including the persisted `save` option. FibDiv Save mode targets TP1 at 1R, TP2 at D, and moves the remaining stop to entry after TP1; the R:R gate always uses D.
- `GET /backtest/{symbol}` — latest persisted backtest metrics per `(strategy, timeframe)`. Accepts `BTC/USDT` and `BTC-USDT`; returns an empty list when no run exists.

## Web UI

`web/` is a dependency-free page served by the Compose `web` service on port 8080. It lets the user choose a symbol and FibDiv timeframe (1h–1w), submit an analysis with a deposit, watch `queued`/`running`, and read either the accepted trade (entry, stop, targets, R:R, position size) or the exact `no_trade` reason. The page polls `GET /analyze/{id}` and never sends orders. A topbar switch opens the backtest view. It shows the latest run per strategy/timeframe (from `GET /backtest/{symbol}`) and the best run by `expectancy_r`. From the same view you can start one backtest: the API queues it for the worker, the page shows a status banner with a timer, and the table refreshes when the run is saved. The page stays usable while the backtest runs.

Nginx serves static files and proxies only `/health`, `/symbols`, `/analyze`, `/analyze/{id}`, and `/backtest/` (history, `POST /backtest/jobs`, `GET /backtest/jobs/current`) to the API service. Hosted pages use relative root paths, so the browser makes same-origin requests. Opening the file directly is not supported for normal use; use the web service at `http://localhost:8080`.

The Save option is stored by migration `0002_analysis_save` (upgrade from `0001_stage1_mvp`). Run migrations through the project's normal migration process when deploying; migration files are not applied automatically by the application.

Strategy selection is persisted by migration `0003_analysis_strategy` (after `0002_analysis_save`); this migration has been created but not applied to a database. The API defaults to `fibdiv`, rejects unknown strategies, and allows Save only for FibDiv. The worker dispatches only `fibdiv` and `fib_reaction`, with the existing FibDiv Save path retained.

`fib_reaction` follows the stage 4 rules in [fib_reaction.md](fib_reaction.md): it detects a two-candle impulse, tracks its 0.5 boundary and refreshed Fibonacci grid, and evaluates the 0.382→0.236, 0.5→0.382, and 0.618→0.5 reactions. The Risk Engine applies `min_rr=3` by default, so low-RR base reactions are rejected; a confirmed break setup can pass when its final-target R:R meets the threshold. Shorts default to off and use mirrored price logic when enabled. The worker passes only closed candles to `fib_reaction` and supplies `app.patterns.confirmations.detect_confirmations` as the confirmation provider. That provider computes three flags from closed bars in long orientation (shorts use mirrored bars):
- `divergence`: bullish divergence on RSI(14) or the MACD line (12/26) between the last two confirmed swing lows within 60 bars, where the second low is lower in price and higher on the indicator;
- `support_test`: the latest bar's low lies within 0.5·ATR of a support level and closes above it. Levels are earlier confirmed swing lows, horizontal levels (two or more swing lows within tolerance, averaged), and the volume POC of the last 100 bars (24 price bins, bucketed by close);
- `reversal_pattern`: bullish engulfing, a bullish pin bar on the latest bar, or a double bottom (two confirmed lows within tolerance and a close above the neckline).

Without sufficient flags a break setup is withheld; the core does not fabricate confirmations. Indicators (`app/indicators/`) include ATR, EMA, Wilder RSI, and MACD.

Local behavior tests: `.venv/bin/pytest -q tests/test_fib_reaction.py tests/test_save_mode.py tests/test_worker.py`. Migration files are not applied automatically by the application.

## Backtest (stage 6)

`app.backtest` reuses the production strategies instead of a second implementation. `run_backtest(config, candles)` replays the working timeframe bar by bar. At the close of each bar it calls `fibdiv.analyze` or `fib_reaction.analyze` with only rows whose `bar_close` has passed; a partial daily, weekly, or monthly bar never enters a decision. `evaluate_bar` exposes the same decision for causality tests. When higher-timeframe candles are not supplied, the engine resamples them from the working rows, so long FibDiv histories need enough working bars. FibDiv reuses `FibDivReplayCache` during a run: the daily/HTF event replay advances only through newly closed daily bars, and each trend cutoff's rays are built once, so a long bar-by-bar backtest does not rescan the full history on every working bar.

FibDiv trendlines follow the spec's all-wick construction: the lower/upper convex hull is built over every closed candle wick of the trend timeframe, A is the start of the current move (a confirmed trend flip resets it, while a same-direction pullback keeps the original A), and each envelope edge is exposed only after its B pivot passes the three-candle rule. If no edge is available at the latest closed daily bar, the analysis returns `ray_unavailable` with the trend timeframe, direction, confirmed-extrema count, and closed-candle counts in `signal.metadata`; rays invalidated by a new extreme are removed during the daily replay instead of being reused.

Signals are generated at a closed bar and filled at the next bar's open with slippage. The engine keeps one simulated position per strategy, skips a repeated identical setup key, and checks the stop before any target when a single bar spans both levels. FibDiv Save mode exits half at TP1, moves the remaining stop to breakeven, and exits the rest at TP2. Fees and slippage use `DEFAULT_FEE_RATE` and `DEFAULT_SLIPPAGE_RATE`; `run_backtest` may override them, and the same values are passed to the FibDiv R:R gate.

Each run stores:

- winrate, profit factor, expectancy in R, net PnL and R, average win/loss R, max drawdown (amount and percent), and max losing streak;
- a UTC session split (`asia` 00–08, `london` 08–16, `new_york` 16–24);
- in-sample and out-of-sample metric blocks split by entry bar at `in_sample_ratio` (0.7 by default);
- an anchored multi-fold walk-forward block (`walk_forward_folds`, 3 by default): every fold reports metrics for all trades entered before its test block and for a non-overlapping out-of-sample block; set the value to 0 to disable it;
- counts of every `no_trade` reason and every Risk Engine rejection with time, reason, and R:R.

`run_stored_backtest(session, config, candle_limit=5000)` loads cached working-timeframe candles. For FibDiv it also loads any stored 1D, 1W, and 1M frames, so a short working window is not resampled into too few higher-timeframe bars; missing frames still fall back to resampling. It then runs the engine and writes one `backtest_runs` row plus its `backtest_trades`. Rejections are stored as JSONB on the run, because a rejected setup is not a trade. The schema is migration `0006_backtest` after `0005_news_sentiment`; apply it with `alembic upgrade head` before running stored backtests. `GET /backtest/{symbol}` returns the newest run per strategy and timeframe, plus `best`: the run with the highest `expectancy_r` among runs that contain at least one trade.

Example:

```python
from app.backtest import BacktestConfig, run_backtest

result = run_backtest(
    BacktestConfig(symbol="BTC/USDT", timeframe="1h", strategy="fib_reaction", deposit=1000),
    {"1h": hourly_rows},
)
print(result.metrics["winrate"], result.metrics["expectancy_r"])
```

For stored candles, run the CLI with the API's database configuration. In Compose: `docker compose exec api python -m app.backtest.cli --symbol BTC/USDT --timeframe 1h --strategy fib_reaction --candle-limit 5000 --walk-forward-folds 3`. From a host virtualenv use `.venv/bin/python -m app.backtest.cli ...` when its `DATABASE_URL` reaches the same database. The command reads the database, writes the run, and prints its metrics; it makes no exchange requests.

Backtests from the web UI: `POST /backtest/jobs` with `{"symbol", "timeframe", "strategy"}` queues one run for the worker and returns `202` with the job status. Allowed symbols are BTC/USDT, BNB/USDT, SOL/USDT, LINK/USDT, and TON/USDT; allowed timeframes are 1h, 1D, and 1W (the timeframes with stored candles). Each run uses deposit 10 000, risk 1%, 5000 stored bars, and 3 walk-forward folds. Only one backtest runs at a time: a second request gets `409` until the first finishes. Redis holds the job state (`GET /backtest/jobs/current` returns `idle`, `queued`, `running`, `completed`, or `failed`) and a lock that expires after the job timeout plus one minute. The worker stops a backtest after `BACKTEST_JOB_TIMEOUT_SECONDS` (1800 by default). Access is not authenticated yet, which is acceptable only while a single operator uses the service.

Limitations: the walk-forward report measures stability across sequential out-of-sample folds but does not optimize strategy parameters; fills use the next open rather than a limit order at the signal price; breakeven is activated on the bar after TP1; and there is no scheduled backtest job. Tests use synthetic bars and never read the database.

The worker fetches public OHLCV through ccxt, trying Binance, Bybit, then OKX. Stored candles are unique by symbol, timeframe, and timestamp; requests ask providers for data after the latest cached candle and upsert only new data. Exchange limits and transient retries are configurable. No exchange credentials are supported or needed.

## Checks

Create the local environment with Python 3.12 and the declared dev dependencies: `python3.12 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'`. From the project root, run `.venv/bin/python -m pytest -q -p no:cacheprovider`, `.venv/bin/python -m mypy app`, and `.venv/bin/ruff check .`. These same three commands run in GitHub Actions on every push and pull request (`.github/workflows/ci.yml`, Python 3.12). Migration files under `migrations/` are exempt from the `E501` and `I001` style rules to keep applied revisions unchanged.

## Configuration

All runtime settings are environment variables documented in `.env.example`. Compose's local PostgreSQL credentials are development defaults only; replace them for non-local use. `WEB_ORIGINS` controls which browser origins may call the API. No secrets or API keys are included.

The initial stage 7 web UI covers the scan-and-read flow, the backtest history screen, and starting a web backtest; charts remain out of scope.

## Confluence core (stage 5 start)

`app.confluence.evaluate_confluence(signal, context, config)` is a pure, deterministic
scorer and is not wired into strategy/API outputs. The caller supplies the existing
`StrategySignal` and a `ConfluenceContext`: strategy weights; already computed
direction-aligned indicator evidence (0..1) and its weights; optional `trend_bias`
(`buy`, `sell`, `neutral`); optional `news_risk` (`low`, `medium`, `high`) and whether
the signal is inside the event window; young-asset and near-trendline flags; known
contradictions; and optional precomputed R:R. If R:R is omitted, it is calculated from
entry, stop, and final target when those levels exist. Missing evidence is left unknown
and contributes no fabricated indicator or news data. The default hard filters are
FibDiv bias conflict, R:R below 3, and high news risk in an event window. Weights and
penalties are caller-configurable. No news, macro, derivatives, or other provider sources
are currently connected; this module makes no network calls and does not alter public
FibDiv or fib_reaction outputs.

### News and macro context (stage 5 continuation)

`app.news.aggregate_news_context(news, macro, now=..., config=...)` accepts only explicitly
provided `NewsItem` and `MacroEvent` values. It performs no fetching, deduplication, or
sentiment inference. News items carry a provider-assigned impact and optional explicit bias;
freshness defaults to six hours. Risk is the source-weighted mean impact (low/medium/high
thresholds are configurable). Aggregation votes source-weighted `buy` and `sell` evidence;
a tie, or exclusively known neutral evidence, yields neutral bias, while unknown evidence
does not create a bias.
Macro events are considered in the inclusive configurable before/after window. Events are
returned in stable timestamp/source/id order. Empty or stale news has unknown (`None`) risk,
and no macro events has an unknown window. Timestamps must be timezone-aware.

`to_confluence_context` adapts the result to the existing hard news filter. Only high risk
combined with a known active macro window rejects a signal; unknown risk never becomes low.
The worker can opt into RSS with `NEWS_RSS_URLS` (JSON URL list) and GDELT with
`NEWS_GDELT_URL`; both default to disabled. `NEWS_TIMEOUT_SECONDS`,
`NEWS_FRESHNESS_HOURS`, and `NEWS_MAX_ITEMS` configure provider limits. It aggregates
configured sources against one analysis timestamp and returns confluence results plus
source freshness/errors. The worker infers directional bias from article sentiment, but
does not infer impact, so risk remains unknown without explicit impact evidence. High
risk rejects only in a known macro event window.
FibDiv bias and final-target R:R hard gates remain active, including Save mode.

News persistence uses the `news_items` table created by migration `0004_news_items`;
the migration is reversible and must be applied explicitly. `item_id` is the unique
provider stable id (the RSS/GDELT adapters derive it from normalized URL and title),
and the table stores source, title, summary, URL, publication time, nullable impact/bias,
sentiment score, source provenance, and sentiment provenance. Source provenance remains
`feed`, `gdelt`, or a provider identifier; successful VADER classification has separate
`vaderSentiment/3.3.2` sentiment provenance. Reads include only the configured freshness window and at most
`NEWS_MAX_ITEMS`; records older than 30 days are pruned by the worker. Fresh cache
entries are reused and newly fetched entries are stored once.

The optional macro calendar lives in `config/macro_events.yaml`. To avoid a YAML
dependency, the loader accepts the JSON-compatible YAML 1.2 subset: a JSON object
with exactly an `events` array; each event has `id`, `name`, `occurs_at` (ISO-8601
with timezone), `source`, and `impact` (`low`, `medium`, or `high`). The shipped
calendar is empty; add no dates unless they are intentionally maintained. Events
flow into the same NewsContext and the existing high-impact event-window hard filter.
RSS and GDELT items retain their title and summary and receive deterministic local
VADER sentiment (`vaderSentiment==3.3.2`) from the joined text. Compound scores at or
above `0.05` map to `buy`, scores at or below `-0.05` map to `sell`, and values between
them map to `neutral`; empty text or an unavailable classifier stays unknown. The raw
compound score and `vaderSentiment/3.3.2` sentiment provenance are carried through aggregation,
confluence, worker output, and the persistent news cache, separately from source provenance.
Cached items without bias are
classified when reused. Run `.venv/bin/python -m pip install vaderSentiment==3.3.2`
inside the project environment to install the declared dependency.

Sentiment is directional evidence only: it never supplies article importance or
`news_risk`. Risk remains unknown without explicit impact data, while macro-event impact
continues to drive the separate event-window filter. The reversible migration
`0005_news_sentiment` adds cached summaries, sentiment scores, and sentiment provenance; it has not been applied.

Remaining stage 5 work includes macro-calendar date providers. No real or stale calendar
dates are bundled.
