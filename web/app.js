"use strict";

const API_META = document.querySelector('meta[name="trade-scan-api"]');
const API_OVERRIDE = API_META ? API_META.getAttribute("content").trim() : "";
// Hosted pages use the web service as a same-origin gateway to the API.
const API_BASE = window.location.protocol === "file:"
  ? API_OVERRIDE || detectApiBase()
  : "";

const $ = (id) => document.getElementById(id);
const form = $("scan-form");
const symbolSelect = $("symbol");
const depositInput = $("deposit");
const runButton = $("run-button");
const formError = $("form-error");
const stage = $("stage");
const announcer = $("announcer");
const skipLink = document.querySelector(".skip-link");
const viewTabs = Array.from(document.querySelectorAll("[data-view-target]"));
const historyView = $("history-view");
const historyForm = $("history-form");
const historySymbol = $("history-symbol");
const historySubmit = $("history-submit");
const historyError = $("history-error");
const historyStatus = $("history-status");
const historyBest = $("history-best");
const historyRuns = $("history-runs");
const historyEmpty = $("history-empty");
const historyEmptyCopy = $("history-empty-copy");
const historyBody = $("history-body");
const historySymbols = $("history-symbols");
const backtestForm = $("backtest-form");
const backtestSubmit = $("backtest-submit");
const backtestError = $("backtest-error");
const backtestStrategy = $("backtest-strategy");
const backtestTimeframe = $("backtest-timeframe");
const backtestJob = $("backtest-job");
const backtestJobText = $("backtest-job-text");
const backtestJobTimer = $("backtest-job-timer");
const BACKTEST_SYMBOLS = ["BTC/USDT", "BNB/USDT", "SOL/USDT", "LINK/USDT", "TON/USDT"];
const BACKTEST_POLL_MS = 3000;
let backtestPollTimer = null;
let backtestTimerId = null;
let backtestStartedAt = null;

const states = Array.from(document.querySelectorAll(".state[data-state]"));
const verdict = $("verdict");
const tradeBody = $("trade-body");
const rejectBody = $("reject-body");
const errorBody = $("error-body");
const reasonsBlock = $("reasons-block");
const newsBlock = $("news-block");

let busy = false;
let scanToken = 0;
let scanController = null;
let elapsedTimer = null;
let scanStartedAt = 0;
let currentStatus = "queued";
let lastScan = null;
let activeView = "scan";
let scanStateName = "idle";
let historyController = null;
let historyToken = 0;
let historyLoaded = false;
let historyLoading = false;
let historyTouched = false;

const REASONS = {
  rr_below_minimum: {
    title: "R:R ниже минимума",
    copy: "Соотношение риска и прибыли меньше 3:1. Такой сетап отклоняется до расчёта позиции.",
  },
  risk_rejected: {
    title: "Риск-фильтр отклонил сетап",
    copy: "Сделка не прошла проверку Risk Engine: уровни или соотношение риска и прибыли не сложились.",
  },
  invalid_risk_inputs: {
    title: "Некорректные параметры риска",
    copy: "Risk Engine получил нулевые или отрицательные уровни. Проверьте депозит и параметры сетапа.",
  },
  invalid_stop_distance: {
    title: "Стоп совпал с входом",
    copy: "Дистанция до стопа равна нулю, поэтому размер позиции и R:R посчитать нельзя.",
  },
  invalid_trade_levels: {
    title: "Уровни сделки не сходятся",
    copy: "Цель или стоп оказались не с той стороны от входа. Сетап отклонён.",
  },
  deposit_required: {
    title: "Нужен депозит",
    copy: "Укажите депозит больше нуля — от него считается размер позиции и сумма риска.",
  },
  worker_timeframe_below_1h: {
    title: "Таймфрейм меньше 1h",
    copy: "FibDiv анализирует закрытые свечи от 1h и выше. Выберите старший таймфрейм.",
  },
  strategy_not_enabled: {
    title: "Стратегия не включена",
    copy: "Для этого рынка нет активной стратегии. Сетап не выдумывается.",
  },
  no_setup: {
    title: "Сетап не найден",
    copy: "На закрытых свечах нет структуры, которая проходит правила FibDiv.",
  },
  no_trade: {
    title: "Сделка не найдена",
    copy: "На выбранном рынке и таймфрейме нет сетапа, который проходит правила.",
  },
  fibdiv_bias_conflict: {
    title: "Направление против зоны",
    copy: "Сетап идёт против зоны Buy/Sell, поэтому жёсткий фильтр его отклонил.",
  },
  high_news_risk_in_event_window: {
    title: "Высокий новостной риск",
    copy: "Рядом макро-событие с высоким риском. В таком окне сделка отклоняется.",
  },
  entry_near_active_it: {
    title: "Вход рядом с активным уровнем",
    copy: "Цена входа слишком близко к действующему уровню ИТ. Риск не оправдан.",
  },
  target_unavailable: {
    title: "Нет финальной цели",
    copy: "Сетка Фибоначчи не даёт цель, от которой можно посчитать R:R.",
  },
  grid_invalidated: {
    title: "Сетка инвалидирована",
    copy: "Цена сломала рабочую сетку Фибоначчи, сетап больше недействителен.",
  },
  grid_complete: {
    title: "Сетка уже отработана",
    copy: "Движение по текущей сетке завершено. Нужна новая структура.",
  },
  impulse_invalid: {
    title: "Импульс невалиден",
    copy: "Две свечи не образуют импульс по правилам FibDiv.",
  },
  impulse_not_confirmed: {
    title: "Импульс не подтверждён",
    copy: "Для входа не хватает подтверждающей закрытой свечи.",
  },
  ray_unavailable: {
    title: "Нет линий тренда",
    copy: "На старшем таймфрейме пока нет истинной трендовой линии (ИТ): выпуклая огибающая проходит по теням, но ближайшая точка B ещё не подтверждена правилом трёх свечей или история слишком короткая. Это штатный отказ стратегии, а не сбой.",
  },
  confirmed_bias_unavailable: {
    title: "Нет подтверждённой зоны",
    copy: "Старший тренд определён, но дневная зона Buy/Sell не подтверждена или не совпала с ним. FibDiv не входит без подтверждённой зоны — это штатный отказ стратегии, а не сбой.",
  },
  correction_unavailable: {
    title: "Нет корректной коррекции",
    copy: "После импульса не сформировалась коррекция, допустимая правилами.",
  },
  working_impulse_unavailable: {
    title: "Нет рабочего импульса",
    copy: "На выбранном таймфрейме не найдена структура для расчёта сетки.",
  },
  countertrend_ray_breakout_unavailable: {
    title: "Нет подтверждения пробоя",
    copy: "Контртрендовый сценарий требует закрытой свечи подтверждения, её нет.",
  },
  impulse_unavailable: {
    title: "Нет импульса для сетки",
    copy: "На выбранном таймфрейме не нашлось двух свечей, образующих импульс. FibReaction не строит сетку без него.",
  },
  break_confirmation_required: {
    title: "Пробой не подтверждён",
    copy: "Сетка построена, но пробой не получил нужного числа подтверждений. FibReaction не входит без них.",
  },
  no_entry: {
    title: "Нет точки входа",
    copy: "Сетка есть, но цена не дала вход по правилам реакции. Сделка не открывается.",
  },
  young_asset_penalty: {
    title: "Молодой актив",
    copy: "Истории инструмента мало, поэтому итоговый скор снижен.",
  },
  near_trendline_penalty: {
    title: "Близко к трендовой",
    copy: "Вход находится близко к трендовой линии, поэтому итоговый скор снижен.",
  },
  evidence_scored: {
    title: "Скор посчитан",
    copy: "Confluence собрал подтверждения и штрафы в итоговую оценку.",
  },
  "three_candle correction confirmed": {
    title: "Коррекция по трём свечам подтверждена",
    copy: "Структура ABCD подтвердила коррекцию правилом трёх свечей.",
  },
  "aggressive correction confirmed": {
    title: "Агрессивная коррекция подтверждена",
    copy: "Структура ABCD подтвердила агрессивный вариант коррекции.",
  },
};

const STATUS_LABELS = {
  queued: "В очереди",
  running: "Считаем закрытые свечи",
};

const SYMBOL_PATTERN = /^[A-Z0-9]{1,20}\/[A-Z0-9]{1,20}$/;

const NEWS_LABELS = {
  low: "низкий",
  medium: "средний",
  high: "высокий",
  buy: "покупательский",
  sell: "продажный",
  neutral: "нейтральный",
  fresh: "свежие",
  stale: "устаревшие",
  unknown: "нет данных",
};

function detectApiBase() {
  return "http://localhost:8000";
}

function setText(id, value) {
  const node = $(id);
  if (node) node.textContent = value;
}

function showState(name) {
  scanStateName = name;
  for (const node of states) {
    node.hidden = activeView !== "scan" || node.dataset.state !== name;
  }
  stage.setAttribute("aria-busy", activeView === "scan" && name === "running" ? "true" : "false");
}

function revealOnMobile(node) {
  if (!node || !window.matchMedia("(max-width: 920px)").matches) return;
  const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  window.requestAnimationFrame(() => {
    node.scrollIntoView({ behavior, block: "start" });
  });
}

function announce(message) {
  announcer.textContent = "";
  window.setTimeout(() => {
    announcer.textContent = message;
  }, 30);
}

function setApiState(state, label) {
  const node = $("api-state");
  node.dataset.state = state;
  setText("api-label", label);
}

function setBusy(value) {
  busy = value;
  runButton.disabled = value;
  runButton.textContent = value ? "Анализ идёт…" : "Запустить анализ";
  for (const control of form.querySelectorAll("select, input")) {
    control.disabled = value;
  }
}

function showFormError(message) {
  formError.textContent = message;
  formError.hidden = false;
}

function clearFormError() {
  formError.hidden = true;
  formError.textContent = "";
}

function numberOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function formatPrice(value) {
  const number = numberOrNull(value);
  if (number === null) return "—";
  const magnitude = Math.abs(number);
  const digits = magnitude >= 1000 ? 2 : magnitude >= 10 ? 3 : magnitude >= 1 ? 4 : 6;
  return number.toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
  });
}

function formatAmount(value) {
  const number = numberOrNull(value);
  if (number === null) return "—";
  return number.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function formatSize(value) {
  const number = numberOrNull(value);
  if (number === null) return "—";
  return number.toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 4,
  });
}

function formatPercent(level, entry) {
  const target = numberOrNull(level);
  const base = numberOrNull(entry);
  if (target === null || base === null || base === 0) return "";
  const percent = ((target - base) / base) * 100;
  const sign = percent < 0 ? "−" : "+";
  return `${sign}${Math.abs(percent).toFixed(2)}%`;
}

function formatTimestamp(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const stamp = new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  }).format(date);
  return `${stamp} UTC`;
}

function formatHistoryTimestamp(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const stamp = new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  }).format(date);
  return `${stamp} UTC`;
}

function formatTrendTimeframe(value) {
  const raw = String(value || "").toUpperCase();
  if (raw === "1M") return "1M (месяц)";
  if (raw === "1W") return "1W (неделя)";
  return raw || "—";
}

function formatZone(value) {
  const zone = String(value || "").toLowerCase();
  if (zone === "buy") return "Buy (покупка)";
  if (zone === "sell") return "Sell (продажа)";
  return "не определена";
}

function normalizeSymbol(value) {
  const raw = String(value || "").trim().toUpperCase().replaceAll(" ", "");
  if (!raw) return "";
  return raw.includes("/") ? raw : raw.replaceAll("-", "/");
}

function strategyLabel(value) {
  if (value === "fibdiv") return "FibDiv";
  if (value === "fib_reaction") return "FibReaction";
  return value ? String(value) : "—";
}

function formatDecimal(value, digits = 2) {
  const number = numberOrNull(value);
  return number === null ? "—" : number.toFixed(digits);
}

function formatSignedDecimal(value, digits = 2) {
  const number = numberOrNull(value);
  if (number === null) return "—";
  const sign = number > 0 ? "+" : number < 0 ? "−" : "";
  return `${sign}${Math.abs(number).toFixed(digits)}`;
}

function formatSignedAmount(value) {
  const number = numberOrNull(value);
  if (number === null) return "—";
  const sign = number > 0 ? "+" : number < 0 ? "−" : "";
  return `${sign}${formatAmount(Math.abs(number))}`;
}

function formatRatioPercent(value, digits = 1) {
  const number = numberOrNull(value);
  return number === null ? "—" : `${(number * 100).toFixed(digits)}%`;
}

function formatInteger(value) {
  const number = numberOrNull(value);
  return number === null ? "—" : Math.trunc(number).toLocaleString("en-US");
}

function formatDrawdown(metrics) {
  const amount = numberOrNull(metrics.max_drawdown);
  const percent = numberOrNull(metrics.max_drawdown_pct);
  if (amount === null) return "—";
  return percent === null
    ? formatAmount(amount)
    : `${formatAmount(amount)} (${(percent * 100).toFixed(1)}%)`;
}

function applyValueTone(node, value) {
  const number = numberOrNull(value);
  node.classList.toggle("value-pos", number !== null && number > 0);
  node.classList.toggle("value-neg", number !== null && number < 0);
}

function syncHistorySymbols() {
  const known = new Set(Array.from(historySymbols.options, (option) => option.value));
  for (const option of symbolSelect.options) {
    if (!option.value || known.has(option.value)) continue;
    const item = document.createElement("option");
    item.value = option.value;
    historySymbols.append(item);
    known.add(option.value);
  }
}

function setView(name, announceChange = true) {
  const next = name === "history" ? "history" : "scan";
  activeView = next;
  document.body.dataset.view = next;

  for (const tab of viewTabs) {
    const active = tab.dataset.viewTarget === next;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-pressed", active ? "true" : "false");
  }

  historyView.hidden = next !== "history";
  if (skipLink) {
    skipLink.href = next === "history" ? "#history-form" : "#scan-form";
    skipLink.textContent = next === "history" ? "Перейти к форме истории" : "Перейти к форме";
  }
  if (next === "history") {
    for (const node of states) node.hidden = true;
    stage.setAttribute("aria-busy", "false");
    if (!historyLoaded && !historyTouched) {
      historySymbol.value = normalizeSymbol(symbolSelect.value || "BTC/USDT");
    }
    if (!historyLoaded && !historyLoading) void loadHistory();
    revealOnMobile(historyView);
  } else {
    showState(scanStateName);
  }
  if (announceChange) {
    announce(next === "history" ? "Открыта история бэктестов" : "Открыт скан");
  }
}

function appendRunCell(row, text, className = "", tone) {
  const cell = document.createElement("td");
  if (className) cell.className = className;
  cell.textContent = text;
  if (tone !== undefined) applyValueTone(cell, tone);
  row.append(cell);
  return cell;
}

function buildRunRow(run, isBest) {
  const metrics = run.metrics && typeof run.metrics === "object" ? run.metrics : {};
  const row = document.createElement("tr");
  if (isBest) row.classList.add("is-best");

  const strategy = document.createElement("td");
  strategy.textContent = strategyLabel(run.strategy);
  if (isBest) {
    const mark = document.createElement("span");
    mark.className = "best-mark";
    mark.textContent = "best";
    strategy.append(mark);
  }
  row.append(strategy);

  appendRunCell(row, run.timeframe || "—");
  appendRunCell(row, formatInteger(metrics.trades), "is-num");
  appendRunCell(row, formatRatioPercent(metrics.winrate), "is-num");
  appendRunCell(row, formatDecimal(metrics.profit_factor), "is-num");
  appendRunCell(row, formatSignedDecimal(metrics.expectancy_r), "is-num", metrics.expectancy_r);
  appendRunCell(row, formatSignedAmount(metrics.net_pnl), "is-num", metrics.net_pnl);
  appendRunCell(row, formatDrawdown(metrics), "is-num");
  appendRunCell(row, formatHistoryTimestamp(run.created_at) || "—");
  return row;
}

function renderBest(run, symbol) {
  const metrics = run.metrics && typeof run.metrics === "object" ? run.metrics : {};
  setText("best-symbol", symbol);
  setText("best-tf", run.timeframe || "—");
  setText("best-strategy", strategyLabel(run.strategy));

  setText("best-expectancy", formatSignedDecimal(metrics.expectancy_r));
  applyValueTone($("best-expectancy"), metrics.expectancy_r);
  setText("best-winrate", formatRatioPercent(metrics.winrate));
  setText("best-pf", formatDecimal(metrics.profit_factor));
  setText("best-trades", formatInteger(metrics.trades));
  setText("best-drawdown", formatDrawdown(metrics));
  setText("best-pnl", formatSignedAmount(metrics.net_pnl));
  applyValueTone($("best-pnl"), metrics.net_pnl);
}

function renderHistory(payload, requestedSymbol) {
  const symbol = typeof payload.symbol === "string" && payload.symbol ? payload.symbol : requestedSymbol;
  const runs = Array.isArray(payload.runs) ? payload.runs.slice() : [];
  const best = payload.best && typeof payload.best === "object" ? payload.best : null;
  runs.sort((left, right) => {
    const leftTime = new Date(left.created_at).getTime() || 0;
    const rightTime = new Date(right.created_at).getTime() || 0;
    return rightTime - leftTime;
  });

  historyError.hidden = true;
  historyStatus.hidden = false;
  historyStatus.textContent = runs.length === 0
    ? `Для ${symbol} сохранённых прогонов нет.`
    : `Сохранённых прогонов: ${runs.length}. Лучший выбран по expectancy_r.`;

  historyBody.replaceChildren();
  for (const run of runs) {
    historyBody.append(buildRunRow(run, best !== null && run.id === best.id));
  }
  historyRuns.hidden = runs.length === 0;
  historyEmpty.hidden = runs.length !== 0;
  if (runs.length === 0) {
    historyEmptyCopy.textContent = `Для ${symbol} в базе нет ни одного бэктеста.`;
  }

  if (best !== null) {
    renderBest(best, symbol);
    historyBest.hidden = false;
  } else {
    historyBest.hidden = true;
  }
  if (runs.length > 0 && best === null) {
    historyStatus.textContent = `Сохранённых прогонов: ${runs.length}. Ни в одном нет сделок, поэтому лучший прогон не выбран.`;
  }
}

async function loadHistory(event) {
  if (event) event.preventDefault();
  const symbol = normalizeSymbol(historySymbol.value || symbolSelect.value);
  historyError.hidden = true;
  if (!symbol || !SYMBOL_PATTERN.test(symbol)) {
    historyError.textContent = "Укажите рынок в формате BTC/USDT.";
    historyError.hidden = false;
    historySymbol.focus();
    return;
  }

  historySymbol.value = symbol;
  historyTouched = true;
  historyToken += 1;
  const token = historyToken;
  if (historyController) historyController.abort();
  historyController = new AbortController();
  historyLoading = true;
  historySubmit.disabled = true;
  historyStatus.textContent = `Загружаем прогоны ${symbol}…`;
  historyStatus.hidden = false;
  historyBest.hidden = true;
  historyRuns.hidden = true;
  historyEmpty.hidden = true;

  try {
    const response = await fetch(`${API_BASE}/backtest/${symbol}`, {
      cache: "no-store",
      signal: historyController.signal,
    });
    if (!response.ok) throw new Error(await readApiError(response));
    const payload = await response.json();
    if (token !== historyToken) return;
    if (!payload || !Array.isArray(payload.runs)) {
      throw new Error("API вернул неожиданный ответ.");
    }
    renderHistory(payload, symbol);
    historyLoaded = true;
  } catch (error) {
    if (error.name === "AbortError" || token !== historyToken) return;
    historyStatus.hidden = true;
    historyBest.hidden = true;
    historyRuns.hidden = true;
    historyEmpty.hidden = true;
    historyError.textContent = `Не удалось загрузить историю: ${error.message || "неизвестная ошибка"}`;
    historyError.hidden = false;
  } finally {
    if (token === historyToken) {
      historySubmit.disabled = false;
      historyLoading = false;
    }
  }
}

function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const minutes = String(Math.floor(total / 60)).padStart(2, "0");
  const seconds = String(total % 60).padStart(2, "0");
  return `${minutes}:${seconds}`;
}

function updateBacktestTimer() {
  if (backtestStartedAt === null) return;
  backtestJobTimer.textContent = formatElapsed(Date.now() - backtestStartedAt);
}

function stopBacktestTimer() {
  if (backtestTimerId !== null) window.clearInterval(backtestTimerId);
  backtestTimerId = null;
}

function setBacktestActive(active) {
  backtestSubmit.disabled = active;
}

function backtestLabel(job) {
  return `${job.symbol} ${job.timeframe} · ${strategyLabel(job.strategy)}`;
}

function renderBacktestJob(job) {
  const started = Date.parse(job.started_at || job.queued_at);
  backtestStartedAt = Number.isNaN(started) ? Date.now() : started;
  backtestJob.hidden = false;
  backtestJob.dataset.state = job.state;
  backtestJobText.textContent = job.state === "queued"
    ? `Бэктест ${backtestLabel(job)} в очереди. Страница доступна, результат появится здесь.`
    : `Идёт бэктест ${backtestLabel(job)}. Страница доступна, результат появится здесь.`;
  updateBacktestTimer();
  if (backtestTimerId === null) backtestTimerId = window.setInterval(updateBacktestTimer, 1000);
}

function finishBacktestJob(job) {
  stopBacktestTimer();
  backtestStartedAt = null;
  setBacktestActive(false);
  backtestJob.hidden = false;
  backtestJobTimer.textContent = "";
  if (job.state === "completed") {
    backtestJob.dataset.state = "completed";
    backtestJobText.textContent = `Бэктест ${backtestLabel(job)} завершён. Прогон сохранён, таблица обновлена.`;
    historySymbol.value = job.symbol;
    void loadHistory();
  } else {
    backtestJob.dataset.state = "failed";
    backtestJobText.textContent = `Бэктест ${backtestLabel(job)} завершился ошибкой: ${job.error || "неизвестная причина"}.`;
  }
}

function pollBacktestJob() {
  backtestPollTimer = window.setTimeout(async () => {
    backtestPollTimer = null;
    try {
      const response = await fetch(`${API_BASE}/backtest/jobs/current`, { cache: "no-store" });
      if (!response.ok) throw new Error(await readApiError(response));
      const job = await response.json();
      if (job.state === "queued" || job.state === "running") {
        renderBacktestJob(job);
        pollBacktestJob();
      } else if (job.state === "completed" || job.state === "failed") {
        finishBacktestJob(job);
      } else {
        stopBacktestTimer();
        backtestStartedAt = null;
        backtestJob.hidden = true;
        setBacktestActive(false);
      }
    } catch (error) {
      pollBacktestJob();
    }
  }, BACKTEST_POLL_MS);
}

async function checkBacktestJob() {
  try {
    const response = await fetch(`${API_BASE}/backtest/jobs/current`, { cache: "no-store" });
    if (!response.ok) return;
    const job = await response.json();
    if (job.state === "queued" || job.state === "running") {
      setBacktestActive(true);
      renderBacktestJob(job);
      if (backtestPollTimer === null) pollBacktestJob();
    } else {
      setBacktestActive(false);
    }
  } catch (error) {
    setBacktestActive(false);
  }
}

async function startBacktestJob(event) {
  event.preventDefault();
  backtestError.hidden = true;
  const symbol = normalizeSymbol(historySymbol.value || symbolSelect.value);
  if (!SYMBOL_PATTERN.test(symbol) || !BACKTEST_SYMBOLS.includes(symbol)) {
    backtestError.textContent = `Бэктест доступен для ${BACKTEST_SYMBOLS.join(", ")}.`;
    backtestError.hidden = false;
    historySymbol.focus();
    return;
  }
  historySymbol.value = symbol;
  setBacktestActive(true);
  try {
    const response = await fetch(`${API_BASE}/backtest/jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      cache: "no-store",
      body: JSON.stringify({
        symbol,
        timeframe: backtestTimeframe.value,
        strategy: backtestStrategy.value,
      }),
    });
    if (response.status === 409) {
      backtestError.textContent = "Бэктест уже идёт. Страница покажет результат, когда он закончится.";
      backtestError.hidden = false;
      setBacktestActive(false);
      await checkBacktestJob();
      return;
    }
    if (!response.ok) throw new Error(await readApiError(response));
    const job = await response.json();
    renderBacktestJob(job);
    if (backtestPollTimer === null) pollBacktestJob();
  } catch (error) {
    setBacktestActive(false);
    backtestError.textContent = `Не удалось запустить бэктест: ${error.message || "неизвестная ошибка"}`;
    backtestError.hidden = false;
  }
}

function reasonInfo(code) {
  if (code && REASONS[code]) return REASONS[code];
  const raw = String(code || "no_trade");
  if (raw.startsWith("contradiction:")) {
    const label = raw.slice("contradiction:".length).replaceAll("_", " ");
    return {
      title: `Противоречие: ${label}`,
      copy: "Confluence нашёл противоречие в подтверждениях. Итоговый скор снижен; проверьте, что спорит с сетапом.",
    };
  }
  const readable = raw.includes(" ") ? raw : raw.replaceAll("_", " ");
  return {
    title: readable.charAt(0).toUpperCase() + readable.slice(1),
    copy: "Это штатный отказ стратегии, а не сбой. Для кода пока нет подробного русского описания — смотрите технический код причины.",
  };
}

function collectReasons(...groups) {
  const seen = new Set();
  const result = [];
  for (const group of groups) {
    if (!Array.isArray(group)) continue;
    for (const item of group) {
      if (typeof item !== "string" || seen.has(item)) continue;
      seen.add(item);
      result.push(item);
    }
  }
  return result;
}

function renderReasons(reasons, fallbackCode) {
  const list = $("reason-list");
  list.replaceChildren();

  const codes = collectReasons(reasons);
  if (codes.length === 0 && fallbackCode) codes.push(fallbackCode);
  if (codes.length === 0) {
    const item = document.createElement("li");
    item.textContent = "Скан не вернул дополнительных пояснений.";
    list.append(item);
    return;
  }

  for (const code of codes) {
    const item = document.createElement("li");
    item.textContent = reasonInfo(code).title;
    if (code === fallbackCode) item.classList.add("is-failed");
    list.append(item);
  }
}

function clearNews() {
  newsBlock.hidden = true;
  for (const id of ["news-risk-wrap", "news-bias-wrap", "news-freshness-wrap", "news-count-wrap"]) {
    $(id).hidden = true;
  }
}

function renderNews(news) {
  clearNews();
  if (!news || typeof news !== "object") return;

  let shown = false;
  if (news.risk) {
    setText("news-risk", NEWS_LABELS[news.risk] || news.risk);
    $("news-risk-wrap").hidden = false;
    shown = true;
  }
  if (news.bias) {
    setText("news-bias", NEWS_LABELS[news.bias] || news.bias);
    $("news-bias-wrap").hidden = false;
    shown = true;
  }
  if (news.freshness && news.freshness !== "unknown") {
    setText("news-freshness", NEWS_LABELS[news.freshness] || news.freshness);
    $("news-freshness-wrap").hidden = false;
    shown = true;
  }
  if (Array.isArray(news.items) && news.items.length > 0) {
    setText("news-count", String(news.items.length));
    $("news-count-wrap").hidden = false;
    shown = true;
  }
  newsBlock.hidden = !shown;
}

function prepareVerdict(kind, tag) {
  verdict.className = `verdict verdict--${kind}`;
  setText("verdict-tag", tag);
  tradeBody.hidden = kind !== "trade";
  rejectBody.hidden = kind !== "reject";
  errorBody.hidden = kind !== "error";
  reasonsBlock.hidden = kind === "error";
  if (kind === "error") clearNews();
}

function setMetric(id, value, visible = true) {
  const node = $(id);
  const wrapper = node.closest(".metric");
  wrapper.hidden = !visible || value === null || value === undefined || value === "";
  if (visible) node.textContent = value;
}

function levelRow(rowId, valueId, distId, level, entry) {
  const row = $(rowId);
  const value = numberOrNull(level);
  row.hidden = value === null;
  if (value === null) return;
  setText(valueId, formatPrice(value));
  setText(distId, entry === null ? "" : formatPercent(value, entry));
}

function setVerdictMarket(symbol, timeframe) {
  setText("verdict-symbol", symbol || "—");
  setText("verdict-tf", timeframe || "—");
}

function renderTrade(payload) {
  const result = payload.result;
  const trade = result.trade;
  const risk = trade.risk || result.risk || {};
  const direction = String(trade.direction || "").toLowerCase();
  const entry = numberOrNull(trade.entry);
  const targets = Array.isArray(trade.tp) ? trade.tp : [];

  prepareVerdict("trade", "Сделка");
  setVerdictMarket(payload.symbol, payload.timeframe);
  setText("verdict-time", formatTimestamp(payload.created_at));
  setText("verdict-title", direction === "short" ? "SHORT" : "LONG");
  setText("verdict-copy", "Сетап прошёл жёсткие фильтры. Уровни и размер позиции рассчитаны по закрытым свечам.");

  levelRow("row-entry", "level-entry", "level-entry-dist", entry, null);
  levelRow("row-stop", "level-stop", "level-stop-dist", trade.sl, entry);
  levelRow("row-tp1", "level-tp1", "level-tp1-dist", targets[0], entry);
  levelRow("row-tp2", "level-tp2", "level-tp2-dist", targets[1], entry);

  const base = String(payload.symbol || "").split("/")[0] || "актив";
  setText("metric-position-label", `Позиция, ${base}`);
  setMetric("metric-rr", numberOrNull(risk.rr) === null ? null : Number(risk.rr).toFixed(2));
  setMetric("metric-position", numberOrNull(risk.position_size) === null ? null : formatSize(risk.position_size));
  setMetric("metric-risk", numberOrNull(risk.risk_amount) === null ? null : formatAmount(risk.risk_amount));
  setMetric(
    "metric-confidence",
    numberOrNull(trade.confidence) === null ? null : `${Math.round(Number(trade.confidence) * 100)}%`
  );

  const score = numberOrNull(result.confluence && result.confluence.score);
  $("metric-score-wrap").hidden = score === null;
  if (score !== null) setText("metric-score", score.toFixed(2));

  renderReasons(
    collectReasons(trade.reasons, result.confluence && result.confluence.reasons),
    null
  );
  renderNews(result.news);
  announce(`Сделка ${direction === "short" ? "SHORT" : "LONG"} ${payload.symbol} ${payload.timeframe}`);
}

function renderReject(payload) {
  const result = payload.result;
  const signal = result.signal && typeof result.signal === "object" ? result.signal : {};
  const meta = signal.metadata && typeof signal.metadata === "object" ? signal.metadata : {};
  const risk = (result.risk && typeof result.risk === "object" ? result.risk : null)
    || (meta.risk && typeof meta.risk === "object" ? meta.risk : null)
    || {};
  const reason = result.reason || risk.reason || "no_trade";
  const info = reasonInfo(reason);
  const direction = String(signal.direction || "").toLowerCase();
  const rr = numberOrNull(risk.rr);
  const trendTf = typeof meta.trend_timeframe === "string" ? meta.trend_timeframe : "";
  const hasZone = Object.prototype.hasOwnProperty.call(meta, "bias");

  prepareVerdict("reject", "Без сделки");
  setVerdictMarket(payload.symbol, payload.timeframe);
  setText("verdict-time", formatTimestamp(payload.created_at));
  setText("verdict-title", info.title);
  setText("verdict-copy", info.copy);
  setText("reject-code", reason);

  $("reject-rr-wrap").hidden = rr === null;
  if (rr !== null) setText("reject-rr", rr.toFixed(2));

  const hasDirection = direction === "long" || direction === "short";
  $("reject-direction-wrap").hidden = !hasDirection;
  if (hasDirection) setText("reject-direction", direction.toUpperCase());

  $("reject-trend-wrap").hidden = !trendTf;
  if (trendTf) setText("reject-trend", formatTrendTimeframe(trendTf));

  $("reject-zone-wrap").hidden = !hasZone;
  if (hasZone) setText("reject-zone", formatZone(meta.bias));

  renderReasons(
    collectReasons(
      [reason],
      risk.reason ? [risk.reason] : [],
      result.confluence && result.confluence.reasons,
      signal.reasons
    ),
    reason
  );
  renderNews(result.news);
  announce(`Без сделки: ${info.title}. ${payload.symbol} ${payload.timeframe}`);
}

function renderFailure(errorCode) {
  const scan = lastScan || { symbol: "—", timeframe: "—" };
  const code = typeof errorCode === "string" ? errorCode : JSON.stringify(errorCode || "unknown_error");

  prepareVerdict("error", "Ошибка");
  setVerdictMarket(scan.symbol, scan.timeframe);
  setText("verdict-title", "Анализ не завершился");
  setText("verdict-copy", "Worker вернул ошибку до результата. Проверьте соединение с биржей и повторите запуск.");
  setText("verdict-time", "");
  setText("error-copy", "Задача завершилась со статусом failed. Повторный запуск создаст новый анализ.");
  setText("error-code", code);
  announce("Анализ завершился с ошибкой");
}

function renderApiError(title, copy, code) {
  const scan = lastScan || { symbol: "—", timeframe: "—" };

  prepareVerdict("error", "Ошибка");
  setVerdictMarket(scan.symbol, scan.timeframe);
  setText("verdict-title", title);
  setText("verdict-copy", copy);
  setText("verdict-time", "");
  setText("error-copy", "Проверьте, что API и worker запущены, затем повторите запуск.");
  setText("error-code", code);
  announce(title);
}

function renderCompleted(payload) {
  const result = payload.result;
  if (!result || typeof result !== "object") {
    renderApiError(
      "Пустой результат",
      "API вернул completed без результата анализа. Это ошибка worker.",
      "empty_result"
    );
    return;
  }

  if (result.status === "trade" && result.trade) {
    renderTrade(payload);
    return;
  }
  if (result.status === "no_trade") {
    renderReject(payload);
    return;
  }
  renderApiError(
    "Неизвестный результат",
    "API вернул статус, который интерфейс не умеет показать.",
    String(result.status || "unknown_status")
  );
}

function startElapsedTimer() {
  stopElapsedTimer();
  scanStartedAt = Date.now();
  setText("run-elapsed", "0,0");
  elapsedTimer = window.setInterval(() => {
    const seconds = (Date.now() - scanStartedAt) / 1000;
    setText("run-elapsed", seconds.toFixed(1).replace(".", ","));
  }, 200);
}

function stopElapsedTimer() {
  if (elapsedTimer !== null) {
    window.clearInterval(elapsedTimer);
    elapsedTimer = null;
  }
}

function setRunStatus(status) {
  currentStatus = status;
  setText("run-status", STATUS_LABELS[status] || "Анализ");
}

function sleep(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function readApiError(response) {
  let detail = "";
  try {
    const body = await response.json();
    if (Array.isArray(body.detail)) {
      detail = body.detail.map((item) => item.msg).filter(Boolean).join("; ");
    } else if (typeof body.detail === "string") {
      detail = body.detail;
    }
  } catch {
    detail = "";
  }
  return detail || `HTTP ${response.status}`;
}

async function pollAnalysis(id, token) {
  let delay = 700;
  const deadline = Date.now() + 150_000;

  while (token === scanToken) {
    if (Date.now() > deadline) {
      throw new Error("timeout");
    }
    await sleep(delay);
    if (token !== scanToken) return;

    const response = await fetch(`${API_BASE}/analyze/${id}`, {
      cache: "no-store",
      signal: scanController.signal,
    });
    if (!response.ok) {
      throw new Error(await readApiError(response));
    }

    const payload = await response.json();
    if (token !== scanToken) return;

    if (payload.status === "completed") {
      renderCompleted(payload);
      finishScan();
      return;
    }
    if (payload.status === "failed") {
      renderFailure(payload.error);
      finishScan();
      return;
    }
    if (payload.status === "running" || payload.status === "queued") {
      setRunStatus(payload.status);
    }
    delay = Math.min(2000, delay + 150);
  }
}

function finishScan() {
  stopElapsedTimer();
  setBusy(false);
  showState("result");
  if (activeView === "scan") revealOnMobile(verdict);
}

function beginScan(symbol, timeframe) {
  scanToken += 1;
  const token = scanToken;
  if (scanController) scanController.abort();
  scanController = new AbortController();
  lastScan = { symbol, timeframe };

  setText("run-symbol", symbol);
  setText("run-tf", timeframe);
  setRunStatus("queued");
  setBusy(true);
  showState("running");
  startElapsedTimer();
  revealOnMobile(document.querySelector(".state--running"));
  announce(`Запущен анализ ${symbol} ${timeframe}`);
  return token;
}

async function submitScan(event) {
  event.preventDefault();
  if (busy) return;
  clearFormError();

  const symbol = symbolSelect.value;
  const timeframe = form.elements.timeframe.value;
  const deposit = numberOrNull(depositInput.value);

  if (!symbol || !symbol.includes("/")) {
    showFormError("Выберите монету.");
    symbolSelect.focus();
    return;
  }
  if (!timeframe) {
    showFormError("Выберите таймфрейм.");
    return;
  }
  if (deposit === null || deposit <= 0) {
    showFormError("Укажите депозит больше нуля.");
    depositInput.focus();
    return;
  }

  const token = beginScan(symbol, timeframe);

  try {
    const response = await fetch(`${API_BASE}/analyze`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      cache: "no-store",
      signal: scanController.signal,
      body: JSON.stringify({
        symbol,
        timeframe,
        deposit,
        risk_pct: 0.01,
        strategy: "fibdiv",
        save: false,
      }),
    });

    if (!response.ok) {
      const detail = await readApiError(response);
      const degraded = response.status >= 500;
      setApiState(degraded ? "degraded" : "online", degraded ? "API ограничен" : "API на связи");
      renderApiError("Запрос не принят", detail, `http_${response.status}`);
      finishScan();
      return;
    }

    const accepted = await response.json();
    if (token !== scanToken) return;
    if (!accepted || typeof accepted.id !== "string") {
      throw new Error("API не вернул идентификатор анализа.");
    }
    await pollAnalysis(accepted.id, token);
  } catch (error) {
    if (error.name === "AbortError") return;
    if (token !== scanToken) return;

    setApiState("offline", "API недоступен");
    if (error.message === "timeout") {
      renderApiError(
        "Анализ идёт дольше обычного",
        "За 150 секунд результат не пришёл. Проверьте worker и соединение с биржей; задача могла остаться в очереди.",
        "client_timeout"
      );
    } else if (error instanceof TypeError) {
      const copy = window.location.protocol === "file:"
        ? "Страница открыта как файл, поэтому браузер блокирует запросы к API. Откройте её через web-сервис на http://localhost:8080."
        : "Не удалось связаться с сервером. Проверьте, что API запущен на порту 8000.";
      renderApiError("API недоступен", copy, "network_error");
    } else {
      renderApiError("Ошибка анализа", error.message || "Неизвестная ошибка", "request_failed");
    }
    finishScan();
  }
}

function cancelScan() {
  scanToken += 1;
  if (scanController) scanController.abort();
  stopElapsedTimer();
  setBusy(false);
  showState("idle");
  revealOnMobile(form);
  announce("Ожидание остановлено");
}

async function checkHealth() {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 4000);
  try {
    const response = await fetch(`${API_BASE}/health`, {
      cache: "no-store",
      signal: controller.signal,
    });
    if (response.ok) {
      setApiState("online", "API на связи");
    } else if (response.status === 503) {
      setApiState("degraded", "API ограничен");
    } else {
      setApiState("offline", "API недоступен");
    }
  } catch {
    setApiState("offline", "API недоступен");
  } finally {
    window.clearTimeout(timeout);
  }
}

async function loadSymbols() {
  try {
    const response = await fetch(`${API_BASE}/symbols`, { cache: "no-store" });
    if (!response.ok) return;
    const records = await response.json();
    if (!Array.isArray(records)) return;
    const known = new Set(Array.from(symbolSelect.options, (option) => option.value));
    const current = symbolSelect.value;
    for (const record of records) {
      const symbol = record && typeof record.symbol === "string" ? record.symbol : "";
      if (!symbol || known.has(symbol)) continue;
      const option = document.createElement("option");
      option.value = symbol;
      option.textContent = symbol;
      symbolSelect.append(option);
      known.add(symbol);
    }
    symbolSelect.value = current;
    syncHistorySymbols();
  } catch {
    // The curated list remains usable when the API is offline.
  }
}

function updateClock() {
  const now = new Date();
  const time = new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(now);
  setText("utc-clock", `${time} UTC`);
}

form.addEventListener("submit", submitScan);
$("cancel-scan").addEventListener("click", cancelScan);
for (const tab of viewTabs) {
  tab.addEventListener("click", () => setView(tab.dataset.viewTarget));
}
historyForm.addEventListener("submit", loadHistory);
backtestForm.addEventListener("submit", startBacktestJob);
void checkBacktestJob();
historySymbol.addEventListener("input", () => {
  historyTouched = true;
});

syncHistorySymbols();
setView(window.location.hash === "#history" ? "history" : "scan", false);

updateClock();
window.setInterval(updateClock, 1000);
void checkHealth();
void loadSymbols();
window.setInterval(() => {
  if (!document.hidden) void checkHealth();
}, 30_000);
