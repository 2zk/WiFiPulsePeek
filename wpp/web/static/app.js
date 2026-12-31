// 画面の土台（docs/design.md「Web」）: 画面の切替、状態の表示、更新
//
// - 画面はヒートマップ、直近5分、チャンネル詳細。表示の状態は URL の # に持ち、
//   再読み込みやリンクで同じ表示に戻れるようにする。
// - 最新を表示している間は、画面が見えているときだけ、最後に試してから 60 秒後に取り直す。失敗したら「更新停止中」と出し、
//   最後に取れた表示を薄くして残したまま、次の周期でまた試す。
// - 「今」は sensor のホストの時計（/api/status の now_ms）を使う。

import { api } from "./api.js";
import { channelPage } from "./channel-view.js";
import { currentPage } from "./current-view.js";
import { BAND_LABELS, METRICS, STAGE_LABELS, dateInputValue, eventLabel, formatAge, formatClock, formatDateTime } from "./format.js";
import { readTheme } from "./heatmap.js";
import { heatmapPage } from "./heatmap-view.js";
import { $, DAY_MS } from "./ui.js";

const PAGES = { heatmap: heatmapPage, current: currentPage, channel: channelPage };
const RANGES = { "24h": DAY_MS, "7d": 7 * DAY_MS, "30d": 30 * DAY_MS };
const REFRESH_MS = 60000;
const DEFAULT_METRIC = "nav_ratio";
const CYCLE_RATIO_TARGET = 1.30; // 1巡の実長 / dwell の合計の目標（docs/design.md「チャンネル巡回」）
const FAILURE_LABELS = {
  db_unavailable: "DB を読めない",
  network: "サーバに接続できない",
  timeout: "応答がない",
  internal_error: "サーバの内部エラー",
  bad_response: "応答を読めない",
  invalid_channel: "チャンネルの指定が正しくない",
  invalid_band: "帯域の指定が正しくない",
};
const CHANNEL_PATTERN = /^\d{1,3}$/;

// view: 画面、metric: 指標、range: 期間、end: 終わりの時刻（null なら最新）、band と channel: チャンネル詳細の対象
const state = { view: "heatmap", metric: null, range: "24h", end: null, band: null, channel: null };
let status = null;
let shown = null; // 最後に描いた { view, data }
let generation = 0;
let refreshTimer = null;
let lastAttempt = 0;
let lastSuccess = 0;
let failure = null;
let theme = readTheme();

function readHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  const view = params.get("view");
  const metric = params.get("metric");
  const range = params.get("range");
  const end = Number(params.get("end"));
  const band = params.get("band");
  const channel = params.get("channel");
  state.view = view in PAGES ? view : "heatmap";
  state.metric = metric in METRICS ? metric : state.metric;
  state.range = range in RANGES ? range : "24h";
  state.end = Number.isSafeInteger(end) && end > 0 ? end : null;
  state.band = band in BAND_LABELS ? band : null;
  state.channel = channel && CHANNEL_PATTERN.test(channel) ? Number(channel) : null;
  if (state.view === "channel" && (state.band === null || state.channel === null)) state.view = "current";
}

function hashFor(next) {
  const params = new URLSearchParams({ view: next.view, metric: next.metric });
  if (PAGES[next.view].controls.range) params.set("range", next.range);
  if (next.end !== null && PAGES[next.view].controls.range) params.set("end", String(next.end));
  if (next.view === "channel") {
    params.set("band", next.band);
    params.set("channel", String(next.channel));
  }
  return `#${params}`;
}

function writeHash({ push = false } = {}) {
  const hash = hashFor(state);
  if (location.hash === hash) return;
  if (push) history.pushState(null, "", hash);
  else history.replaceState(null, "", hash);
}

function live() {
  return !PAGES[state.view].controls.range || state.end === null;
}

// 値のある最も上位の段階の指標を、最初の表示にする（docs/design.md「指標と根拠の段階」）
async function defaultMetric() {
  try {
    const channels = await api.channels();
    const has = (name) => Object.values(channels.bands).some((list) =>
      list.some((channel) => channel.values?.[name] !== null && channel.values?.[name] !== undefined));
    return Object.keys(METRICS).find((name) => !METRICS[name].reference && has(name)) ?? DEFAULT_METRIC;
  } catch {
    return DEFAULT_METRIC;
  }
}

async function load() {
  clearTimeout(refreshTimer); // 読み込みの途中で前の周期のタイマーが発火して、同じ読み込みをやり直さないように
  const current = ++generation;
  const view = state.view;
  lastAttempt = Date.now();
  try {
    const nextStatus = await api.status();
    if (current !== generation) return; // 待つ間に新しい読み込みが始まった
    const now = nextStatus.now_ms;
    if (state.end !== null && state.end >= now) state.end = null;
    const to = state.end ?? now;
    const range = { from: to - RANGES[state.range], to };
    const data = await PAGES[view].load({ ...state }, range);
    if (current !== generation) return;
    status = nextStatus;
    shown = { view, data };
    lastSuccess = Date.now();
    failure = null;
    writeHash();
    render();
  } catch (error) {
    if (current !== generation) return;
    failure = error;
    renderHeader();
  } finally {
    if (current === generation) scheduleRefresh();
  }
}

// 最後に読み込みを試してから REFRESH_MS 後に取り直す。隠れているか過去を表示している間は取らずに待つ
function scheduleRefresh() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    if (document.visibilityState === "visible" && live()) load();
    else scheduleRefresh();
  }, REFRESH_MS);
}

function render() {
  renderControls();
  renderHeader();
  for (const [name, page] of Object.entries(PAGES)) {
    const section = $(`view-${name}`);
    const visible = shown?.view === name;
    if (!visible && !section.hidden) page.hide();
    section.hidden = !visible;
  }
  if (shown) PAGES[shown.view].render(shown.data, pageContext());
}

function pageContext() {
  return { theme, status, openChannel };
}

function renderControls() {
  const select = $("metric");
  if (!select.options.length) {
    for (const stage of Object.keys(STAGE_LABELS)) {
      const group = document.createElement("optgroup");
      group.label = STAGE_LABELS[stage];
      for (const [name, spec] of Object.entries(METRICS)) {
        if (spec.stage === stage) group.append(new Option(spec.label, name));
      }
      select.append(group);
    }
  }
  const controls = PAGES[state.view].controls;
  select.value = state.metric;
  $("metric-help").href = `/help.html#metric-${state.metric}`;
  $("metric-control").hidden = !controls.metric;
  $("range-control").hidden = !controls.range;
  $("nav-control").hidden = !controls.range;
  for (const button of document.querySelectorAll("[data-range]")) {
    button.setAttribute("aria-pressed", String(button.dataset.range === state.range));
  }
  for (const button of document.querySelectorAll("[data-view]")) {
    button.setAttribute("aria-current", button.dataset.view === state.view ? "page" : "false");
  }
  $("next").disabled = state.end === null;
  $("latest").disabled = state.end === null;
  const shownEnd = state.end ?? status?.now_ms;
  if (shownEnd) $("date").value = dateInputValue(shownEnd - 1);
}

function failureText(error) {
  return FAILURE_LABELS[error.code] ?? error.code ?? "不明";
}

function renderHeader() {
  const refresh = $("refresh-state");
  refresh.classList.toggle("failing", failure !== null);
  $("views").classList.toggle("outdated", failure !== null && shown !== null);
  if (failure) {
    refresh.textContent = lastSuccess
      ? `更新停止中（最終更新 ${formatClock(lastSuccess)}。${failureText(failure)}）`
      : `データを読めない（${failureText(failure)}）`;
  } else if (!shown) {
    refresh.textContent = "読み込み中…";
  } else if (live()) {
    refresh.textContent = `最新（${REFRESH_MS / 1000} 秒ごとに更新。最終更新 ${formatClock(lastSuccess)}）`;
  } else {
    refresh.textContent = "過去を表示中（自動では更新しない）";
  }
  renderSensorState();
}

// 観測中か、最後の heartbeat、1巡の実長、NIC の状態（docs/design.md「Web」）
function renderSensorState() {
  const pill = $("sensor-observing");
  const heartbeat = $("sensor-heartbeat");
  const cycle = $("sensor-cycle");
  const nic = $("sensor-nic");
  $("sensor-state").hidden = status === null;
  if (!status) return;
  const sensor = status.sensor;
  heartbeat.hidden = cycle.hidden = nic.hidden = !sensor;
  if (!sensor) {
    setPill(pill, "critical", "sensor の記録がない");
    return;
  }
  if (status.stale) setPill(pill, "critical", "止まっている可能性");
  else if (sensor.state === "retrying") setPill(pill, "warning", "NIC を待っている");
  else setPill(pill, "good", "観測中");
  heartbeat.textContent = `heartbeat ${formatAge(status.now_ms - sensor.heartbeat_ms)}前`;
  heartbeat.title = `最後の heartbeat ${formatDateTime(sensor.heartbeat_ms)}`;
  if (sensor.cycle_actual_ms) {
    const ratio = sensor.cycle_ratio;
    cycle.textContent = `1巡 ${(sensor.cycle_actual_ms / 1000).toFixed(1)}秒` + (ratio ? `（dwell の ${ratio.toFixed(2)} 倍）` : "");
    cycle.title = `目標は dwell の合計の ${CYCLE_RATIO_TARGET.toFixed(2)} 倍以下。第 ${sensor.cycle} 巡`;
    cycle.classList.toggle("warn", ratio !== null && ratio > CYCLE_RATIO_TARGET);
  } else {
    cycle.textContent = "1巡 —";
  }
  const retrying = sensor.state === "retrying";
  // 改修版のドライバ（ビルドして読み込んだモジュール）か標準か。標準では survey がなく、切替が遅い
  const module = sensor.driver_module;
  const build = module ? (module.modified ? "改修版" : "標準") : null;
  const notes = [build, retrying ? `${eventLabel(sensor.last_event_code)}、再試行中` : null].filter(Boolean);
  nic.textContent = `NIC ${sensor.driver ?? "不明"}` + (notes.length ? `（${notes.join("、")}）` : "");
  nic.classList.toggle("warn", retrying);
  nic.title = [
    module ? `モジュールの srcversion ${module.srcversion ?? "不明"}、taint '${module.taint}'` : null,
    sensor.last_event_code ? `最後のイベント: ${formatDateTime(sensor.last_event_ms)} ${eventLabel(sensor.last_event_code)}` : null,
  ].filter(Boolean).join("\n");
}

function setPill(element, kind, text) {
  element.className = `state-pill ${kind}`;
  element.textContent = text;
}

// 操作

function change(update, options) {
  Object.assign(state, update);
  writeHash(options);
  renderControls();
  renderHeader();
  load();
}

function openChannel(band, channel) {
  change({ view: "channel", band, channel }, { push: true });
}

function currentNow() {
  return status?.now_ms ?? Date.now();
}

function bind() {
  $("metric").addEventListener("change", (event) => change({ metric: event.target.value }));
  for (const button of document.querySelectorAll("[data-view]")) {
    button.addEventListener("click", () => change({ view: button.dataset.view }, { push: true }));
  }
  for (const button of document.querySelectorAll("[data-range]")) {
    button.addEventListener("click", () => change({ range: button.dataset.range }));
  }
  $("prev").addEventListener("click", () => change({ end: (state.end ?? currentNow()) - RANGES[state.range] }));
  $("next").addEventListener("click", () => {
    if (state.end === null) return;
    const end = state.end + RANGES[state.range];
    change({ end: end >= currentNow() ? null : end });
  });
  $("latest").addEventListener("click", () => change({ end: null }));
  $("date").addEventListener("change", (event) => {
    const [year, month, day] = event.target.value.split("-").map(Number);
    if (!year) return;
    const end = new Date(year, month - 1, day + 1).getTime();
    change({ range: "24h", end: end >= currentNow() ? null : end });
  });
  // 戻る・進むでは # だけが違う項目の間を移るので、popstate と hashchange の両方が起きる。hashchange だけで読み込む
  window.addEventListener("hashchange", () => {
    readHash();
    renderControls();
    load();
  });
  // 画面が見えている間だけ取り直す（周期は scheduleRefresh）。隠れている間に周期を過ぎていたら、見えたときに取る
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && live() && Date.now() - lastAttempt >= REFRESH_MS) load();
  });
  // 幅が変わったときだけ描き直す（描き直すと高さが変わり、また通知が来るため）
  let width = 0;
  new ResizeObserver(() => {
    const next = $("views").clientWidth;
    if (next === width) return;
    width = next;
    if (shown) PAGES[shown.view].resize();
  }).observe($("views"));
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    theme = readTheme();
    if (shown) render();
  });
}

async function start() {
  readHash();
  if (!state.metric) state.metric = await defaultMetric();
  bind();
  renderControls();
  await load();
}

start();
