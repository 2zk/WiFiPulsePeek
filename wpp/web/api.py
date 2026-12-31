"""読み取り専用の API（docs/design.md「Web」）。応答の形は docs/api.md にある。

- DB は要求ごとに読み取り専用の接続（open_readonly）で開く。書き込みとコマンドの実行の経路は持たない。
- 引数は先に検証し、不正なら固定のエラーコードで 4xx を返す。DB を開けない・読めないときは 503。
- 粒度は範囲から決める: 24時間までは observation を 5分ごとに、それより長ければ rollup_15m を 15分ごとに、
  30日を超えたら1時間ごとにまとめる。1応答の点数が MAX_POINTS を超えるなら、列の長さを STEPS_MS の順に延ばす。
- 比率や平均は、足し合わせた量から読み出すときに計算する（docs/metrics.md）。分母が 0 か NULL なら null。
"""

import itertools
import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from wpp.aggregate.observation import (
    IFS_COLUMNS, IFS_UPPER_US, NHM_62_COLUMNS, NHM_BIN_COLUMNS, NHM_COUNT_US, NHM_EDGES_DBM,
)
from wpp.capture.plan import EXCLUDED_CHANNELS, CyclePlanner
from wpp.config import SamplingConfig
from wpp.radio.channels import bonded_center_channel, bonded_channels, center_frequency_mhz, channel_of
from wpp.radio.models import Channel
from wpp.store.db import BUCKET_MS, DAY_MS, RSSI_BAD_BINS, RSSI_BINS, SNR_BAD_BINS, SNR_BINS, open_readonly

BANDS = ("2ghz", "5ghz", "6ghz")
UNIT_WIDTHS_MHZ = (20, 80)  # 受信の単位の幅（config の sampling.width_mhz）
MINUTE_MS = 60 * 1000
HOUR_MS = 60 * MINUTE_MS
OBSERVATION_STEP_MS = 5 * MINUTE_MS  # 1巡（約 45 秒）が数回入る長さ。これより短いと、巡の合間が欠測に見える
LONG_RANGE_MS = 30 * DAY_MS
STEPS_MS = (OBSERVATION_STEP_MS, BUCKET_MS, HOUR_MS, 3 * HOUR_MS, 6 * HOUR_MS, DAY_MS)
MAX_POINTS = 100_000  # 1応答の点（行 × 列）の上限
MAX_RANGE_MS = 3650 * DAY_MS
DEFAULT_RANGE_MS = DAY_MS
MAX_EVENTS = 1000
# generation_started の計測の条件。/api/events の changes はこの順に並べる
CONDITION_KEYS = ("driver", "driver_modified", "units", "steps", "width_mhz", "dwell_ms_2ghz", "dwell_ms_5ghz", "dwell_ms_6ghz")
MAX_QUERY_LENGTH = 1024
STALE_AFTER_MS = 3 * MINUTE_MS  # heartbeat がこれより古ければ stale（1巡は約 45 秒）
CURRENT_WINDOW_MS = 5 * MINUTE_MS  # /api/channels の「最新値」に使う範囲
AVAILABILITY_GROUPS = ("coverage", "frames", "fcs", "retry", "rssi", "airtime", "bss", "bss_load", "survey")
STAGES = ("A", "B", "C", "D")


class ApiError(Exception):
    """固定のエラーコードで返す失敗。応答に入力の値は含めない。"""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Metric:
    """読み出すときに計算する指標。値 = sum(numerator) × scale / sum(denominator)。

    level が unit なら受信（主チャンネルごと）の量から、channel なら BSS の量から計算する。どちらも 20MHz の
    チャンネルごとの値。rollup_* はロールアップでの列の式（違うときだけ）。
    """

    name: str
    stage: str
    level: str
    unit: str
    numerator: str
    denominator: str
    scale: float = 1.0
    digits: int = 4
    reference: bool = False  # 参考値（段階の判定に使わない）
    rollup_numerator: str | None = None
    rollup_denominator: str | None = None

    def columns(self, rollup: bool) -> tuple[str, str]:
        if rollup:
            return self.rollup_numerator or self.numerator, self.rollup_denominator or self.denominator
        return self.numerator, self.denominator

    def value(self, numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or not denominator:
            return None
        return round(numerator * self.scale / denominator, self.digits)

    def describe(self) -> dict[str, object]:
        return {"name": self.name, "stage": self.stage, "level": self.level, "unit": self.unit,
                "reference": self.reference}


@dataclass(frozen=True)
class NoiseBackground(Metric):
    """空き時間の電波の強さの、低い側から share の点（dBm）。

    区間ごとの数を足し合わせてから、点の入る区間の中を直線で補って求める。最初と最後の区間は片側が開いているので、
    点がそこに入れば区切りの値（−106 か −75 dBm）にする。
    """

    numerator: str = ""
    denominator: str = ""
    share: float = 0.1

    def columns(self, rollup: bool) -> tuple[str, ...]:
        return NHM_BIN_COLUMNS

    def value(self, *counts: int | None) -> float | None:
        present = [count or 0 for count in counts]
        target = sum(present) * self.share
        if not target:
            return None
        below = 0
        for index, count in enumerate(present):
            if count and below + count >= target:
                break
            below += count
        if index == 0:
            return float(NHM_EDGES_DBM[0])
        if index == len(NHM_EDGES_DBM):
            return float(NHM_EDGES_DBM[-1])
        low, high = NHM_EDGES_DBM[index - 1:index + 1]
        return round(low + (high - low) * (target - below) / count, self.digits)


_UNREADABLE_MS = "survey_busy_ms - survey_rx_ms - survey_tx_ms"
METRICS: dict[str, Metric] = {metric.name: metric for metric in (
    Metric("busy_ratio", "A", "unit", "ratio", "survey_busy_ms", "survey_active_ms"),
    # busy のうち Wi-Fi として受信していなかった時間（改修版の rtw89 では誤検出 + EDCCA）。行（observation か
    # ロールアップの 1 行）ごとに負を 0 にし、rx か tx のない行は分母にも入れない。ロールアップの行の中で rx の
    # 有無が混ざると値が正しくない（改修版の rtw89 では起きない。docs/metrics.md）
    Metric("unreadable_ratio", "A", "unit", "ratio", f"max({_UNREADABLE_MS}, 0)",
           f"CASE WHEN {_UNREADABLE_MS} IS NULL THEN NULL ELSE survey_active_ms END"),
    # busy の内訳（改修版の rtw89 の monitor_survey）。分母は内訳を測れた時間で、内訳のない observation は
    # 分子にも分母にも入れない（6 列はいつも一緒に NULL になる）
    Metric("false_alarm_ratio", "A", "unit", "ratio", "survey_fa_cck_us + survey_fa_ofdm_us",
           "survey_detail_active_us"),
    # 接続していない rtw89 は EDCCA のしきい値を事実上無効にするので、起動の直後を除いて 0 になる
    Metric("edcca_ratio", "A", "unit", "ratio", "survey_edcca_us", "survey_detail_active_us"),
    # 使用中と判断しなかったのに −75 dBm 以上だった時間（改修版の rtw89 の monitor_survey）。分母は busy 比と同じく
    # 測れた時間の全体なので、busy 比とそのまま比べられる
    Metric("strong_ratio", "A", "unit", "ratio", NHM_BIN_COLUMNS[-1], "survey_nhm_active_us", scale=NHM_COUNT_US),
    # そのうち −62 dBm 以上だった時間（2.4GHz だけ）。分母は、これを測れた時間
    Metric("strong_62_ratio", "A", "unit", "ratio", NHM_62_COLUMNS[1], NHM_62_COLUMNS[0], scale=NHM_COUNT_US),
    # 空き時間（IFS）の回数（改修版の rtw89 の monitor_survey）。測れた時間 1 秒あたりで、測れなかった
    # observation は分子にも分母にも入れない
    Metric("ifs_rate", "A", "unit", "per_s", "survey_ifs_total", "survey_ifs_active_us", scale=1_000_000, digits=1),
    Metric("noise_mean", "A", "unit", "dBm", "noise_sum", "noise_count", digits=1),
    NoiseBackground("noise_background", "A", "unit", "dBm", digits=1),
    Metric("channel_utilization", "B", "channel", "ratio", "cu_sum", "bssload_reports", scale=1 / 255),
    Metric("station_mean", "B", "channel", "count", "sta_sum", "bssload_reports", digits=2),
    Metric("nav_ratio", "C", "unit", "ratio", "nav_us", "dwell_ms * 1000"),
    Metric("airtime_ratio", "C", "unit", "ratio", "airtime_est_us", "dwell_ms * 1000", reference=True),
    Metric("frame_rate", "D", "unit", "per_s", "frames_mgmt + frames_ctrl + frames_data", "dwell_ms",
           scale=1000, digits=2),
    Metric("retry_ratio", "D", "unit", "ratio", "retry_count", "retry_eligible"),
    Metric("bad_fcs_ratio", "D", "unit", "ratio", "fcs_bad", "fcs_good + fcs_bad"),
    Metric("rssi_mean", "D", "unit", "dBm", "rssi_sum", "rssi_count", digits=1),
    # 改修版の rtw89 が radiotap で渡す SNR。SNR の付いたフレーム（OFDM 以上）の平均で、FCS 不良を含む
    Metric("snr_mean", "D", "unit", "dB", "snr_sum", "snr_count", digits=1),
    Metric("bss_primary", "D", "channel", "count", "bss_primary", "visited", digits=2,
           rollup_numerator="bss_primary_sum", rollup_denominator="samples"),
    Metric("bss_overlap", "D", "channel", "count", "bss_overlap", "visited", digits=2,
           rollup_numerator="bss_overlap_sum", rollup_denominator="samples"),
)}
# 空き時間の長さの分布で足す列: 区間ごとの回数と総数
IFS_HIST_COLUMNS = IFS_COLUMNS[1:]
UNIT_METRICS = tuple(m for m in METRICS.values() if m.level == "unit")
CHANNEL_METRICS = tuple(m for m in METRICS.values() if m.level == "channel")


def _sums(metrics: Iterable[Metric], rollup: bool) -> str:
    """SELECT に書く、指標の列の合計の並び。"""
    return ", ".join(f"sum({column})" for metric in metrics for column in metric.columns(rollup))


def _metric_values(metrics: Iterable[Metric], sums: Sequence[float | None]) -> dict[str, float | None]:
    """_sums の並びの合計から、指標ごとの値を計算する（observation から読んだもの）。"""
    items = iter(sums)
    return {metric.name: metric.value(*itertools.islice(items, len(metric.columns(False)))) for metric in metrics}


@dataclass(frozen=True)
class Source:
    table: str
    time: str
    count: str  # セルの observation の数
    # 時刻の範囲で読むときの表の指定。統計（ANALYZE）がないと、SQLite は band で始まる索引を選んで
    # 30日分を読んでしまう（合成 DB で 24 時間の BSS のヒートマップが 0.5 秒、時刻の索引なら 20ms）
    by_time: str


SOURCES = {
    ("unit", False): Source("observation", "started_ms", "count(*)", "observation INDEXED BY observation_started"),
    ("unit", True): Source("rollup_15m", "bucket_start_ms", "sum(observations)", "rollup_15m"),
    ("channel", False): Source("observation_bss", "started_ms", "count(*)",
                               "observation_bss INDEXED BY observation_bss_started"),
    ("channel", True): Source("rollup_bss_15m", "bucket_start_ms", "sum(observations)", "rollup_bss_15m"),
}


@dataclass(frozen=True)
class Resolution:
    rollup: bool
    step_ms: int
    first_ms: int  # 最初の列の始まり（from を列の長さに切り下げたもの）
    end_ms: int

    @property
    def times(self) -> list[int]:
        return list(range(self.first_ms, self.end_ms, self.step_ms))


@dataclass(frozen=True)
class Row:
    """ヒートマップの行。unit_channel は主チャンネル（20MHz）。

    古い版の 80MHz の記録は、まとまりの中心チャンネル（42 など）を単位にしていた（is_block）。
    """

    band: str
    unit_channel: int
    width_mhz: int

    @property
    def is_block(self) -> bool:
        return self.width_mhz != 20 and bonded_center_channel(self.band, self.unit_channel, self.width_mhz) is None

    @property
    def channels(self) -> list[int]:
        return bonded_channels(self.unit_channel, self.width_mhz) if self.is_block else [self.unit_channel]


class Api:
    def __init__(self, db_path: Path, *, now_ms: Callable[[], int], width_mhz: int = 20,
                 observation_retention_days: int = 30) -> None:
        self._db_path = db_path
        self._now_ms = now_ms
        self._width_mhz = width_mhz  # 今の設定の受信幅。まだ観測していない単位の行を作るのに使う
        self._observation_retention_ms = observation_retention_days * DAY_MS
        # path → (受け付ける引数, 引数の検証, 実行)。検証は DB を開く前に行う
        self._routes: dict[str, tuple[tuple[str, ...], Callable[[dict[str, str], int], tuple], Callable[..., dict]]] = {
            "/api/status": ((), lambda params, now: (), self._status),
            "/api/channels": ((), lambda params, now: (), self._channels),
            "/api/heatmap": (("band", "metric", "from", "to"), _heatmap_args, self._heatmap),
            "/api/series": (("band", "channel", "metric", "from", "to"), _series_args, self._series),
            "/api/events": (("from", "to"), lambda params, now: parse_range(params, now), self._events),
        }

    def handles(self, path: str) -> bool:
        return path in self._routes

    def get(self, path: str, query: str) -> dict:
        """path の API を実行して、JSON にする dict を返す。失敗は ApiError。"""
        allowed, validate, handler = self._routes[path]
        now = self._now_ms()
        args = validate(parse_params(query, allowed), now)
        try:
            connection = open_readonly(self._db_path)
        except sqlite3.Error as error:
            raise ApiError(503, "db_unavailable") from error
        try:
            return handler(connection, now, *args)
        except sqlite3.Error as error:
            raise ApiError(503, "db_unavailable") from error
        finally:
            connection.close()

    # --- 各 API ---

    def _status(self, db: sqlite3.Connection, now: int) -> dict:
        row = db.execute(
            "SELECT state, driver, started_ms, heartbeat_ms, cycle, cycle_planned_ms, cycle_actual_ms, "
            "last_event_code, last_event_ms FROM sensor_status WHERE id = 1").fetchone()
        sensor = None
        if row is not None:
            keys = ("state", "driver", "started_ms", "heartbeat_ms", "cycle", "cycle_planned_ms", "cycle_actual_ms",
                    "last_event_code", "last_event_ms")
            sensor = dict(zip(keys, row, strict=True))
            planned, actual = sensor["cycle_planned_ms"], sensor["cycle_actual_ms"]
            sensor["cycle_ratio"] = round(actual / planned, 3) if planned and actual else None
            sensor["driver_module"] = _driver_module(db)
        return {
            "now_ms": now,
            "stale": _is_stale(sensor, now),
            "stale_after_ms": STALE_AFTER_MS,
            "sensor": sensor,
            "schema_version": db.execute("PRAGMA user_version").fetchone()[0],
        }

    def _channels(self, db: sqlite3.Connection, now: int) -> dict:
        since = now - CURRENT_WINDOW_MS
        status = db.execute("SELECT heartbeat_ms FROM sensor_status WHERE id = 1").fetchone()
        stale = _is_stale(None if status is None else {"heartbeat_ms": status[0]}, now)
        units = self._current_units(db, since)
        channel_values = self._current_channels(db, since)
        bands: dict[str, list[dict]] = {band: [] for band in BANDS}
        for band, channel, frequency, disabled, no_ir, radar, dfs, last_observed in db.execute(
                "SELECT band, channel, frequency_mhz, disabled, no_ir, radar, dfs, last_observed_ms "
                "FROM channel_catalog ORDER BY band, channel"):
            if band not in bands or (band, channel) in EXCLUDED_CHANNELS:
                continue
            unit = max((units[key] for key in _covering_units(band, channel) if key in units),
                       key=lambda item: item["observed_ms"], default=None)
            values = {m.name: None for m in METRICS.values()}
            availability = {group: {"state": "unavailable", "reason": None} for group in AVAILABILITY_GROUPS}
            if unit is not None:
                values.update(unit["values"])
                availability = unit["availability"]
            channel_item = channel_values.get((band, channel))
            if channel_item is not None:
                values.update(channel_item["values"])
                availability = {**availability, **channel_item["availability"]}
            if disabled:
                state = "disabled"
            elif stale:
                state = "stale"
            elif unit is None:
                state = "unavailable"
            else:
                state = "ok"
            bands[band].append({
                "channel": channel, "frequency_mhz": frequency, "disabled": bool(disabled), "no_ir": bool(no_ir),
                "radar": bool(radar), "dfs": bool(dfs), "last_primary_ms": last_observed, "state": state,
                "unit": None if unit is None else {k: unit[k] for k in ("unit_channel", "width_mhz", "channels",
                                                                        "observed_ms", "observations")},
                "stage": _best_stage(values), "values": values, "availability": availability,
            })
        return {"now_ms": now, "window_ms": CURRENT_WINDOW_MS, "stale": stale,
                "metrics": [m.describe() for m in METRICS.values()], "bands": bands}

    def _heatmap(self, db: sqlite3.Connection, now: int, band: str, metric: Metric, start: int, end: int) -> dict:
        rows = self._rows(db, band, metric, start, end)
        resolution = self._resolution(start, end, len(rows), now)
        source = SOURCES[(metric.level, resolution.rollup)]
        # GROUP BY に整数の定数を書くと列の番号とみなされるので、channel の幅（20）は SELECT にだけ書く
        group = "unit_channel, width_mhz" if metric.level == "unit" else "channel"
        key = group if metric.level == "unit" else "channel, 20"
        step, first = resolution.step_ms, resolution.first_ms
        if resolution.rollup and step == BUCKET_MS:
            # ロールアップの主キーは (列の始まり, band, 単位) なので、列が 15 分なら 1 行が 1 セル。
            # GROUP BY をしなければ、一時 B-tree での並べ替えが要らない（30 日で約 3 割速い）
            sql = (f"SELECT {key}, {source.time}, observations, {', '.join(metric.columns(True))} FROM {source.by_time} "
                   f"WHERE band = ? AND {source.time} >= ? AND {source.time} < ?")
            args: tuple = (band, first, resolution.end_ms)
        else:
            sql = (f"SELECT {key}, {source.time} - {source.time} % ? AS t, {source.count}, "
                   f"{_sums((metric,), resolution.rollup)} FROM {source.by_time} WHERE band = ? AND {source.time} >= ? "
                   f"AND {source.time} < ? GROUP BY {group}, t")
            args = (step, band, first, resolution.end_ms)
        columns = len(resolution.times)
        # 行ごとの (values, n)。値のないセルは null と 0 のまま
        cells = {(row.unit_channel, row.width_mhz): ([None] * columns, [0] * columns) for row in rows}
        for unit, width, t, count, *sums in db.execute(sql, args):
            item = cells.get((unit, width))
            if item is not None:  # 巡回から外したチャンネルなど、行にないものは出さない
                index = (t - first) // step
                item[0][index] = metric.value(*sums)
                item[1][index] = count
        dfs = self._dfs(db, band)
        out_rows = []
        for row in rows:
            values, counts = cells[(row.unit_channel, row.width_mhz)]
            out_rows.append({
                "unit_channel": row.unit_channel, "width_mhz": row.width_mhz, "channels": row.channels,
                "dfs": any(dfs.get(channel, False) for channel in row.channels),
                "values": values, "n": counts,
            })
        return {
            "band": band, "metric": metric.describe(), **self._frame(resolution),
            "coverage": self._coverage(db, resolution, now), "rows": out_rows,
        }

    def _series(self, db: sqlite3.Connection, now: int, band: str, channel: int, metric: Metric, start: int,
                end: int) -> dict:
        resolution = self._resolution(start, end, 1, now)
        source = SOURCES[(metric.level, resolution.rollup)]
        if metric.level == "unit":
            where, args = _unit_filter(band, channel)
        else:
            where, args = "band = ? AND channel = ?", [band, channel]
        cells = {
            t: (count, metric.value(*sums))
            for t, count, *sums in db.execute(
                f"SELECT {source.time} - {source.time} % ? AS t, {source.count}, {_sums((metric,), resolution.rollup)} "
                f"FROM {source.table} WHERE {where} AND {source.time} >= ? AND {source.time} < ? GROUP BY t",
                (resolution.step_ms, *args, resolution.first_ms, resolution.end_ms))
        }
        times = resolution.times
        unit_source = SOURCES[("unit", resolution.rollup)]
        unit_where, unit_args = _unit_filter(band, channel)
        bins = (RSSI_BINS, RSSI_BAD_BINS, SNR_BINS, SNR_BAD_BINS, IFS_HIST_COLUMNS, NHM_BIN_COLUMNS)
        sums = db.execute(
            f"SELECT {', '.join(f'sum({column})' for group in bins for column in group)} FROM {unit_source.table} "
            f"WHERE {unit_where} AND {unit_source.time} >= ? AND {unit_source.time} < ?",
            (*unit_args, resolution.first_ms, resolution.end_ms)).fetchone()
        hist, bad_hist, snr_hist, snr_bad_hist, ifs_sums, nhm_hist = (
            [value or 0 for value in sums[start:start + len(group)]]
            for start, group in zip((0, *itertools.accumulate(len(g) for g in bins)), bins))
        return {
            "band": band, "channel": channel, "metric": metric.describe(), **self._frame(resolution),
            "values": [cells.get(t, (0, None))[1] for t in times],
            "n": [cells.get(t, (0, None))[0] for t in times],
            "rssi_hist": hist,
            "rssi_bad_hist": bad_hist,  # rssi_hist のうち FCS 不良のフレームの分
            "snr_hist": snr_hist,  # SNR の分布（5 dB 刻み。改修版の rtw89 だけ）
            "snr_bad_hist": snr_bad_hist,  # snr_hist のうち FCS 不良のフレームの分
            # 空き時間の長さの分布（改修版の rtw89 だけ）。区間の上端は ifs_upper_us で、最後の区間は
            # それより長いもの（総数から区間の回数を引いた残り）
            "ifs_upper_us": list(IFS_UPPER_US),
            "ifs_hist": [*ifs_sums[:-1], max(ifs_sums[-1] - sum(ifs_sums[:-1]), 0)],
            # 空き時間の電波の強さの分布（改修版の rtw89 だけ）。区切りは nhm_edges_dbm で、値は時間（us）
            "nhm_edges_dbm": list(NHM_EDGES_DBM),
            "nhm_hist_us": [count * NHM_COUNT_US for count in nhm_hist],
        }

    def _events(self, db: sqlite3.Connection, now: int, start: int, end: int) -> dict:
        rows = db.execute(
            "SELECT at_ms, code, detail FROM event WHERE at_ms >= ? AND at_ms < ? ORDER BY at_ms, id LIMIT ?",
            (start, end, MAX_EVENTS + 1)).fetchall()
        events = [{"at_ms": at_ms, "code": code, "detail": _json_object(detail)} for at_ms, code, detail in rows]
        # 計測の条件の変化は、範囲より前の最後の generation_started から数える
        before = db.execute(
            "SELECT detail FROM event WHERE code = 'generation_started' AND at_ms < ? ORDER BY at_ms DESC, id DESC LIMIT 1",
            (start,)).fetchone()
        previous = _conditions(_json_object(before[0])) if before else {}
        for event in events:
            if event["code"] == "generation_started":
                current = _conditions(event["detail"])
                event["changes"] = _condition_changes(previous, current)
                previous = current
        return {"from": start, "to": end, "truncated": len(events) > MAX_EVENTS, "events": events[:MAX_EVENTS]}

    # --- 共通 ---

    def _resolution(self, start: int, end: int, rows: int, now: int) -> Resolution:
        span = end - start
        # 24時間を超えるか、observation の保持期間より前を含むならロールアップから取る
        rollup = span > DAY_MS or start < now - self._observation_retention_ms
        if not rollup:
            minimum = OBSERVATION_STEP_MS
        elif span <= LONG_RANGE_MS:
            minimum = BUCKET_MS
        else:
            minimum = HOUR_MS
        for step in STEPS_MS:
            if step < minimum:
                continue
            first = start - start % step
            columns = -(-(end - first) // step)
            if columns * max(rows, 1) <= MAX_POINTS:
                return Resolution(rollup, step, first, end)
        raise ApiError(400, "range_too_long")

    @staticmethod
    def _frame(resolution: Resolution) -> dict[str, object]:
        return {"from": resolution.first_ms, "to": resolution.end_ms, "step_ms": resolution.step_ms,
                "source": "rollup_15m" if resolution.rollup else "observation", "times": resolution.times}

    def _rows(self, db: sqlite3.Connection, band: str, metric: Metric, start: int, end: int) -> list[Row]:
        """行の並び。カタログの有効なチャンネル（unit の指標は、今の設定の受信幅の行）と、範囲内に値のある行を合わせる。

        巡回から外したチャンネルは、過去の値があっても出さない。
        """
        catalog = [
            Channel(band, channel, frequency, disabled=bool(disabled)) for channel, frequency, disabled in db.execute(
                "SELECT channel, frequency_mhz, disabled FROM channel_catalog WHERE band = ?", (band,))
        ]
        rows: set[Row] = set()
        if metric.level == "channel":
            rows.update(Row(band, item.channel, 20) for item in catalog if not item.disabled)
            found = db.execute(
                "SELECT DISTINCT channel, 20 FROM rollup_bss_15m WHERE band = ? AND bucket_start_ms >= ? "
                "AND bucket_start_ms < ?", (band, start - start % BUCKET_MS, end))
        else:
            planner = CyclePlanner(catalog, SamplingConfig(width_mhz=self._width_mhz), bands=(band,))
            rows.update(Row(band, step.channel.channel, step.width_mhz) for step in planner.steps())
            found = db.execute(
                "SELECT DISTINCT unit_channel, width_mhz FROM rollup_15m WHERE band = ? AND bucket_start_ms >= ? "
                "AND bucket_start_ms < ?", (band, start - start % BUCKET_MS, end))
        rows.update(Row(band, unit, width) for unit, width in found)
        shown = (row for row in rows if (band, row.unit_channel) not in EXCLUDED_CHANNELS)
        # 以前の 80MHz のまとまりの行は、20MHz のチャンネルの行と混ざらないよう最後に置く
        return sorted(shown, key=lambda row: (row.is_block, row.unit_channel, row.width_mhz))

    @staticmethod
    def _dfs(db: sqlite3.Connection, band: str) -> dict[int, bool]:
        return {channel: bool(dfs) for channel, dfs in db.execute(
            "SELECT channel, dfs FROM channel_catalog WHERE band = ?", (band,))}

    @staticmethod
    def _coverage(db: sqlite3.Connection, resolution: Resolution, now: int) -> list[float]:
        """列ごとに sensor が観測していた時間の割合（全帯域の dwell と切替の合計 / 列の長さ）。今の列は今までの長さで割る。

        「時刻 - 時刻 % 列の長さ」の式で GROUP BY すると索引の順を使えず、範囲の全行を並べ替えることになる。
        そのため、observation は列ごとに索引の範囲を読み、ロールアップは主キーの順に 15 分ごとに読んで Python でまとめる
        （合成 DB の 24 時間で 15ms → 6ms）。
        """
        step, first, end = resolution.step_ms, resolution.first_ms, resolution.end_ms
        busy: dict[int, int] = {}
        if resolution.rollup:
            for bucket, total in db.execute(
                    "SELECT bucket_start_ms, sum(dwell_ms + switch_ms) FROM rollup_15m "
                    "WHERE bucket_start_ms >= ? AND bucket_start_ms < ? GROUP BY bucket_start_ms", (first, end)):
                t = bucket - bucket % step
                busy[t] = busy.get(t, 0) + total
        else:
            for t, total in db.execute(
                    "WITH RECURSIVE col(t) AS (SELECT ? UNION ALL SELECT t + ? FROM col WHERE t + ? < ?) "
                    "SELECT t, (SELECT sum(dwell_ms + switch_ms) FROM observation INDEXED BY observation_started "
                    "WHERE started_ms >= col.t AND started_ms < col.t + ? AND started_ms < ?) FROM col",
                    (first, step, step, end, step, end)):
                if total is not None:
                    busy[t] = total
        coverage = []
        for t in resolution.times:
            length = min(t + resolution.step_ms, now) - t
            coverage.append(0.0 if length <= 0 else round(min(busy.get(t, 0) / length, 1.0), 3))
        return coverage

    @staticmethod
    def _current_units(db: sqlite3.Connection, since: int) -> dict[tuple[str, int, int], dict]:
        latest = dict(
            ((band, unit, width), availability) for band, unit, width, availability in db.execute(
                "SELECT band, unit_channel, width_mhz, availability FROM observation WHERE id IN "
                "(SELECT max(id) FROM observation INDEXED BY observation_started WHERE started_ms >= ? "
                "GROUP BY band, unit_channel, width_mhz)",
                (since,)))
        units = {}
        for band, unit, width, count, observed, *values in db.execute(
                f"SELECT band, unit_channel, width_mhz, count(*), max(started_ms), {_sums(UNIT_METRICS, False)} "
                "FROM observation INDEXED BY observation_started WHERE started_ms >= ? "
                "GROUP BY band, unit_channel, width_mhz", (since,)):
            row = Row(band, unit, width)
            units[(band, unit, width)] = {
                "unit_channel": unit, "width_mhz": width, "channels": row.channels, "observed_ms": observed,
                "observations": count,
                "values": _metric_values(UNIT_METRICS, values),
                "availability": decode_availability(latest.get((band, unit, width), "{}")),
            }
        return units

    @staticmethod
    def _current_channels(db: sqlite3.Connection, since: int) -> dict[tuple[str, int], dict]:
        items = {}
        for band, channel, visited, reports, *values in db.execute(
                f"SELECT band, channel, sum(visited), sum(bssload_reports), {_sums(CHANNEL_METRICS, False)} "
                "FROM observation_bss INDEXED BY observation_bss_started WHERE started_ms >= ? "
                "GROUP BY band, channel", (since,)):
            # bss と bss_load の availability は、主チャンネルの observation のものではなく、このチャンネルの量から決める
            items[(band, channel)] = {
                "values": _metric_values(CHANNEL_METRICS, values),
                "availability": {
                    "bss": _state("supported", None) if visited else _state("unavailable", "not_visited"),
                    "bss_load": _state("supported", None) if reports else _state("unavailable", "no_reports"),
                },
            }
        return items


# --- 引数の検証 ---

def parse_params(query: str, allowed: tuple[str, ...]) -> dict[str, str]:
    if len(query) > MAX_QUERY_LENGTH:
        raise ApiError(400, "invalid_parameter")
    try:
        parsed = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query), max_num_fields=len(allowed) + 1)
    except ValueError as error:
        raise ApiError(400, "invalid_parameter") from error
    if set(parsed) - set(allowed):
        raise ApiError(400, "unknown_parameter")
    if any(len(values) != 1 for values in parsed.values()):
        raise ApiError(400, "invalid_parameter")
    return {key: values[0] for key, values in parsed.items()}


def _required(params: Mapping[str, str], key: str) -> str:
    if key not in params:
        raise ApiError(400, "missing_parameter")
    return params[key]


def _integer(text: str, code: str) -> int:
    if not text.isascii() or not text.isdigit() or len(text) > 15:
        raise ApiError(400, code)
    return int(text)


def parse_band(params: Mapping[str, str]) -> str:
    band = _required(params, "band")
    if band not in BANDS:
        raise ApiError(400, "invalid_band")
    return band


def parse_channel(params: Mapping[str, str], band: str) -> int:
    channel = _integer(_required(params, "channel"), "invalid_channel")
    # 帯域のチャンネル番号の並びにないもの（2.4GHz の 15 など）は受け付けない
    if channel <= 0 or channel_of(band, center_frequency_mhz(band, channel)) != channel:
        raise ApiError(400, "invalid_channel")
    return channel


def parse_metric(params: Mapping[str, str]) -> Metric:
    metric = METRICS.get(_required(params, "metric"))
    if metric is None:
        raise ApiError(400, "invalid_metric")
    return metric


def parse_range(params: Mapping[str, str], now: int) -> tuple[int, int]:
    """from と to（UTC の epoch ミリ秒）。省略すると to は今、from は to の 24 時間前。"""
    end = _integer(params["to"], "invalid_range") if "to" in params else now
    start = _integer(params["from"], "invalid_range") if "from" in params else max(end - DEFAULT_RANGE_MS, 0)
    if start >= end:
        raise ApiError(400, "invalid_range")
    if end - start > MAX_RANGE_MS:
        raise ApiError(400, "range_too_long")
    return start, end


def _heatmap_args(params: Mapping[str, str], now: int) -> tuple[str, Metric, int, int]:
    return (parse_band(params), parse_metric(params), *parse_range(params, now))


def _series_args(params: Mapping[str, str], now: int) -> tuple[str, int, Metric, int, int]:
    band = parse_band(params)
    return (band, parse_channel(params, band), parse_metric(params), *parse_range(params, now))


# --- 補助 ---

def _covering_units(band: str, channel: int) -> list[tuple[str, int, int]]:
    """20MHz のチャンネルを主チャンネルにした受信の候補（band, unit_channel, width_mhz）。

    以前の 80MHz のまとまりの記録は、チャンネルごとの値ではないので含めない。
    """
    return [(band, channel, width) for width in UNIT_WIDTHS_MHZ]


def _unit_filter(band: str, channel: int) -> tuple[str, list[object]]:
    keys = _covering_units(band, channel)
    clause = " OR ".join("(unit_channel = ? AND width_mhz = ?)" for _ in keys)
    return f"band = ? AND ({clause})", [band, *(value for _, unit, width in keys for value in (unit, width))]


def _driver_module(db: sqlite3.Connection) -> dict | None:
    """最後の generation_started に残したドライバのモジュールの版。taint に O があればビルドしたもの（改修版）。"""
    row = db.execute("SELECT detail FROM event WHERE code = 'generation_started' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    detail = _json_object(row[0])
    taint = detail.get("module_taint")
    if not isinstance(taint, str):
        return None
    srcversion = detail.get("module_srcversion")
    return {"srcversion": srcversion if isinstance(srcversion, str) else None, "taint": taint, "modified": "O" in taint}


def _conditions(detail: Mapping[str, object]) -> dict[str, object]:
    """generation_started に残した計測の条件。記録のない項目は含めない。"""
    conditions: dict[str, object] = {}
    for key in ("driver", "units", "steps", "width_mhz"):
        if detail.get(key) is not None:
            conditions[key] = detail[key]
    taint = detail.get("module_taint")
    if isinstance(taint, str):
        conditions["driver_modified"] = "O" in taint
    dwell = detail.get("dwell_ms")
    if isinstance(dwell, dict):
        for band in BANDS:
            if dwell.get(band) is not None:
                conditions[f"dwell_ms_{band}"] = dwell[band]
    return conditions


def _condition_changes(previous: Mapping[str, object], current: Mapping[str, object]) -> list[dict]:
    """前と今の両方に記録があって、値が違う条件。記録のない古い版との比較では、その項目を数えない。"""
    return [{"key": key, "before": previous[key], "after": current[key]}
            for key in CONDITION_KEYS if key in previous and key in current and previous[key] != current[key]]


def _is_stale(sensor: Mapping[str, object] | None, now: int) -> bool:
    if sensor is None:
        return True
    heartbeat = sensor["heartbeat_ms"]
    return not isinstance(heartbeat, int) or now - heartbeat > STALE_AFTER_MS


def _best_stage(values: Mapping[str, float | None]) -> str | None:
    """値のある、最も上位の根拠の段階（docs/design.md「指標と根拠の段階」）。参考値は数えない。"""
    for stage in STAGES:
        if any(values.get(m.name) is not None for m in METRICS.values() if m.stage == stage and not m.reference):
            return stage
    return None


def _state(state: str, reason: str | None) -> dict[str, str | None]:
    return {"state": state, "reason": reason}


def decode_availability(text: str) -> dict[str, dict[str, str | None]]:
    """DB の availability（supported で理由のないグループは省いてある）を、全グループの形に戻す。"""
    stored = _json_object(text)
    result = {}
    for group in AVAILABILITY_GROUPS:
        item = stored.get(group)
        if isinstance(item, dict) and isinstance(item.get("state"), str):
            reason = item.get("reason")
            result[group] = _state(item["state"], reason if isinstance(reason, str) else None)
        else:
            result[group] = _state("supported", None)
    return result


def _json_object(text: str) -> dict:
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
