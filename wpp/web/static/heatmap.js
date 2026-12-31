// 時間 × チャンネルのヒートマップを canvas に描く（docs/design.md「Web」）
//
// - 値は1つの色相の濃淡で表す。欠測（n = 0）は斜線、受信したが値を出せない（n > 0 で null）は無彩色の灰色にして、
//   値の 0 と取り違えないようにする。
// - 上の細い帯は列ごとの観測率（coverage）の棒。イベントは縦の線で重ねる。
// - 列が画面の幅より多いとき（30 日の 15 分ごとなど）も、欠測は最低 1px の幅で描いて見落とさないようにする。

import { formatDate, formatTime, rowLabel } from "./format.js";

export const LAYOUT = {
  labelWidth: 84,
  rightPad: 8,
  coverageHeight: 12,
  coverageGap: 4,
  rowHeight: 16,
  rowGap: 1,
  axisHeight: 22,
  markerSize: 5,
};

// 連続の配色（青、明るい → 暗い）。暗い表示では逆にして、小さい値が背景に沈むようにする
const RAMP = ["#cde2fb", "#b7d3f6", "#9ec5f4", "#86b6ef", "#6da7ec", "#5598e7", "#3987e5",
  "#2a78d6", "#256abf", "#1c5cab", "#184f95", "#104281", "#0d366b"];
const LUT_SIZE = 256;

function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function buildLut(dark) {
  const stops = (dark ? [...RAMP].reverse() : RAMP).map(hexToRgb);
  const lut = new Uint8ClampedArray(LUT_SIZE * 3);
  for (let i = 0; i < LUT_SIZE; i++) {
    const position = (i / (LUT_SIZE - 1)) * (stops.length - 1);
    const lower = Math.floor(position);
    const upper = Math.min(lower + 1, stops.length - 1);
    const t = position - lower;
    for (let k = 0; k < 3; k++) {
      lut[i * 3 + k] = Math.round(stops[lower][k] + (stops[upper][k] - stops[lower][k]) * t);
    }
  }
  return lut;
}

export function readTheme() {
  const style = getComputedStyle(document.documentElement);
  const get = (name) => style.getPropertyValue(name).trim();
  const dark = get("--scheme") === "dark";
  return {
    dark,
    lut: buildLut(dark),
    surface: get("--surface"),
    noValue: get("--no-value"),
    hatch: get("--hatch"),
    ink: get("--ink"),
    inkMuted: get("--ink-muted"),
    grid: get("--grid"),
    axis: get("--axis"),
    coverage: get("--coverage"),
    event: get("--event"),
    accent: get("--accent"),
    font: `11px ${get("--font")}`,
  };
}

export function rampCss(theme, steps = 12) {
  const colors = [];
  for (let i = 0; i <= steps; i++) colors.push(lutColor(theme, i / steps));
  return `linear-gradient(to right, ${colors.join(", ")})`;
}

function lutColor(theme, t) {
  const i = Math.max(0, Math.min(LUT_SIZE - 1, Math.round(t * (LUT_SIZE - 1))));
  return `rgb(${theme.lut[i * 3]}, ${theme.lut[i * 3 + 1]}, ${theme.lut[i * 3 + 2]})`;
}

// 欠測の斜線。scaled は、context が devicePixelRatio 倍の変換をしているか（していなければ、模様を縮めない）
export function hatchPattern(context, theme, scaled = true) {
  const tile = document.createElement("canvas");
  const dpr = window.devicePixelRatio || 1;
  const size = Math.round(6 * dpr);
  tile.width = tile.height = size;
  const c = tile.getContext("2d");
  c.fillStyle = theme.surface;
  c.fillRect(0, 0, size, size);
  c.strokeStyle = theme.hatch;
  c.lineWidth = Math.max(1, dpr);
  c.beginPath();
  c.moveTo(0, size);
  c.lineTo(size, 0);
  c.moveTo(-size / 2, size / 2);
  c.lineTo(size / 2, -size / 2);
  c.moveTo(size / 2, size * 1.5);
  c.lineTo(size * 1.5, size / 2);
  c.stroke();
  const pattern = context.createPattern(tile, "repeat");
  if (scaled) pattern.setTransform(new DOMMatrix().scale(1 / dpr));
  return pattern;
}

// 目盛りの間隔（時間）。幅に応じて、ラベルが重ならない最小のものを選ぶ
const TICK_HOURS = [1, 2, 3, 6, 12, 24, 48, 72, 24 * 7];

export function timeTicks(from, to, plotWidth) {
  const span = to - from;
  const minGapPx = 64;
  const hours = TICK_HOURS.find((h) => (h * 3600000 * plotWidth) / span >= minGapPx) ?? TICK_HOURS.at(-1);
  const ticks = [];
  const start = new Date(from);
  start.setHours(0, 0, 0, 0);
  if (hours < 24) {
    for (let t = start.getTime(); t <= to; t += hours * 3600000) {
      if (t < from) continue;
      const d = new Date(t);
      const midnight = d.getHours() === 0 && d.getMinutes() === 0;
      ticks.push({ at: t, label: midnight ? formatDate(t) : formatTime(t), major: midnight });
    }
  } else {
    const days = hours / 24;
    for (const d = new Date(start); d.getTime() <= to; d.setDate(d.getDate() + days)) {
      if (d.getTime() >= from) ticks.push({ at: d.getTime(), label: formatDate(d.getTime()), major: true });
    }
  }
  return ticks;
}

export class HeatmapView {
  constructor(canvas) {
    this.canvas = canvas;
    this.data = null;
  }

  // data: API の heatmap の応答。scale: {min, max}。events: [{at_ms, code, changes?}]
  draw(data, scale, events, theme, width) {
    this.data = data;
    this.theme = theme;
    const rows = data.rows.length;
    const plotTop = LAYOUT.coverageHeight + LAYOUT.coverageGap;
    const plotHeight = rows * LAYOUT.rowHeight;
    const height = plotTop + plotHeight + LAYOUT.axisHeight;
    const dpr = window.devicePixelRatio || 1;
    this.width = width;
    this.height = height;
    this.plotTop = plotTop;
    this.plotLeft = LAYOUT.labelWidth;
    this.plotWidth = Math.max(10, width - LAYOUT.labelWidth - LAYOUT.rightPad);
    this.columnWidth = this.plotWidth / Math.max(1, data.times.length);
    this.canvas.width = Math.round(width * dpr);
    this.canvas.height = Math.round(height * dpr);
    this.canvas.style.width = `${width}px`;
    this.canvas.style.height = `${height}px`;
    const c = this.canvas.getContext("2d");
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, width, height);
    c.font = theme.font;
    this.#drawCoverage(c);
    this.#drawCells(c, scale);
    this.#drawLabels(c);
    this.#drawAxis(c);
    this.events = this.#drawEvents(c, events);
  }

  #x(time) {
    return this.plotLeft + ((time - this.data.from) / this.data.step_ms) * this.columnWidth;
  }

  #drawCoverage(c) {
    const { theme, data } = this;
    const h = LAYOUT.coverageHeight;
    c.fillStyle = theme.grid;
    c.fillRect(this.plotLeft, 0, this.plotWidth, h);
    c.fillStyle = theme.coverage;
    // 端を整数のピクセルにそろえ、隣の棒との間に補間のすき間が出ないようにする
    data.coverage.forEach((value, i) => {
      if (!value) return;
      const x0 = Math.floor(this.plotLeft + i * this.columnWidth);
      const x1 = Math.floor(this.plotLeft + (i + 1) * this.columnWidth);
      const bar = Math.max(1, Math.round(value * h));
      c.fillRect(x0, h - bar, Math.max(1, x1 - x0), bar);
    });
    c.fillStyle = theme.inkMuted;
    c.textAlign = "right";
    c.textBaseline = "middle";
    c.fillText("観測率", this.plotLeft - 6, h / 2);
  }

  #drawCells(c, scale) {
    const { theme, data } = this;
    const columns = data.times.length;
    const rows = data.rows.length;
    if (!columns || !rows) return;
    // 1セル = 1px の画像を作り、行ごとに引き伸ばす。行を3回ずつ並べ、補間で隣の行がにじまないようにする
    const image = document.createElement("canvas");
    image.width = columns;
    image.height = rows * 3;
    const ic = image.getContext("2d");
    const pixels = ic.createImageData(columns, rows * 3);
    const surface = hexToRgb(theme.surface);
    const noValue = hexToRgb(theme.noValue);
    const span = scale.max - scale.min || 1;
    data.rows.forEach((row, r) => {
      for (let i = 0; i < columns; i++) {
        const value = row.values[i];
        let rgb;
        if (row.n[i] === 0) rgb = surface;
        else if (value === null) rgb = noValue;
        else {
          const t = Math.max(0, Math.min(1, (value - scale.min) / span));
          const k = Math.round(t * (LUT_SIZE - 1)) * 3;
          rgb = [theme.lut[k], theme.lut[k + 1], theme.lut[k + 2]];
        }
        for (let copy = 0; copy < 3; copy++) {
          const o = ((r * 3 + copy) * columns + i) * 4;
          pixels.data[o] = rgb[0];
          pixels.data[o + 1] = rgb[1];
          pixels.data[o + 2] = rgb[2];
          pixels.data[o + 3] = 255;
        }
      }
    });
    ic.putImageData(pixels, 0, 0);
    c.imageSmoothingEnabled = this.columnWidth < 1;
    const cellHeight = LAYOUT.rowHeight - LAYOUT.rowGap;
    data.rows.forEach((row, r) => {
      const y = this.plotTop + r * LAYOUT.rowHeight;
      c.drawImage(image, 0, r * 3 + 1, columns, 1, this.plotLeft, y, this.plotWidth, cellHeight);
    });
    c.imageSmoothingEnabled = true;
    // 欠測は斜線で上書きする。続いた列はまとめ、最低 1px の幅にする
    c.fillStyle = hatchPattern(c, theme);
    data.rows.forEach((row, r) => {
      const y = this.plotTop + r * LAYOUT.rowHeight;
      let start = -1;
      for (let i = 0; i <= columns; i++) {
        const missing = i < columns && row.n[i] === 0;
        if (missing && start < 0) start = i;
        if (!missing && start >= 0) {
          const x0 = this.plotLeft + start * this.columnWidth;
          c.fillRect(x0, y, Math.max(1, (i - start) * this.columnWidth), cellHeight);
          start = -1;
        }
      }
    });
  }

  #drawLabels(c) {
    const { theme, data } = this;
    c.textBaseline = "middle";
    data.rows.forEach((row, r) => {
      const y = this.plotTop + r * LAYOUT.rowHeight + (LAYOUT.rowHeight - LAYOUT.rowGap) / 2;
      c.fillStyle = theme.ink;
      c.textAlign = "right";
      c.fillText(rowLabel(row), this.plotLeft - 6, y);
      if (row.dfs) {
        c.fillStyle = theme.inkMuted;
        c.textAlign = "left";
        c.fillText("DFS", 2, y);
      }
    });
  }

  #drawAxis(c) {
    const { theme, data } = this;
    const y = this.plotTop + data.rows.length * LAYOUT.rowHeight;
    c.strokeStyle = theme.axis;
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(this.plotLeft, y + 0.5);
    c.lineTo(this.plotLeft + this.plotWidth, y + 0.5);
    c.stroke();
    c.textAlign = "center";
    c.textBaseline = "top";
    for (const tick of timeTicks(data.from, data.to, this.plotWidth)) {
      const x = Math.round(this.#x(tick.at)) + 0.5;
      if (x < this.plotLeft - 1 || x > this.plotLeft + this.plotWidth + 1) continue;
      c.strokeStyle = theme.axis;
      c.beginPath();
      c.moveTo(x, y);
      c.lineTo(x, y + 4);
      c.stroke();
      c.fillStyle = tick.major ? theme.ink : theme.inkMuted;
      c.fillText(tick.label, x, y + 6);
    }
  }

  #drawEvents(c, events) {
    const { theme, data } = this;
    const bottom = this.plotTop + data.rows.length * LAYOUT.rowHeight;
    const drawn = [];
    c.strokeStyle = theme.event;
    c.fillStyle = theme.event;
    for (const event of events) {
      if (event.at_ms < data.from || event.at_ms > data.to) continue;
      const x = this.#x(event.at_ms);
      c.lineWidth = event.changes?.length ? 3 : 1.5;  // 計測の条件が変わったところは太くする
      c.beginPath();
      c.moveTo(x, LAYOUT.coverageHeight);
      c.lineTo(x, bottom);
      c.stroke();
      const s = LAYOUT.markerSize;
      c.beginPath();
      c.moveTo(x - s, 0);
      c.lineTo(x + s, 0);
      c.lineTo(x, s * 1.6);
      c.closePath();
      c.fill();
      drawn.push({ x, event });
    }
    return drawn;
  }

  // canvas の中の座標から、指しているもの（セル、観測率の帯、イベント）を返す
  hit(x, y) {
    if (!this.data || x < this.plotLeft || x >= this.plotLeft + this.plotWidth) return null;
    const column = Math.min(this.data.times.length - 1, Math.floor((x - this.plotLeft) / this.columnWidth));
    if (column < 0) return null;
    const nearEvents = this.events.filter((e) => Math.abs(e.x - x) <= 4).map((e) => e.event);
    if (y < this.plotTop) return { kind: "coverage", column, events: nearEvents };
    const row = Math.floor((y - this.plotTop) / LAYOUT.rowHeight);
    if (row < 0 || row >= this.data.rows.length) return null;
    return { kind: "cell", column, row, events: nearEvents };
  }

  // セルの枠の位置（canvas の中の CSS ピクセル）
  cellRect(column, row) {
    return {
      left: this.plotLeft + column * this.columnWidth,
      top: this.plotTop + row * LAYOUT.rowHeight,
      width: Math.max(2, this.columnWidth),
      height: LAYOUT.rowHeight - LAYOUT.rowGap,
    };
  }
}
