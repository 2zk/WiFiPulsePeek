// 色や棒の範囲（ヒートマップと直近5分の画面で同じ決め方にする）

import { METRICS } from "./format.js";

function quantile(sorted, q) {
  return sorted[Math.min(sorted.length - 1, Math.max(0, Math.round(q * (sorted.length - 1))))];
}

function niceCeil(value) {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 2.5, 5, 10].find((s) => s * power >= value * 0.999);
  return step * power;
}

// 時間の割合の指標は 0〜1 に固定し、ほかは値の 2〜98% 点から決める（dBm は 5 dB 刻み、それ以外は 0 から）
export function computeScale(metric, values) {
  const spec = METRICS[metric];
  const present = values.filter((v) => v !== null && v !== undefined);
  if (spec.fixed) return { min: 0, max: 1, overMax: false, underMin: false };
  if (!present.length) {
    return spec.format === "dbm"
      ? { min: -100, max: -40, overMax: false, underMin: false }
      : { min: 0, max: 1, overMax: false, underMin: false };
  }
  present.sort((a, b) => a - b);
  let min = 0;
  let max;
  if (spec.format === "dbm") {
    min = Math.floor(quantile(present, 0.02) / 5) * 5;
    max = Math.max(min + 5, Math.ceil(quantile(present, 0.98) / 5) * 5);
  } else {
    max = niceCeil(quantile(present, 0.98));
  }
  return { min, max, overMax: present.at(-1) > max, underMin: present[0] < min };
}

// 0〜1 に正規化する（範囲の外は端に寄せる）
export function position(scale, value) {
  const span = scale.max - scale.min || 1;
  return Math.max(0, Math.min(1, (value - scale.min) / span));
}
