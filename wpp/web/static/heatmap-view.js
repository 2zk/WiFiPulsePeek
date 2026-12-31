// ヒートマップ画面（docs/design.md「Web」）。描画は heatmap.js

import { api } from "./api.js";
import {
  BAND_LABELS, BANDS, METRICS, STAGE_LABELS,
  eventText, formatDateTime, formatSpan, formatTick, formatValue, rowTitle,
} from "./format.js";
import { HeatmapView, rampCss } from "./heatmap.js";
import { computeScale } from "./scale.js";
import { $, el, line, stepLabel } from "./ui.js";

const NO_VALUE_HINTS = {
  A: "NIC か driver が survey に対応していない可能性がある",
  B: "BSS Load を申告する AP がない",
  C: "受信したフレームがない",
  D: "数える対象のフレームや BSS がない、または主チャンネルとして受信していない",
};

const views = {};
let snapshot = null;
let context = null;
// 固定した詳細の対象。更新や幅の変更で描き直した後も、同じ行と同じ時刻の列を指し続ける
// { band, kind, unitChannel, widthMhz, start, stepMs, metric, eventKeys, offsetX, offsetY }
let pinned = null;

export const heatmapPage = {
  controls: { metric: true, range: true },

  async load(state, range) {
    const [heatmaps, events] = await Promise.all([
      Promise.all(BANDS.map((band) => api.heatmap(band, state.metric, range.from, range.to))),
      api.events(range.from, range.to),
    ]);
    const values = heatmaps.flatMap((h) => h.rows.flatMap((row) => row.values));
    return {
      metric: state.metric,
      heatmaps: Object.fromEntries(BANDS.map((band, i) => [band, heatmaps[i]])),
      events: events.events,
      truncated: events.truncated,
      from: range.from,
      to: range.to,
      scale: computeScale(state.metric, values),
    };
  },

  render(data, ctx) {
    snapshot = data;
    context = ctx;
    const { scale, metric } = data;
    const any = data.heatmaps[BANDS[0]];
    $("range-text").textContent =
      `${formatSpan(data.from, data.to)}（${stepLabel(any.step_ms)}ごと）` +
      (data.truncated ? "　イベントが多いため、最初の 1000 件だけを表示" : "");
    $("scale-min").textContent = `${scale.underMin ? "≤ " : ""}${formatTick(metric, scale.min)}`;
    $("scale-max").textContent = `${scale.overMax ? "≥ " : ""}${formatTick(metric, scale.max)}`;
    $("scale-bar").style.background = rampCss(ctx.theme);
    const spec = METRICS[metric];
    $("metric-note").textContent =
      `根拠の段階 ${STAGE_LABELS[spec.stage]}${spec.reference ? "。参考値（過小評価になりやすい）" : ""}。${spec.note ? `${spec.note}。` : ""}` +
      "セルを指すと詳細を表示し、クリックで固定する。固定した詳細からチャンネル詳細を開ける。";
    for (const band of BANDS) renderBand(band);
    restoreTooltip();
  },

  resize() {
    if (!snapshot) return;
    for (const band of BANDS) renderBand(band);
    restoreTooltip();
  },

  hide() {
    hideTooltip();
  },
};

function bandSection(band) {
  if (views[band]) return views[band];
  const section = el("section", "band");
  const heading = el("h2");
  const sub = el("span", "sub");
  heading.append(el("span", null, BAND_LABELS[band]), sub);
  const empty = el("p", "empty");
  const wrap = el("div", "canvas-wrap");
  const canvas = el("canvas");
  canvas.setAttribute("role", "img");
  const outline = el("div", "outline");
  outline.hidden = true;
  wrap.append(canvas, outline);
  section.append(heading, empty, wrap);
  $("bands").append(section);
  const view = { band, section, sub, empty, wrap, canvas, outline, heatmap: new HeatmapView(canvas) };
  canvas.addEventListener("pointermove", (event) => { if (!pinned) pointAt(view, event); });
  canvas.addEventListener("pointerleave", () => { if (!pinned) hideTooltip(); });
  canvas.addEventListener("click", (event) => {
    const target = targetAt(view, event);
    hideTooltip();
    if (target && showTooltip(view, target)) {
      pinned = target;
      $("tooltip").classList.add("pinned");
    }
    event.stopPropagation();
  });
  views[band] = view;
  return view;
}

function renderBand(band) {
  const view = bandSection(band);
  const data = snapshot.heatmaps[band];
  const blocks = data.rows.some((row) => row.channels.length > 1);
  view.sub.textContent = "行は 20MHz のチャンネル" + (blocks ? "（下の行は、以前の 80MHz のまとまりの記録）" : "");
  if (!data.rows.length) {
    view.empty.textContent = "この帯域のチャンネルはない（NIC が対応しない、または規制で使えない）";
    view.empty.hidden = false;
    view.wrap.hidden = true;
    return;
  }
  view.empty.hidden = true;
  view.wrap.hidden = false;
  view.canvas.setAttribute("aria-label",
    `${BAND_LABELS[band]}の${METRICS[snapshot.metric].label}のヒートマップ。${data.rows.length} 行、${data.times.length} 列`);
  view.heatmap.draw(data, snapshot.scale, snapshot.events, context.theme, view.wrap.clientWidth);
}

function pointAt(view, event) {
  const target = targetAt(view, event);
  if (!target || !showTooltip(view, target)) hideTooltip();
}

// 指した位置の対象。位置はセル（帯域の上の観測率なら列）の左上からのずれで持ち、描き直してセルが動いてもついていく
function targetAt(view, event) {
  const rect = view.canvas.getBoundingClientRect();
  const x = event.clientX - rect.left;
  const y = event.clientY - rect.top;
  const hit = view.heatmap.hit(x, y);
  if (!hit) return null;
  const data = snapshot.heatmaps[view.band];
  const row = hit.kind === "cell" ? data.rows[hit.row] : null;
  const origin = anchorOf(view, hit.column, hit.kind === "cell" ? hit.row : null);
  return {
    band: view.band, kind: hit.kind, unitChannel: row?.unit_channel, widthMhz: row?.width_mhz,
    start: data.times[hit.column], stepMs: data.step_ms, metric: snapshot.metric,
    eventKeys: hit.events.map(eventKey), offsetX: x - origin.left, offsetY: y - origin.top,
  };
}

function anchorOf(view, column, row) {
  const box = view.heatmap.cellRect(column, row ?? 0);
  return { left: box.left, top: row === null ? 0 : box.top };
}

const eventKey = (e) => `${e.at_ms}:${e.code}`;

// 対象の詳細を出す。今のデータに同じ行と同じ時刻の列がなければ false
function showTooltip(view, target) {
  const data = snapshot.heatmaps[view.band];
  if (target.metric !== snapshot.metric || target.stepMs !== data.step_ms) return false;
  const column = data.times.indexOf(target.start);
  const rowIndex = target.kind === "cell"
    ? data.rows.findIndex((r) => r.unit_channel === target.unitChannel && r.width_mhz === target.widthMhz)
    : null;
  if (column < 0 || rowIndex === -1) return false;
  const start = target.start;
  const end = Math.min(start + data.step_ms, data.to);
  const coverage = data.coverage[column];
  const events = snapshot.events.filter((e) =>
    (e.at_ms >= start && e.at_ms < end) || target.eventKeys.includes(eventKey(e)));
  const lines = [];
  if (target.kind === "cell") {
    const row = data.rows[rowIndex];
    const n = row.n[column];
    const value = row.values[column];
    const spec = METRICS[snapshot.metric];
    lines.push(line(rowTitle(view.band, row), "title"), line(formatSpan(start, end), "muted"));
    if (n === 0) {
      lines.push(line("欠測（受信していない）", "value"));
    } else if (value === null) {
      lines.push(line("値なし（受信したが値を出せない）", "value"), line(spec.noValueHint ?? NO_VALUE_HINTS[spec.stage], "muted"));
    } else {
      lines.push(line(`${spec.label}: ${formatValue(snapshot.metric, value)}`, "value"));
    }
    lines.push(line(`根拠の段階 ${spec.stage}${spec.reference ? "（参考値）" : ""}・観測 ${n} 回`, "muted"));
    const box = view.heatmap.cellRect(column, rowIndex);
    Object.assign(view.outline.style, {
      left: `${box.left - 1}px`, top: `${box.top - 1}px`, width: `${box.width + 2}px`, height: `${box.height + 2}px`,
    });
    view.outline.hidden = false;
    lines.push(line(`観測率（全帯域） ${(coverage * 100).toFixed(1)}%`, "muted"));
    lines.push(channelLinks(view.band, row));
  } else {
    lines.push(line(formatSpan(start, end), "title"));
    view.outline.hidden = true;
    lines.push(line(`観測率（全帯域） ${(coverage * 100).toFixed(1)}%`, "muted"));
  }
  for (const e of events.sort((a, b) => a.at_ms - b.at_ms)) {
    lines.push(line(`${formatDateTime(e.at_ms)} ${eventText(e)}`, "event"));
  }
  for (const other of Object.values(views)) if (other !== view) other.outline.hidden = true;
  const tooltip = $("tooltip");
  tooltip.replaceChildren(...lines);
  tooltip.hidden = false;
  const rect = view.canvas.getBoundingClientRect();
  const origin = anchorOf(view, column, rowIndex);
  const pointX = rect.left + origin.left + target.offsetX;
  const pointY = rect.top + origin.top + target.offsetY;
  const margin = 14;
  const width = tooltip.offsetWidth;
  const height = tooltip.offsetHeight;
  let left = pointX + margin;
  let top = pointY + margin;
  if (left + width > window.innerWidth - 4) left = pointX - width - margin;
  if (top + height > window.innerHeight - 4) top = pointY - height - margin;
  tooltip.style.left = `${Math.max(4, left)}px`;
  tooltip.style.top = `${Math.max(4, top)}px`;
  return true;
}

// 描き直した後に、固定した詳細を出し直す。対象がなくなったか、固定していなければ閉じる
function restoreTooltip() {
  const target = pinned;
  const view = target && views[target.band];
  if (view && !view.wrap.hidden && showTooltip(view, target)) return;
  hideTooltip();
}

// 固定した詳細から開くチャンネル詳細へのリンク（以前の 80MHz のまとまりの行なら、その中の各チャンネル）
function channelLinks(band, row) {
  const element = el("div", "links");
  element.append("詳細: ");
  for (const channel of row.channels) {
    const button = el("button", "link", `ch ${channel}`);
    button.type = "button";
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      hideTooltip();
      context.openChannel(band, channel);
    });
    element.append(button);
  }
  return element;
}

function hideTooltip() {
  pinned = null;
  const tooltip = $("tooltip");
  tooltip.hidden = true;
  tooltip.classList.remove("pinned");
  for (const view of Object.values(views)) view.outline.hidden = true;
}

document.addEventListener("click", () => { if (pinned) hideTooltip(); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") hideTooltip(); });
