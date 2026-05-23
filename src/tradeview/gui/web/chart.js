// TradeView chart driver — lightweight-charts + QWebChannel bridge.
//
// Owns the chart instance, dispatches commands pushed from Python via
// the `chartCommand(name, json_payload)` signal, and triggers
// lazy-loading by calling back into `bridge.request_more_left(...)`
// when the user pans toward the left edge of the loaded range.
//
// Bidirectional model (matches CLAUDE.md "Sekunden-Granularität" rule:
// Python is the source of truth for bars, JS only renders):
//
//   Python → JS: bridge.chartCommand emits (name, payload-json). JS
//   has a single dispatch table that turns each command into a
//   lightweight-charts call.
//
//   JS → Python: only two slots — `bridge.request_init()` (JS says
//   "channel is ready, send me the initial state") and
//   `bridge.request_more_left(symbol, tf, oldest_iso)` for lazy-load.
//   Both are fire-and-forget; Python responds via a follow-up
//   chartCommand emit.

'use strict';

// ─── Module state ──────────────────────────────────────────────────

let chart = null;
let candleSeries = null;
let volumeSeries = null;
let slPriceLine = null;
let tpPriceLine = null;
let markers = [];
let currentSymbol = null;
let currentTimeframe = null;
let oldestLoadedTime = null;   // unix seconds; tracked for lazy-load
let lazyLoadInFlight = false;  // throttle: only one outstanding request
// Trade-replay state: visible-range + data snapshots for restore-on-
// exit, and the trade context payload (entry/exit/side) for any
// replay-time UI.
let preReplayLogicalRange = null;
let preReplayCandleData = null;
let preReplayVolumeData = null;
let replayTradeContext = null;
const LAZY_LOAD_TRIGGER_BARS = 30; // fetch more when user pans within N bars of left edge

// ─── Helpers ───────────────────────────────────────────────────────

function showEmptyState(message) {
  const el = document.getElementById('empty-state');
  el.textContent = message;
  el.style.display = 'block';
}

function hideEmptyState() {
  document.getElementById('empty-state').style.display = 'none';
}

function setCssVar(name, value) {
  document.documentElement.style.setProperty(name, value);
}

// Convert a Bar dict from Python into the shape lightweight-charts wants.
// Python sends time in **unix seconds** (number). lightweight-charts wants
// `time` as either a UTC timestamp number (UNIX seconds) or a {year,month,day}
// object; for intraday data the number form is what we want.
function bridgeBarToCandle(b) {
  return {
    time: b.time,
    open: b.open,
    high: b.high,
    low: b.low,
    close: b.close,
  };
}

function bridgeBarToVolume(b) {
  // Color the volume bar by candle direction. Python sends `null` for
  // missing volume; the chart silently skips those values.
  if (b.volume == null) return null;
  const color = b.close >= b.open
    ? 'rgba(76, 175, 80, 0.5)'   // bullish — overridden once theme arrives
    : 'rgba(239, 83, 80, 0.5)';
  return { time: b.time, value: b.volume, color: color };
}

// ─── Chart initialisation ─────────────────────────────────────────

function initChart(theme) {
  if (chart !== null) return; // idempotent

  // Push theme colors into CSS so empty-state matches.
  if (theme) {
    setCssVar('--bg-primary', theme.bg_primary);
    setCssVar('--bg-elevated', theme.bg_elevated);
    setCssVar('--text-primary', theme.text_primary);
    setCssVar('--text-muted', theme.text_secondary);
    setCssVar('--grid', theme.border_subtle);
  }

  const container = document.getElementById('chart');
  chart = LightweightCharts.createChart(container, {
    layout: {
      background: { type: 'solid', color: theme ? theme.bg_primary : '#0d1117' },
      textColor: theme ? theme.text_secondary : '#7d8590',
      fontFamily: '-apple-system, BlinkMacSystemFont, "Inter", system-ui',
    },
    grid: {
      vertLines: { color: theme ? theme.border_subtle : '#21262d' },
      horzLines: { color: theme ? theme.border_subtle : '#21262d' },
    },
    timeScale: {
      timeVisible: true,
      secondsVisible: false,
      borderColor: theme ? theme.border_subtle : '#21262d',
      rightOffset: 5,
      barSpacing: 6,
    },
    rightPriceScale: {
      borderColor: theme ? theme.border_subtle : '#21262d',
      scaleMargins: { top: 0.05, bottom: 0.25 },
    },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
    },
    autoSize: true,
  });

  const bullish = theme ? theme.bullish : '#26a69a';
  const bearish = theme ? theme.bearish : '#ef5350';

  candleSeries = chart.addCandlestickSeries({
    upColor: bullish,
    downColor: bearish,
    borderUpColor: bullish,
    borderDownColor: bearish,
    wickUpColor: bullish,
    wickDownColor: bearish,
  });

  // Volume goes on its own sub-pane underneath. lightweight-charts
  // supports this via a separate priceScaleId + priceScale.scaleMargins.
  volumeSeries = chart.addHistogramSeries({
    priceFormat: { type: 'volume' },
    priceScaleId: '', // overlay on a separate hidden scale
  });
  volumeSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.8, bottom: 0 },
  });

  chart.timeScale().subscribeVisibleTimeRangeChange(onVisibleRangeChange);

  // Resize on window resize (autoSize handles it; this is a guard for
  // older Qt builds that don't fire ResizeObserver reliably).
  window.addEventListener('resize', () => chart.applyOptions({}));
}

// ─── Command dispatch ─────────────────────────────────────────────

function applyCommand(name, payload) {
  switch (name) {
    case 'init':
      initChart(payload.theme);
      break;
    case 'set_data':
      setData(payload);
      break;
    case 'append_left':
      appendLeft(payload);
      break;
    case 'set_empty_state':
      showEmptyState(payload.message);
      break;
    case 'clear':
      clearAll();
      break;
    case 'set_sl_line':
      setSlLine(payload.price, payload.color);
      break;
    case 'set_tp_line':
      setTpLine(payload.price, payload.color);
      break;
    case 'remove_sl_line':
      removeSlLine();
      break;
    case 'remove_tp_line':
      removeTpLine();
      break;
    case 'set_markers':
      setAllMarkers(payload.markers || []);
      break;
    case 'push_forming_bar':
      pushFormingBar(payload);
      break;
    case 'enter_trade_replay_mode':
      enterTradeReplayMode(payload);
      break;
    case 'exit_trade_replay_mode':
      exitTradeReplayMode();
      break;
    case 'set_replay_view_range':
      setReplayViewRange(payload);
      break;
    case 'replay_candles':
      replayCandles(payload);
      break;
    default:
      console.warn('chart.js: unknown command', name);
  }
}

// ─── Command handlers ─────────────────────────────────────────────

function setData(payload) {
  if (!chart) return;
  currentSymbol = payload.symbol;
  currentTimeframe = payload.timeframe;
  const bars = payload.bars || [];
  if (bars.length === 0) {
    candleSeries.setData([]);
    volumeSeries.setData([]);
    oldestLoadedTime = null;
    return;
  }
  hideEmptyState();
  candleSeries.setData(bars.map(bridgeBarToCandle));
  const vols = bars.map(bridgeBarToVolume).filter(v => v !== null);
  volumeSeries.setData(vols);
  oldestLoadedTime = bars[0].time;
  // Right-anchor: fit the most recent ~200 bars (lightweight-charts'
  // default is to fit everything, which on a fresh load looks fine if
  // we capped it ourselves to ~200 bars upstream — but if Python sent
  // more, anchor right). The user can pan left freely from here.
  chart.timeScale().scrollToRealTime();
}

function appendLeft(payload) {
  if (!chart) return;
  const bars = payload.bars || [];
  if (bars.length === 0) {
    lazyLoadInFlight = false;
    return;
  }
  // lightweight-charts has no "prepend" API — `update()` is for the
  // tail and `setData()` would lose the right-edge user-pan position.
  // The supported approach: re-set the full series with the merged
  // array. For typical lazy-load chunks (a few hundred bars) this is
  // unmeasurably fast.
  const existing = candleSeries.data();
  const merged = bars.map(bridgeBarToCandle).concat(existing);
  candleSeries.setData(merged);

  const existingVol = volumeSeries.data();
  const newVol = bars.map(bridgeBarToVolume).filter(v => v !== null);
  volumeSeries.setData(newVol.concat(existingVol));

  oldestLoadedTime = bars[0].time;
  lazyLoadInFlight = false;
}

function clearAll() {
  if (!chart) return;
  candleSeries.setData([]);
  volumeSeries.setData([]);
  removeSlLine();
  removeTpLine();
  setAllMarkers([]);
  oldestLoadedTime = null;
}

function setSlLine(price, color) {
  if (!candleSeries) return;
  removeSlLine();
  slPriceLine = candleSeries.createPriceLine({
    price: price,
    color: color || '#ef5350',
    lineWidth: 1,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: 'SL',
  });
}

function setTpLine(price, color) {
  if (!candleSeries) return;
  removeTpLine();
  tpPriceLine = candleSeries.createPriceLine({
    price: price,
    color: color || '#26a69a',
    lineWidth: 1,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: 'TP',
  });
}

function removeSlLine() {
  if (slPriceLine && candleSeries) {
    candleSeries.removePriceLine(slPriceLine);
    slPriceLine = null;
  }
}

function removeTpLine() {
  if (tpPriceLine && candleSeries) {
    candleSeries.removePriceLine(tpPriceLine);
    tpPriceLine = null;
  }
}

function setAllMarkers(markerPayloads) {
  if (!candleSeries) return;
  markers = markerPayloads;
  candleSeries.setMarkers(markerPayloads);
}

function pushFormingBar(payload) {
  if (!candleSeries) return;
  // lightweight-charts update() either appends a new bar with later
  // time or updates the in-place bar with the same time. Trade-replay
  // pushes the forming higher-TF bar repeatedly with the same `time`
  // (the bucket open-time); each push refreshes OHLC live.
  candleSeries.update({
    time: payload.time,
    open: payload.open,
    high: payload.high,
    low: payload.low,
    close: payload.close,
  });
  // Volume too if present.
  if (payload.volume != null) {
    volumeSeries.update({
      time: payload.time,
      value: payload.volume,
      color: payload.close >= payload.open
        ? 'rgba(76, 175, 80, 0.5)'
        : 'rgba(239, 83, 80, 0.5)',
    });
  }
}

function enterTradeReplayMode(payload) {
  // Stash the trade context for any future replay-time UI. Data
  // restoration on exit is driven by Python (MainWindow re-pushes
  // _replay_bars) — see exitTradeReplayMode's note.
  replayTradeContext = payload || null;
}

function exitTradeReplayMode() {
  // Clear all replay-visible artefacts. Pre-replay-data restore lives
  // in Python (MainWindow re-pushes _replay_bars via set_data after
  // calling chart_view.exit_trade_replay_mode) — we tried JS-side
  // restore via candleSeries.data() but it returns lightweight-
  // charts-tagged objects that setData() silently dropped, leaving
  // the chart on the trade-window candles even after exit.
  removeSlLine();
  removeTpLine();
  setAllMarkers([]);
  // Auto-fit the visible range after MainWindow re-pushes data. Done
  // here as a noop fallback in case Python doesn't push immediately
  // (e.g. test paths); the real set_data emit from MainWindow will
  // anchor right via scrollToRealTime anyway.
  if (chart && chart.timeScale) {
    try {
      chart.timeScale().fitContent();
    } catch (err) {
      // Silently ignore.
    }
  }
  preReplayLogicalRange = null;
  preReplayCandleData = null;
  preReplayVolumeData = null;
  replayTradeContext = null;
}

function replayCandles(payload) {
  // Trade-replay setData: closed higher-TF bars + (optional) forming
  // bar as a single batch. Cheaper than appendLeft's merge dance and
  // safe — setData bypasses the "update older time" check that broke
  // update()-based forming-bar pushes.
  if (!candleSeries || !payload) return;
  const bars = payload.bars || [];
  candleSeries.setData(bars.map(bridgeBarToCandle));
  const vols = bars.map(bridgeBarToVolume).filter(v => v !== null);
  volumeSeries.setData(vols);
}

function setReplayViewRange(payload) {
  // Pin the visible X range to the trade window so the user actually
  // sees the SL/TP price lines + forming-bar animation. Without this
  // a 30-day backtest renders the entire run and the 5-minute trade
  // window is a single-pixel sliver.
  if (!chart || !payload) return;
  const tMin = payload.t_min;
  const tMax = payload.t_max;
  if (typeof tMin !== 'number' || typeof tMax !== 'number') return;
  try {
    chart.timeScale().setVisibleRange({ from: tMin, to: tMax });
  } catch (err) {
    console.warn('chart.js: setVisibleRange failed', err);
  }
}

// ─── Lazy-load trigger ────────────────────────────────────────────

function onVisibleRangeChange(range) {
  if (!range || lazyLoadInFlight || !currentSymbol || !currentTimeframe || oldestLoadedTime === null) {
    return;
  }
  if (!window.bridge || typeof window.bridge.request_more_left !== 'function') {
    return; // bridge not connected — unit-test or missing channel
  }
  const buffer = LAZY_LOAD_TRIGGER_BARS * estimatedBarSeconds();
  if (range.from <= oldestLoadedTime + buffer) {
    lazyLoadInFlight = true;
    const oldestIso = new Date(oldestLoadedTime * 1000).toISOString();
    try {
      window.bridge.request_more_left(currentSymbol, currentTimeframe, oldestIso);
    } catch (err) {
      console.error('chart.js: request_more_left failed', err);
      lazyLoadInFlight = false;
    }
  }
}

function estimatedBarSeconds() {
  // Map our Timeframe string into bar-duration seconds. Used for the
  // lazy-load trigger threshold so the buffer is "N bars" not "X
  // seconds".
  switch (currentTimeframe) {
    case '1s':  return 1;
    case '1m':  return 60;
    case '5m':  return 300;
    case '15m': return 900;
    default:    return 60;
  }
}

// ─── Channel bootstrap ────────────────────────────────────────────

if (typeof QWebChannel !== 'undefined' && typeof qt !== 'undefined') {
  new QWebChannel(qt.webChannelTransport, function (channel) {
    const bridge = channel.objects.bridge;
    window.bridge = bridge;

    // Python pushes commands here.
    bridge.chartCommand.connect(function (name, payloadJson) {
      let payload = {};
      try {
        payload = payloadJson ? JSON.parse(payloadJson) : {};
      } catch (err) {
        console.error('chart.js: bad payload for', name, payloadJson);
        return;
      }
      applyCommand(name, payload);
    });

    // Tell Python we're ready — it'll send the initial 'init' + 'set_data'.
    bridge.request_init();
  });
}
