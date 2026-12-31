// チャンネル詳細の時系列のグラフを canvas に描く（docs/design.md「Web」）
//
// - 1つのグラフに1つの指標を描く。値は times[i] の位置に打ち、null のところで線を途切れさせる。
// - 欠測（n = 0）は斜線、受信したが値を出せない（n > 0 で null）は灰色の帯にして、線より先に描く。
// - 指している時刻（カーソル）は重ねた canvas に縦線と点で描き、グラフの本体は描き直さない。
//   グラフの下の凡例に、その時刻と値を出す。

import { METRICS, formatDateTime, formatTick, formatValue } from "./format.js";
import { LAYOUT, hatchPattern, timeTicks } from "./heatmap.js";
import { el } from "./ui.js";

const PAD = { left: 60, right: 12, top: 8, bottom: LAYOUT.axisHeight };
const MIN_TICK_GAP_PX = 28;  // 縦軸の目盛りの最小の間隔
const POINT_RADIUS = 2;
const CURSOR_RADIUS = 3.5;

// min〜max に、1・2・5 × 10 の累乗の刻みで maxCount 本以下の目盛りを置く
export function niceTicks(min, max, maxCount) {
  const span = max - min;
  if (!(span > 0) || maxCount < 1) return [min];
  const raw = span / maxCount;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * magnitude).find((s) => s >= raw * (1 - 1e-9));
  const ticks = [];
  for (let k = Math.ceil(min / step - 1e-9); k * step <= max + step * 1e-9; k++) {
    ticks.push(Number((k * step).toPrecision(12)));
  }
  return ticks;
}

// 縦軸の範囲。fixed の指標（時間の割合）は 0〜1 に固定、dBm は 5 dB 刻みに広げて上下に余白、ほかは 0 から最大の 1.1 倍まで
export function valueRange(metric, values) {
  const spec = METRICS[metric];
  if (spec?.fixed) return [0, 1];
  const present = values.filter((v) => v !== null);
  if (!present.length) return [0, 1];
  const min = Math.min(...present);
  const max = Math.max(...present);
  if (spec?.format === "dbm") return [Math.floor(min / 5) * 5 - 5, Math.ceil(max / 5) * 5 + 5];
  return [0, max > 0 ? max * 1.1 : 1];
}

// 昇順の times から、t に最も近いものの添字
function nearestIndex(times, t) {
  let low = 0;
  let high = times.length - 1;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (times[mid] < t) low = mid + 1;
    else high = mid;
  }
  return low > 0 && t - times[low - 1] < times[low] - t ? low - 1 : low;
}

export class TimeSeriesChart {
  // target: グラフを入れる要素。onCursor(timeMs | null): 指している時刻が変わったとき（グラフ間で揃えるため）
  constructor(target, metric, onCursor) {
    this.metric = metric;
    this.cursorTime = null;
    const frame = el("div", "chart-frame");
    this.canvas = el("canvas");
    this.overlay = el("canvas", "chart-cursor");
    frame.append(this.canvas, this.overlay);
    this.timeText = el("span", "chart-legend-value");
    this.valueText = el("span", "chart-legend-value");
    const timeItem = el("span", null, "時刻 ");
    timeItem.append(this.timeText);
    const valueItem = el("span");
    valueItem.append(el("span", "chart-legend-swatch"), `${METRICS[metric].label} `, this.valueText);
    const legend = el("div", "chart-legend");
    legend.append(timeItem, valueItem);
    target.append(frame, legend);
    // タッチではタップでも値を出し、指を離しても残す（離すと pointerleave が来るため）
    const point = (event) => {
      const rect = this.canvas.getBoundingClientRect();
      onCursor(this.#timeAt(event.clientX - rect.left));
    };
    frame.addEventListener("pointerdown", point);
    frame.addEventListener("pointermove", point);
    frame.addEventListener("pointerleave", (event) => {
      if (event.pointerType !== "touch") onCursor(null);
    });
  }

  // data: API の series の応答。view: {from, to, events, theme, width, height}
  draw(data, view) {
    this.data = data;
    this.view = view;
    const { width, height, theme } = view;
    this.plotLeft = PAD.left;
    this.plotTop = PAD.top;
    this.plotWidth = Math.max(10, width - PAD.left - PAD.right);
    this.plotHeight = Math.max(10, height - PAD.top - PAD.bottom);
    [this.yMin, this.yMax] = valueRange(this.metric, data.values);
    const c = this.#prepare(this.canvas);
    this.#prepare(this.overlay);
    c.font = theme.font;
    this.#drawGaps(c);
    this.#drawGrid(c);
    this.#drawLine(c);
    this.#drawEvents(c);
    this.setCursor(this.cursorTime);
  }

  resize(width) {
    if (this.data) this.draw(this.data, { ...this.view, width });
  }

  // 指している時刻の縦線と点を描き、凡例を更新する。null なら消す
  setCursor(timeMs) {
    this.cursorTime = timeMs;
    const { times, values } = this.data;
    const c = this.overlay.getContext("2d");
    c.clearRect(0, 0, this.view.width, this.view.height);
    const index = timeMs === null || !times.length ? null : nearestIndex(times, timeMs);
    if (index === null) {
      this.timeText.textContent = "—";
      this.valueText.textContent = "—";
      return;
    }
    const value = values[index];
    this.timeText.textContent = formatDateTime(times[index]);
    this.valueText.textContent = value === null ? "—" : formatValue(this.metric, value);
    const { theme } = this.view;
    const x = Math.round(this.#x(times[index])) + 0.5;
    c.strokeStyle = theme.inkMuted;
    c.lineWidth = 1;
    c.setLineDash([4, 3]);
    c.beginPath();
    c.moveTo(x, this.plotTop);
    c.lineTo(x, this.plotTop + this.plotHeight);
    c.stroke();
    c.setLineDash([]);
    const y = this.#y(value ?? this.yMin);
    // 縦軸の範囲の外の値（線も描画域で切っている）には点を打たない
    if (value === null || y < this.plotTop - 0.5 || y > this.plotTop + this.plotHeight + 0.5) return;
    c.fillStyle = theme.accent;
    c.strokeStyle = theme.surface;
    c.lineWidth = 1.5;
    c.beginPath();
    c.arc(this.#x(times[index]), y, CURSOR_RADIUS, 0, 2 * Math.PI);
    c.fill();
    c.stroke();
  }

  // canvas の大きさを決め、CSS ピクセルで描けるように変換を入れる
  #prepare(canvas) {
    const { width, height } = this.view;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const c = canvas.getContext("2d");
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, width, height);
    return c;
  }

  #x(ms) {
    const { from, to } = this.view;
    return this.plotLeft + ((ms - from) / (to - from)) * this.plotWidth;
  }

  #y(value) {
    return this.plotTop + (1 - (value - this.yMin) / (this.yMax - this.yMin || 1)) * this.plotHeight;
  }

  #timeAt(x) {
    if (x < this.plotLeft || x > this.plotLeft + this.plotWidth) return null;
    const { from, to } = this.view;
    return from + ((x - this.plotLeft) / this.plotWidth) * (to - from);
  }

  #drawGaps(c) {
    const { times, values, n, step_ms: step } = this.data;
    const { theme, to } = this.view;
    const hatch = hatchPattern(c, theme);
    for (let i = 0; i < times.length;) {
      const missing = n[i] === 0;
      if (!missing && values[i] !== null) {
        i++;
        continue;
      }
      let j = i;
      while (j < times.length && (n[j] === 0) === missing && values[j] === null) j++;
      const x0 = this.#x(times[i]);
      const x1 = this.#x(Math.min(to, times[j - 1] + step));
      c.fillStyle = missing ? hatch : theme.noValue;
      c.globalAlpha = missing ? 1 : 0.45;
      c.fillRect(x0, this.plotTop, Math.max(1, x1 - x0), this.plotHeight);
      c.globalAlpha = 1;
      i = j;
    }
  }

  #drawGrid(c) {
    const { theme, from, to } = this.view;
    const bottom = this.plotTop + this.plotHeight;
    const right = this.plotLeft + this.plotWidth;
    c.lineWidth = 1;
    c.strokeStyle = theme.grid;
    c.fillStyle = theme.inkMuted;
    // 縦軸
    c.textAlign = "right";
    c.textBaseline = "middle";
    const maxCount = Math.max(1, Math.floor(this.plotHeight / MIN_TICK_GAP_PX));
    for (const value of niceTicks(this.yMin, this.yMax, maxCount)) {
      const y = Math.round(this.#y(value)) + 0.5;
      c.beginPath();
      c.moveTo(this.plotLeft - 4, y);
      c.lineTo(right, y);
      c.stroke();
      c.fillText(formatTick(this.metric, value), this.plotLeft - 6, y);
    }
    // 時間軸（目盛りはヒートマップと同じ）
    c.textAlign = "center";
    c.textBaseline = "top";
    for (const tick of timeTicks(from, to, this.plotWidth)) {
      const x = Math.round(this.#x(tick.at)) + 0.5;
      if (x < this.plotLeft - 1 || x > right + 1) continue;
      c.strokeStyle = theme.grid;
      c.beginPath();
      c.moveTo(x, this.plotTop);
      c.lineTo(x, bottom + 4);
      c.stroke();
      c.fillStyle = tick.major ? theme.ink : theme.inkMuted;
      c.fillText(tick.label, x, bottom + 6);
    }
    c.strokeStyle = theme.axis;
    c.beginPath();
    c.moveTo(this.plotLeft, bottom + 0.5);
    c.lineTo(right, bottom + 0.5);
    c.stroke();
  }

  #drawLine(c) {
    const { times, values } = this.data;
    const { theme } = this.view;
    c.save();
    c.beginPath();
    c.rect(this.plotLeft, this.plotTop, this.plotWidth, this.plotHeight);
    c.clip();
    c.strokeStyle = theme.accent;
    c.lineWidth = 2;
    c.lineJoin = "round";
    c.beginPath();
    let drawing = false;
    times.forEach((t, i) => {
      if (values[i] === null) {
        drawing = false;
        return;
      }
      if (drawing) c.lineTo(this.#x(t), this.#y(values[i]));
      else c.moveTo(this.#x(t), this.#y(values[i]));
      drawing = true;
    });
    c.stroke();
    // 点が少ないときはすべてに、多いときは前後が途切れた1点だけに点を打つ（線にならず見えないため）
    const all = times.length < this.plotWidth / 6;
    c.fillStyle = theme.accent;
    times.forEach((t, i) => {
      if (values[i] === null) return;
      const isolated = (values[i - 1] ?? null) === null && (values[i + 1] ?? null) === null;
      if (!all && !isolated) return;
      c.beginPath();
      c.arc(this.#x(t), this.#y(values[i]), POINT_RADIUS, 0, 2 * Math.PI);
      c.fill();
    });
    c.restore();
  }

  #drawEvents(c) {
    const { theme, events } = this.view;
    c.strokeStyle = theme.event;
    c.lineWidth = 1.5;
    for (const event of events) {
      const x = this.#x(event.at_ms);
      if (x < this.plotLeft || x > this.plotLeft + this.plotWidth) continue;
      c.beginPath();
      c.moveTo(x, this.plotTop);
      c.lineTo(x, this.plotTop + this.plotHeight);
      c.stroke();
    }
  }
}
