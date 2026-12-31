// 画面で共通に使う小さな道具

export const HOUR_MS = 3600000;
export const DAY_MS = 24 * HOUR_MS;

export const $ = (id) => document.getElementById(id);

// 要素を作る。text は textContent に入れる（HTML としては解釈しない）
export function el(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export function line(text, className) {
  return el("div", className, text);
}

export function stepLabel(stepMs) {
  if (stepMs < HOUR_MS) return `${stepMs / 60000} 分`;
  if (stepMs < DAY_MS) return `${stepMs / HOUR_MS} 時間`;
  return `${stepMs / DAY_MS} 日`;
}
