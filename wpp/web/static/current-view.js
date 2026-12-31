// 直近5分の画面（docs/design.md「帯域幅の重なり」「Web」）
//
// 帯域ごとに 20MHz のチャンネルを横に並べる。上から、選んだ指標の棒、チャンネル番号、
// BSS の数（主チャンネル、帯域幅の重なり）、鮮度と巡回率。どの値も、そのチャンネルを主チャンネルにした観測のもの。
// - 値がないときは棒を描かない。理由（未受信、値なし、使用不可、古い）を文字で出し、0 と取り違えないようにする。

import { api } from "./api.js";
import {
  BAND_LABELS, BANDS, METRICS, METRIC_GROUPS, STAGE_LABELS,
  availabilityText, formatAge, formatCompact, formatDateTime, formatTick, formatValue,
} from "./format.js";
import { computeScale, position } from "./scale.js";
import { $, el } from "./ui.js";

let snapshot = null;
let context = null;

export const currentPage = {
  controls: { metric: true, range: false },

  async load(state) {
    const channels = await api.channels();
    const values = BANDS.flatMap((band) => channels.bands[band].map((c) => c.values[state.metric]));
    return { metric: state.metric, channels, scale: computeScale(state.metric, values) };
  },

  render(data, ctx) {
    snapshot = data;
    context = ctx;
    const { channels, metric, scale } = data;
    const spec = METRICS[metric];
    $("current-text").textContent =
      `直近 ${channels.window_ms / 60000} 分（${formatDateTime(channels.now_ms - channels.window_ms)}–` +
      `${formatDateTime(channels.now_ms).split(" ")[1]}）の${spec.label}。` +
      `根拠の段階 ${STAGE_LABELS[spec.stage]}${spec.reference ? "（参考値）" : ""}。${spec.note ? `${spec.note}。` : ""}` +
      `棒の高さの範囲は ${formatTick(metric, scale.min)}〜${scale.overMax ? "≥ " : ""}${formatTick(metric, scale.max)}。`;
    // 作り直すと横スクロールの位置が左端に戻るので、帯域ごとに覚えて戻す（幅の狭い画面）
    const container = $("current-bands");
    const scrolled = new Map([...container.querySelectorAll(".current-scroll")].map((e) => [e.dataset.band, e.scrollLeft]));
    container.replaceChildren(...BANDS.map((band) => renderBand(band)));
    for (const scroll of container.querySelectorAll(".current-scroll")) {
      scroll.scrollLeft = scrolled.get(scroll.dataset.band) ?? 0;
    }
  },

  resize() {},
  hide() {},
};

function renderBand(band) {
  const section = el("section", "band current");
  const list = snapshot.channels.bands[band];
  const heading = el("h2");
  heading.append(el("span", null, BAND_LABELS[band]));
  section.append(heading);
  if (!list.length) {
    section.append(el("p", "empty", "この帯域のチャンネルはない（NIC が対応しない、または規制で使えない）"));
    return section;
  }
  heading.append(el("span", "sub", "棒は 20MHz のチャンネルごと"));
  if (list.some((channel) => channel.state === "stale")) {
    heading.append(el("span", "sub warn", "sensor が止まっている可能性があり、値は古い（薄い棒）"));
  }
  const scroll = el("div", "current-scroll");
  scroll.dataset.band = band;
  const grid = el("div", "current-grid");
  grid.style.gridTemplateColumns = `5.5em repeat(${list.length}, minmax(30px, 1fr))`;
  const place = (element, row, col) => {
    element.style.gridRow = String(row);
    element.style.gridColumn = String(col);
    grid.append(element);
    return element;
  };
  const labels = ["", "チャンネル", "BSS（主）", "BSS（重なり）", "鮮度", "巡回率"];
  labels.forEach((text, i) => place(el("div", "row-label", text), i + 1, 1));

  // 1行目: 棒
  list.forEach((channel, i) => place(barCell(band, channel), 1, i + 2));
  // 2〜4行目: チャンネル番号、BSS の数
  const overlapMax = Math.max(1, ...list.map((c) => c.values.bss_overlap ?? 0));
  list.forEach((channel, i) => {
    const col = i + 2;
    const button = place(el("button", "channel-button"), 2, col);
    button.type = "button";
    button.append(el("span", "number", String(channel.channel)));
    if (channel.dfs) button.append(el("span", "dfs", "DFS"));
    button.title = `${BAND_LABELS[band]} ch ${channel.channel} の詳細を開く`;
    button.disabled = channel.state === "disabled";
    button.addEventListener("click", () => context.openChannel(band, channel.channel));
    place(countCell(channel, "bss_primary"), 3, col);
    const overlap = place(countCell(channel, "bss_overlap"), 4, col);
    if (channel.values.bss_overlap !== null) {
      overlap.style.setProperty("--level", String(channel.values.bss_overlap / overlapMax));
      overlap.classList.add("shaded");
    }
  });
  // 5〜6行目: 鮮度と巡回率
  const cycle = context.status?.sensor?.cycle_actual_ms;
  list.forEach((channel, i) => {
    const unit = channel.unit;
    const col = i + 2;
    const age = place(el("div", "small-cell"), 5, col);
    const rate = place(el("div", "small-cell"), 6, col);
    if (!unit) {
      age.textContent = "—";
      rate.textContent = "—";
      return;
    }
    const ms = snapshot.channels.now_ms - unit.observed_ms;
    age.textContent = formatAge(ms);
    age.title = `最後に受信した時刻 ${formatDateTime(unit.observed_ms)}`;
    if (ms > 2 * (cycle ?? 60000)) age.classList.add("warn");
    if (cycle) {
      const expected = snapshot.channels.window_ms / cycle;
      const ratio = Math.min(1, unit.observations / expected);
      rate.textContent = `${Math.round(ratio * 100)}%`;
      rate.title = `直近 ${snapshot.channels.window_ms / 60000} 分に ${unit.observations} 回受信` +
        `（1巡 ${(cycle / 1000).toFixed(1)} 秒から見込むのは約 ${expected.toFixed(1)} 回）`;
      if (ratio < 0.5) rate.classList.add("warn");
    } else {
      rate.textContent = `${unit.observations} 回`;
    }
  });
  scroll.append(grid);
  section.append(scroll);
  return section;
}

function barCell(band, channel) {
  const metric = snapshot.metric;
  const value = channel.values[metric];
  const cell = el("div", "bar-cell");
  const where = `${BAND_LABELS[band]} ch ${channel.channel}`;
  if (channel.state === "disabled") {
    cell.classList.add("disabled");
    cell.append(el("span", "bar-note", "使用不可"));
    cell.title = `${where}: 規制で使えない`;
    return cell;
  }
  if (value === null || value === undefined) {
    const received = channel.state !== "unavailable" && channel.unit !== null;
    cell.classList.add(received ? "no-value" : "missing");
    cell.append(el("span", "bar-note", received ? "値なし" : "未受信"));
    const availability = channel.availability?.[METRIC_GROUPS[metric]];
    // survey が取れていても、busy の内訳のように driver の版によって出ない指標がある
    const hint = availability?.state === "supported" && METRICS[metric].noValueHint
      ? METRICS[metric].noValueHint : availabilityText(availability);
    cell.title = received
      ? `${where}: 受信したが値を出せない。${hint}`
      : `${where}: 直近 ${snapshot.channels.window_ms / 60000} 分に受信していない`;
    if (channel.state === "stale") cell.classList.add("stale");
    return cell;
  }
  const bar = el("div", "bar");
  bar.style.height = `${Math.max(2, position(snapshot.scale, value) * 100)}%`;
  const label = el("span", "bar-value", formatCompact(metric, value));
  cell.append(label, bar);
  cell.title = `${where}: ${METRICS[metric].label} ${formatValue(metric, value)}`;
  if (channel.state === "stale") {
    cell.classList.add("stale");
    cell.title += "（sensor が止まっている可能性があり、値は古い）";
  }
  return cell;
}

function countCell(channel, metric) {
  const value = channel.values[metric];
  const cell = el("div", "count-cell");
  if (channel.state === "disabled") {
    cell.textContent = "";
  } else if (value === null || value === undefined) {
    cell.textContent = "—";
    cell.title = availabilityText(channel.availability?.bss) || "値なし";
  } else {
    cell.textContent = formatCompact(metric, value);
    cell.title = `${METRICS[metric].label} ${formatValue(metric, value)}`;
  }
  return cell;
}
