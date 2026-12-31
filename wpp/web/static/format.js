// 指標の名前と値・時刻の書式（docs/api.md の指標の一覧に対応する）

export const BAND_LABELS = { "2ghz": "2.4GHz", "5ghz": "5GHz", "6ghz": "6GHz" };
export const BANDS = ["2ghz", "5ghz", "6ghz"];

export const STAGE_LABELS = {
  A: "A: NIC の survey",
  B: "B: AP の申告（BSS Load）",
  C: "C: 受信フレームからの推定",
  D: "D: フレームの統計",
};

const NHM_HINT =
  "空き時間の電波の強さの分布がない（改修版の rtw89 だけで出る）";

// level: unit は受信の量、channel は BSS の量から計算する。どちらも 20MHz のチャンネルごと（docs/api.md）
// fixed: 色の範囲を 0〜1 に固定する（時間の割合を表す指標）。それ以外は表示中の値から決める
// note: 値を読み誤りやすい指標に付ける注意。指標を選んだ画面の説明に出す
export const METRICS = {
  busy_ratio: {
    label: "ビジー率", stage: "A", level: "unit", format: "percent", fixed: true,
    note: "2.4GHz では誤検出の時間を多く含み、AP の申告（チャンネル利用率）より高めに出やすい",
  },
  unreadable_ratio: { label: "読めない電波の比", stage: "A", level: "unit", format: "percent", fixed: true },
  false_alarm_ratio: {
    label: "誤検出比", stage: "A", level: "unit", format: "percent", fixed: true,
    noValueHint: "driver が busy の内訳を返さない（改修版の rtw89 だけで出る）",
  },
  edcca_ratio: {
    label: "EDCCA 比（測れていない）", stage: "A", level: "unit", format: "percent", fixed: true,
    note: "今のドライバでは測れず、強い電波があっても 0% になる。強い電波の比を見る",
    noValueHint: "driver が busy の内訳を返さない（改修版の rtw89 だけで出る）",
  },
  strong_ratio: {
    label: "強い電波の比", stage: "A", level: "unit", format: "percent", fixed: true,
    noValueHint: NHM_HINT,
  },
  strong_62_ratio: {
    label: "−62 dBm 以上の電波の比", stage: "A", level: "unit", format: "percent", fixed: true,
    note: "2.4GHz だけで測る。強い電波の比の内数で、Wi-Fi の機器が送信を控える目安の強さ",
    noValueHint: "2.4GHz ではないか、改修版の rtw89 ではない",
  },
  ifs_rate: {
    label: "空き時間の回数", stage: "A", level: "unit", format: "count", suffix: "回/秒",
    noValueHint: "driver が空き時間の回数を返さない（改修版の rtw89 だけで出る）",
  },
  noise_mean: {
    label: "ノイズ", stage: "A", level: "unit", format: "dbm",
    noValueHint: "driver が noise を返さない（改修版の rtw89 だけで出る。測りきれなかった受信でも出ない）",
  },
  noise_background: { label: "背景ノイズ", stage: "A", level: "unit", format: "dbm", noValueHint: NHM_HINT },
  channel_utilization: { label: "チャンネル利用率", stage: "B", level: "channel", format: "percent", fixed: true },
  station_mean: { label: "接続端末数", stage: "B", level: "channel", format: "count", suffix: "台" },
  nav_ratio: { label: "NAV 比", stage: "C", level: "unit", format: "percent" },
  airtime_ratio: { label: "推定 airtime 比（参考値）", stage: "C", level: "unit", format: "percent", reference: true },
  frame_rate: { label: "フレームレート", stage: "D", level: "unit", format: "count", suffix: "件/秒" },
  retry_ratio: { label: "Retry 比", stage: "D", level: "unit", format: "percent" },
  bad_fcs_ratio: { label: "Bad FCS 比", stage: "D", level: "unit", format: "percent" },
  rssi_mean: { label: "RSSI 平均", stage: "D", level: "unit", format: "dbm" },
  snr_mean: {
    label: "SNR 平均", stage: "D", level: "unit", format: "count", suffix: "dB",
    noValueHint: "driver が SNR を返さない（改修版の rtw89 だけで、OFDM 以上のフレームに付く）",
  },
  bss_primary: { label: "BSS 数（主チャンネル）", stage: "D", level: "channel", format: "count", suffix: "件" },
  bss_overlap: { label: "BSS 数（帯域幅の重なり）", stage: "D", level: "channel", format: "count", suffix: "件" },
};

export const EVENT_LABELS = {
  generation_started: "観測を開始",
  device_unavailable: "NIC が見つからない",
  device_lost: "NIC を見失った",
  channel_unsupported: "チャンネルに対応しない",
  channel_failed: "チャンネルの切替に失敗",
};

export function eventLabel(code) {
  return EVENT_LABELS[code] ?? code;
}

// 計測の条件（/api/events の changes の key）の名前と単位
const CONDITION_LABELS = {
  driver: ["ドライバ", ""],
  driver_modified: ["ドライバ", ""],
  units: ["受信の単位", " 個"],
  steps: ["1巡の受信", " 回"],
  width_mhz: ["5/6GHz の受信幅", "MHz"],
  dwell_ms_2ghz: ["2.4GHz の dwell", "ms"],
  dwell_ms_5ghz: ["5GHz の dwell", "ms"],
  dwell_ms_6ghz: ["6GHz の dwell", "ms"],
};

function conditionValue(key, value) {
  if (key === "driver_modified") return value ? "改修版" : "標準";
  return `${value}${CONDITION_LABELS[key]?.[1] ?? ""}`;
}

// イベントの説明。観測の開始で計測の条件が変わっていたら、変わったものを添える
export function eventText(event) {
  const label = eventLabel(event.code);
  if (!event.changes?.length) return label;
  const changes = event.changes.map(({ key, before, after }) =>
    `${CONDITION_LABELS[key]?.[0] ?? key} ${conditionValue(key, before)} → ${conditionValue(key, after)}`);
  return `${label}（計測の条件が変わった: ${changes.join("、")}）`;
}

export function formatValue(metric, value) {
  if (value === null || value === undefined) return "—";
  const spec = METRICS[metric];
  switch (spec?.format) {
    case "percent": {
      const percent = value * 100;
      return `${percent.toFixed(percent >= 10 ? 1 : 2)}%`;
    }
    case "dbm":
      return `${value.toFixed(1)} dBm`;
    case "count":
      return `${value >= 100 ? value.toFixed(0) : value.toFixed(value >= 10 ? 1 : 2)} ${spec.suffix}`;
    default:
      return String(value);
  }
}

// 色の目盛りの端に出す短い値
export function formatTick(metric, value) {
  const spec = METRICS[metric];
  if (spec?.format === "percent") {
    const percent = value * 100;
    return `${Number(percent.toPrecision(3))}%`;
  }
  if (spec?.format === "dbm") return `${Math.round(value)} dBm`;
  return `${Number(value.toPrecision(3))}`;
}

export function rowLabel(row) {
  const channels = row.channels;
  if (channels.length === 1) return `${channels[0]}`;
  return `${channels[0]}–${channels[channels.length - 1]}`;
}

export function rowTitle(band, row) {
  const width = row.channels.length === 1 ? "" : `（以前の記録。${row.width_mhz}MHz のまとまり）`;
  const dfs = row.dfs ? " DFS" : "";
  return `${BAND_LABELS[band]} ${row.channels.length === 1 ? "ch " : ""}${rowLabel(row)}${width}${dfs}`;
}

const pad = (n) => String(n).padStart(2, "0");

export function formatTime(ms) {
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatDate(ms) {
  const d = new Date(ms);
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

export function formatDateTime(ms) {
  return `${formatDate(ms)} ${formatTime(ms)}`;
}

export function formatClock(ms) {
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatSpan(fromMs, toMs) {
  const sameDay = new Date(fromMs).toDateString() === new Date(toMs - 1).toDateString();
  return sameDay
    ? `${formatDateTime(fromMs)}–${formatTime(toMs)}`
    : `${formatDateTime(fromMs)}–${formatDateTime(toMs)}`;
}

// date 入力の値（YYYY-MM-DD）
export function dateInputValue(ms) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// 指標が属する availability のグループ（docs/metrics.md）
export const METRIC_GROUPS = {
  busy_ratio: "survey", unreadable_ratio: "survey", false_alarm_ratio: "survey", edcca_ratio: "survey",
  strong_ratio: "survey", strong_62_ratio: "survey", ifs_rate: "survey", noise_mean: "survey", noise_background: "survey",
  channel_utilization: "bss_load", station_mean: "bss_load",
  nav_ratio: "airtime", airtime_ratio: "airtime",
  frame_rate: "frames", retry_ratio: "retry", bad_fcs_ratio: "fcs", rssi_mean: "rssi", snr_mean: "rssi",
  bss_primary: "bss", bss_overlap: "bss",
};

export const AVAILABILITY_LABELS = {
  supported: "取得できた",
  unsupported: "NIC か driver が提供しない",
  unavailable: "取得できない",
  not_tested: "まだ確かめていない",
};

export const REASON_LABELS = {
  capture_drops: "取りこぼしがあった（値は下限）",
  no_frames: "フレームを受信しなかった",
  undecodable: "フレームを解析できなかった",
  no_signal_field: "信号強度の情報がない",
  bad_fcs_only: "壊れたフレームしか受信しなかった",
  no_rate_info: "レートの情報がない",
  not_visited: "まだ主チャンネルとして受信していない",
  no_reports: "BSS Load を受信しなかった",
  driver_no_survey: "driver が survey を返さない",
  no_ir: "送信が禁止されたチャンネル",
};

export function availabilityText(availability) {
  if (!availability) return "";
  const state = AVAILABILITY_LABELS[availability.state] ?? availability.state;
  const reason = availability.reason ? `（${REASON_LABELS[availability.reason] ?? availability.reason}）` : "";
  return `${state}${reason}`;
}

// 経過時間の短い表示（12秒、3分、2時間）
export function formatAge(ms) {
  if (ms < 0) ms = 0;
  if (ms < 60000) return `${Math.round(ms / 1000)}秒`;
  if (ms < 3600000) return `${Math.round(ms / 60000)}分`;
  if (ms < 86400000) return `${Math.round(ms / 3600000)}時間`;
  return `${Math.round(ms / 86400000)}日`;
}

// 狭い場所に出す短い値（直近5分の画面の棒の上など）。単位は凡例や見出しで示す
export function formatCompact(metric, value) {
  const spec = METRICS[metric];
  if (spec?.format === "percent") {
    const percent = value * 100;
    return `${percent < 10 ? percent.toFixed(1) : percent.toFixed(0)}%`;
  }
  if (spec?.format === "dbm") return `${Math.round(value)}`;
  return value >= 10 ? value.toFixed(0) : value.toFixed(1);
}
