// チャンネル詳細（docs/design.md「Web」）: 指標ごとの時系列（timeseries.js）と RSSI の分布
//
// - 指標ごとに単位が違うので、1つのグラフに1つの指標を描く（軸を2つにしない）。グラフのカーソルは連動させる。
// - 欠測（n = 0）は斜線、受信したが値を出せない（n > 0 で null）は灰色の帯にし、線は途切れさせる。
// - 期間の中で値がひとつもない指標は、グラフにせず名前と理由だけを出す。

import { api } from "./api.js";
import {
  BAND_LABELS, METRICS, STAGE_LABELS,
  eventText, formatDateTime, formatSpan,
} from "./format.js";
import { TimeSeriesChart } from "./timeseries.js";
import { $, el, stepLabel } from "./ui.js";

const CHART_HEIGHT = 150;
const RSSI_BIN_DB = 5;
const RSSI_MIN_DBM = -100;

let charts = [];
let snapshot = null;
let context = null;

export const channelPage = {
  controls: { metric: false, range: true },

  async load(state, range) {
    const names = Object.keys(METRICS);
    const [series, events] = await Promise.all([
      Promise.all(names.map((metric) => api.series(state.band, state.channel, metric, range.from, range.to))),
      api.events(range.from, range.to),
    ]);
    return {
      band: state.band,
      channel: state.channel,
      series: Object.fromEntries(names.map((name, i) => [name, series[i]])),
      events: events.events,
      from: range.from,
      to: range.to,
    };
  },

  render(data, ctx) {
    snapshot = data;
    context = ctx;
    const first = Object.values(data.series)[0];
    $("channel-title").textContent = `${BAND_LABELS[data.band]} ch ${data.channel}`;
    $("channel-text").textContent = `${formatSpan(data.from, data.to)}（${stepLabel(first.step_ms)}ごと）。` +
      "unit の指標（survey とフレームの量）は、このチャンネルを主チャンネルにして受信した値。グラフを指すと値を表示する。";
    renderCharts();
    renderEvents();
    renderDistribution("rssi", first.rssi_hist, first.rssi_bad_hist ?? [], RSSI_SPEC);
    renderDistribution("snr", first.snr_hist ?? [], first.snr_bad_hist ?? [], SNR_SPEC);
    renderDistribution("ifs", first.ifs_hist ?? [], [], ifsSpec(first.ifs_upper_us ?? []));
    renderDistribution("nhm", (first.nhm_hist_us ?? []).map((us) => us / 1e6), [], nhmSpec(first.nhm_edges_dbm ?? []));
  },

  resize() {
    const width = chartWidth();
    for (const chart of charts) chart.resize(width);
  },

  hide() {},
};

function chartWidth() {
  const container = $("charts");
  const columns = getComputedStyle(container).gridTemplateColumns.split(" ").length;
  const gap = 16;
  return Math.max(200, Math.floor((container.clientWidth - gap * (columns - 1)) / columns) - 24);
}

// 指している時刻を、すべてのグラフで揃える
function syncCursor(timeMs) {
  for (const chart of charts) chart.setCursor(timeMs);
}

function renderCharts() {
  charts = [];
  const container = $("charts");
  container.replaceChildren();
  const empty = [];
  const width = chartWidth();
  for (const [metric, data] of Object.entries(snapshot.series)) {
    if (!data.values.some((v) => v !== null)) {
      empty.push({ metric, received: data.n.some((n) => n > 0) });
      continue;
    }
    const spec = METRICS[metric];
    const card = el("section", "chart-card");
    const heading = el("h3", null, spec.label);
    heading.append(el("span", "sub", `段階 ${spec.stage}${spec.reference ? "・参考値" : ""}`));
    heading.title = STAGE_LABELS[spec.stage];
    const target = el("div", "chart");
    card.append(heading, target);
    container.append(card);
    const chart = new TimeSeriesChart(target, metric, syncCursor);
    chart.draw(data, {
      from: snapshot.from, to: snapshot.to, events: snapshot.events, theme: context.theme, width, height: CHART_HEIGHT,
    });
    charts.push(chart);
  }
  const note = $("charts-empty");
  note.hidden = !empty.length;
  note.textContent = empty.length
    ? "値のない指標: " + empty.map(({ metric, received }) =>
      `${METRICS[metric].label}（${received ? "受信したが値を出せない" : "受信していない"}）`).join("、")
    : "";
}

// 線の説明（グラフの下に、新しいものから 20 件）
function renderEvents() {
  const list = $("channel-events");
  const recent = snapshot.events.slice(-20).reverse();
  list.replaceChildren(...recent.map((e) => el("li", "event", `${formatDateTime(e.at_ms)} ${eventText(e)}`)));
  list.hidden = !recent.length;
}

function shareText(part, total) {
  return part / total < 0.005 ? "<1%" : `${Math.round((part / total) * 100)}%`;
}

const RSSI_SPEC = {
  first: RSSI_MIN_DBM, step: RSSI_BIN_DB, unit: "dBm", subject: "信号強度", openLow: true,
  empty: "期間内に信号強度のあるフレームを受信していない",
};
// SNR は改修版の rtw89 が OFDM 以上のフレームに付ける。最後の区間は 45 dB 以上も含む
const SNR_SPEC = {
  first: 0, step: 5, unit: "dB", subject: " SNR ",
  empty: "期間内に SNR のあるフレームを受信していない（SNR は改修版の rtw89 が OFDM 以上のフレームに付ける）",
};

// 空き時間（IFS）の長さの分布（改修版の rtw89 だけ）。区間の上端は upper で、最後の区間はそれより長いもの
function ifsSpec(upper) {
  const ranges = upper.map((high, i) => (i === 0 ? `${high} us 以下` : `${upper[i - 1]}〜${high} us`));
  ranges.push(`${upper[upper.length - 1]} us より長い`);
  return {
    labels: ["0", ...upper.map(String)],  // RSSI と同じく、区間の下端を左に置く
    ranges, item: "回",
    summary: (total) => `期間全体の空き時間 ${total} 回の長さの分布（us。区間の幅は等しくない）`,
    empty: "期間内に空き時間を数えていない（空き時間の回数は、改修版の rtw89 だけで数える）",
  };
}

// 空き時間の電波の強さの分布（改修版の rtw89 だけ）。値は時間（秒）。最初の区間は edges の最初より弱いもの、
// 最後の区間は edges の最後より強いもの
function nhmSpec(edges) {
  const ranges = edges.map((high, i) => (i === 0 ? `${high} dBm 未満` : `${edges[i - 1]}〜${high} dBm`));
  ranges.push(`${edges[edges.length - 1]} dBm 以上`);
  return {
    labels: ["", ...edges.map(String)],
    ranges, item: "秒",
    summary: (total) => `期間全体で、強さを数えられた空き時間 ${total} 秒の分布（dBm。区間の幅は等しくない）`,
    empty: "期間内に空き時間の電波の強さの分布がない（改修版の rtw89 だけで出る）",
  };
}

// 分布の棒グラフ。id は棒の入れ物で、説明と凡例は id-text と id-legend。badHist は hist のうち FCS 不良の
// フレームの分（内数）で、棒の下側に色を変えて積む。spec.ranges があれば、区間の名前はそれを使う
function renderDistribution(id, hist, badHist, spec) {
  const container = $(id);
  container.replaceChildren();
  const total = hist.reduce((a, b) => a + b, 0);
  const badTotal = badHist.reduce((a, b) => a + b, 0);
  const badText = badTotal
    ? `。うち壊れたフレーム（FCS 不良）は ${badTotal.toLocaleString("ja-JP")}（${shareText(badTotal, total)}）`
    : "";
  let summary = "";
  if (total && spec.summary) summary = spec.summary(total.toLocaleString("ja-JP"));
  else if (total) {
    summary = `期間全体で${spec.subject}のある ${total.toLocaleString("ja-JP")} フレームの分布（${spec.step} dB 刻み）${badText}`;
  }
  $(`${id}-text`).textContent = total ? summary : spec.empty;
  const legend = $(`${id}-legend`);
  if (legend) legend.hidden = !badTotal;
  if (!total) return;
  const max = Math.max(...hist);
  hist.forEach((count, i) => {
    const low = spec.first + spec.step * i;
    const column = el("div", "rssi-column");
    const bar = el("div", "rssi-bar");
    bar.style.height = `${count ? Math.max(2, (count / max) * 100) : 0}%`;
    const bad = badHist[i] ?? 0;
    if (bad && count) {
      const badBar = el("div", "rssi-bar-bad");
      badBar.style.height = `${Math.min(100, (bad / count) * 100)}%`;
      bar.append(badBar);
    }
    const share = el("span", "rssi-share", count ? shareText(count, total) : "");
    const area = el("div", "rssi-area");
    area.append(share, bar);
    const label = spec.labels ? spec.labels[i] : (i % 2 === 0 ? String(low) : "");
    column.append(area, el("span", "rssi-label", label));
    // 最後の区間は上を、openLow なら最初の区間は下を含む
    let range = `${low}〜${low + spec.step} ${spec.unit}`;
    if (spec.ranges) range = spec.ranges[i];
    else if (i === hist.length - 1) range = `${low} ${spec.unit} 以上`;
    else if (i === 0 && spec.openLow) range = `${low + spec.step} ${spec.unit} 未満`;
    const amount = count > 0 && count < 0.001 ? "0.001 未満" : count.toLocaleString("ja-JP");  // 時間（秒）は小数になる
    column.title = `${range}: ${amount} ${spec.item ?? "フレーム"}` +
      (bad ? `（うち壊れたフレーム ${bad.toLocaleString("ja-JP")}）` : "");
    container.append(column);
  });
}
