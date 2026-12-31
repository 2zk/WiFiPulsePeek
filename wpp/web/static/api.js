// API の呼び出し（docs/api.md）。失敗は ApiFailure にまとめる

const TIMEOUT_MS = 20000;

export class ApiFailure extends Error {
  constructor(code, status = 0) {
    super(code);
    this.code = code; // API のエラーコード、または network / timeout / bad_response
    this.status = status;
  }
}

export async function getJson(path, params = {}) {
  const query = new URLSearchParams(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null),
  ).toString();
  // 本文を読み終えるまでを TIMEOUT_MS で切る（ヘッダの後で止まっても、読み込みが終わらないままにしない）
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    let response;
    try {
      response = await fetch(query ? `${path}?${query}` : path, {
        signal: controller.signal,
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
    } catch (error) {
      throw new ApiFailure(error.name === "AbortError" ? "timeout" : "network");
    }
    let body;
    try {
      body = await response.json();
    } catch (error) {
      throw new ApiFailure(error.name === "AbortError" ? "timeout" : "bad_response", response.status);
    }
    if (!response.ok) throw new ApiFailure(body?.error ?? "bad_response", response.status);
    return body;
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  status: () => getJson("/api/status"),
  channels: () => getJson("/api/channels"),
  heatmap: (band, metric, from, to) => getJson("/api/heatmap", { band, metric, from, to }),
  series: (band, channel, metric, from, to) => getJson("/api/series", { band, channel, metric, from, to }),
  events: (from, to) => getJson("/api/events", { from, to }),
};
