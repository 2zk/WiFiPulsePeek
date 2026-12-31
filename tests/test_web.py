import argparse
import http.client
import io
import json
import random
import re
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from wpp import serve
from wpp.aggregate.observation import (
    IFS_COLUMNS, NHM_62_COLUMNS, NHM_COLUMNS, NHM_EDGES_DBM, RSSI_BIN_COUNT, SNR_BIN_COUNT, ChannelBss, GroupAvailability, Observation,
)
from wpp.availability import Availability
from wpp.capture.plan import CyclePlanner, Step
from wpp.config import SamplingConfig, StorageConfig
from wpp.store.db import BUCKET_MS, DAY_MS, SURVEY_DETAIL_COLUMNS, Store, migrations
from wpp.store.synthetic import jp_txe_catalog, synthetic_observation
from wpp.web import api as api_module
from wpp.web.api import HOUR_MS, MAX_RANGE_MS, MINUTE_MS, STALE_AFTER_MS, Api, ApiError
from wpp.web.server import STATIC_FILES, ApiServer, RequestHandler

DAY_START = 1_795_996_800_000  # UTC の日の始まり
assert DAY_START % DAY_MS == 0
NOW = DAY_START + 2 * DAY_MS
NO_NHM = (None,) * len(NHM_COLUMNS)


def _catalog_item(item):  # 2.4GHz の 13 は無効、5GHz の 52〜144 は DFS にする
    if (item.band, item.channel) == ("2ghz", 13):
        return replace(item, disabled=True)
    if item.band == "5ghz" and 52 <= item.channel <= 144:
        return replace(item, dfs=True, radar=True)
    return item


CATALOG = [_catalog_item(item) for item in jp_txe_catalog()]
PLANNER = CyclePlanner(CATALOG, SamplingConfig(width_mhz=80))


def make_step(band: str, channel: int) -> Step:
    for unit in PLANNER.units:
        for member in unit.members:
            if (unit.band, member.channel) == (band, channel):
                return Step(unit, member, 1500)
    raise AssertionError("カタログにないチャンネル")


def bss(channel: int, *, visited: bool = True, overlap: int = 0, reports: int = 0, cu_sum: int = 0) -> ChannelBss:
    return ChannelBss(
        channel=channel, visited=visited, bss_primary=1 if visited else None, bss_overlap=overlap if visited else None,
        ssid_count=1 if visited else None, hidden_count=0 if visited else None, bss_seen=0, bssload_reports=reports,
        cu_sum=cu_sum, cu_max=None, sta_sum=0, sta_max=None,
    )


def observation(band: str, channel: int, started_ms: int, **changes: object) -> Observation:
    step = make_step(band, channel)
    base = synthetic_observation(random.Random(0), step, 0, started_ms)
    defaults: dict[str, object] = {
        "dwell_ms": 1000, "switch_ms": 200, "nav_us": 0, "survey_active_ms": 800, "survey_busy_ms": 200,
        "bss": (bss(channel),),
    }
    if "survey_active_ms" in changes and changes["survey_active_ms"] is None:
        defaults.update(dict.fromkeys((*SURVEY_DETAIL_COLUMNS, *IFS_COLUMNS, *NHM_62_COLUMNS)))  # survey がなければ内訳もない
        defaults["survey_nhm"] = NO_NHM
    return replace(base, **{**defaults, **changes})


def add_block_records(path: Path, started_ms: int) -> None:
    """古い版の形の記録。80MHz の観測を、まとまりの中心チャンネル（42）を単位にして残していた。"""
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE observation SET unit_channel = 42 WHERE channel = 36")
        connection.execute("UPDATE rollup_15m SET unit_channel = 42 WHERE unit_channel = 36")
        assert connection.execute("SELECT count(*) FROM observation WHERE unit_channel = 42 AND started_ms = ?",
                                  (started_ms,)).fetchone() == (1,)


class ApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "wpp.db"
        self.store = Store.open(StorageConfig(self.path, 30, 730))
        self.addCleanup(self.store.close)
        self.store.write_catalog(CATALOG, DAY_START)
        self.now = NOW
        self.api = Api(self.path, now_ms=lambda: self.now, width_mhz=80, observation_retention_days=30)

    def get(self, path: str, query: str = "") -> dict:
        return self.api.get(path, query)

    def error(self, path: str, query: str = "") -> tuple[int, str]:
        with self.assertRaises(ApiError) as caught:
            self.api.get(path, query)
        return caught.exception.status, caught.exception.code

    def heatmap(self, band: str, metric: str, start: int, end: int) -> dict:
        return self.get("/api/heatmap", f"band={band}&metric={metric}&from={start}&to={end}")

    @staticmethod
    def row(body: dict, unit_channel: int) -> dict:
        return next(row for row in body["rows"] if row["unit_channel"] == unit_channel)


class HeatmapTest(ApiTestCase):
    def test_observation_source_sums_before_dividing(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START + 1_000, nav_us=100_000),
            observation("5ghz", 36, DAY_START + 60_000, nav_us=300_000),
            observation("5ghz", 36, DAY_START + 10 * MINUTE_MS, nav_us=500_000),
        ])
        body = self.heatmap("5ghz", "nav_ratio", DAY_START, DAY_START + HOUR_MS)
        self.assertEqual((body["source"], body["step_ms"], len(body["times"])), ("observation", 5 * MINUTE_MS, 12))
        self.assertEqual(body["metric"], {"name": "nav_ratio", "stage": "C", "level": "unit", "unit": "ratio",
                                          "reference": False})
        row = self.row(body, 36)
        self.assertEqual((row["width_mhz"], row["channels"]), (80, [36]))
        # (100 + 300) ms / (1000 + 1000) ms。比率の平均ではなく、足し合わせてから割る
        self.assertEqual(row["values"][:3], [0.2, None, 0.5])
        self.assertEqual(row["n"][:3], [2, 0, 1])
        # 行はカタログから、まだ値のないチャンネルも含めて作る。80MHz で受信しても 20MHz ごと
        self.assertEqual([r["unit_channel"] for r in body["rows"]], [*range(36, 65, 4), *range(100, 145, 4)])
        self.assertTrue(self.row(body, 52)["dfs"])
        self.assertEqual(body["coverage"][:2], [round(2 * 1200 / (5 * MINUTE_MS), 3), 0.0])

    def test_missing_survey_is_null_not_zero(self) -> None:
        self.store.write_cycle([observation("5ghz", 36, DAY_START, survey_active_ms=None, survey_busy_ms=None)])
        row = self.row(self.heatmap("5ghz", "busy_ratio", DAY_START, DAY_START + HOUR_MS), 36)
        self.assertEqual((row["values"][0], row["n"][0]), (None, 1))

    def test_survey_ratio_uses_active_time(self) -> None:
        self.store.write_cycle([observation("2ghz", 6, DAY_START)])
        row = self.row(self.heatmap("2ghz", "busy_ratio", DAY_START, DAY_START + HOUR_MS), 6)
        self.assertEqual(row["values"][0], 0.25)  # 200 / 800（dwell の 1000 ではない）

    def test_unreadable_ratio(self) -> None:
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_busy_ms=200, survey_rx_ms=120, survey_tx_ms=0),
            # rx が busy を超えたら（driver の丸めなど）、この observation は 0 として数える
            observation("2ghz", 6, DAY_START + MINUTE_MS, survey_busy_ms=100, survey_rx_ms=140, survey_tx_ms=0),
            # rx のない driver では値なし。分母にも入れない
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, survey_rx_ms=None, survey_tx_ms=None),
        ])
        body = self.heatmap("2ghz", "unreadable_ratio", DAY_START, DAY_START + HOUR_MS)
        row = self.row(body, 6)
        self.assertEqual(body["metric"]["stage"], "A")
        self.assertEqual(row["values"][0], 0.05)  # (80 + 0) / (800 + 800)
        self.assertEqual((row["values"][4], row["n"][4]), (None, 1))
        # ロールアップでは 15 分の行ごとに負を 0 にする: (300 − 260) / 1600
        body = self.heatmap("2ghz", "unreadable_ratio", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        self.assertEqual(body["source"], "rollup_15m")
        index = body["times"].index(DAY_START)
        row = self.row(body, 6)
        self.assertEqual(row["values"][index:index + 2], [0.025, None])
        self.assertEqual(row["n"][index:index + 2], [2, 1])

    def test_unreadable_ratio_paths(self) -> None:
        # tx も引く。rx だけがない observation は数えない
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_busy_ms=400, survey_rx_ms=200, survey_tx_ms=40),
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, survey_busy_ms=100, survey_rx_ms=140, survey_tx_ms=0),
            observation("2ghz", 6, DAY_START + 40 * MINUTE_MS, survey_rx_ms=None, survey_tx_ms=0),
        ])
        # 1 時間の列: 15 分の行ごとに負を 0 にしてから足す。(160 + 0) / (800 + 800)
        body = self.heatmap("2ghz", "unreadable_ratio", NOW - 31 * DAY_MS, NOW)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", HOUR_MS))
        index = body["times"].index(DAY_START)
        self.assertEqual((self.row(body, 6)["values"][index], self.row(body, 6)["n"][index]), (0.1, 3))
        series = self.get("/api/series", f"band=2ghz&channel=6&metric=unreadable_ratio&from={DAY_START}"
                                         f"&to={DAY_START + HOUR_MS}")
        self.assertEqual(series["values"][0], 0.2)  # (400 − 200 − 40) / 800
        self.assertEqual(series["values"][4], 0.0)
        self.assertEqual((series["values"][8], series["n"][8]), (None, 1))

    def test_unreadable_ratio_current_value(self) -> None:
        self.store.write_status(at_ms=NOW - 1_000, state="running")
        self.store.write_cycle([observation("2ghz", 6, NOW - 60_000, survey_busy_ms=400, survey_rx_ms=200,
                                            survey_tx_ms=0)])
        two = {item["channel"]: item for item in self.get("/api/channels")["bands"]["2ghz"]}
        self.assertEqual(two[6]["values"]["unreadable_ratio"], 0.25)
        self.assertEqual(two[6]["stage"], "A")

    def test_false_alarm_and_edcca_ratio(self) -> None:
        no_detail = dict.fromkeys(SURVEY_DETAIL_COLUMNS)
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_detail_active_us=800_000, survey_fa_cck_us=200_000,
                        survey_fa_ofdm_us=40_000, survey_edcca_us=8_000),
            # 内訳のない observation（内訳を返さない版の driver など）は、同じ 15 分にあっても分母に入れない
            observation("2ghz", 6, DAY_START + MINUTE_MS, **no_detail),
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, **no_detail),
        ])
        for metric, expected in (("false_alarm_ratio", 0.3), ("edcca_ratio", 0.01)):
            with self.subTest(metric=metric):
                body = self.heatmap("2ghz", metric, DAY_START, DAY_START + HOUR_MS)
                self.assertEqual(body["metric"]["stage"], "A")
                row = self.row(body, 6)
                self.assertEqual(row["values"][0], expected)
                self.assertEqual((row["values"][4], row["n"][4]), (None, 1))
                # ロールアップでも、内訳を測れた時間だけで割る（survey_active_ms の 1600 ではない）
                body = self.heatmap("2ghz", metric, DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
                self.assertEqual(body["source"], "rollup_15m")
                index = body["times"].index(DAY_START)
                row = self.row(body, 6)
                self.assertEqual(row["values"][index:index + 2], [expected, None])
                self.assertEqual(row["n"][index:index + 2], [2, 1])

    def test_false_alarm_ratio_current_value(self) -> None:
        self.store.write_status(at_ms=NOW - 1_000, state="running")
        self.store.write_cycle([observation("2ghz", 6, NOW - 60_000, survey_detail_active_us=800_000,
                                            survey_fa_cck_us=100_000, survey_fa_ofdm_us=60_000, survey_edcca_us=0)])
        # survey はあるが内訳を返さない driver では null。段階は busy 比で A のまま
        self.store.write_cycle([observation("2ghz", 1, NOW - 60_000, **dict.fromkeys(SURVEY_DETAIL_COLUMNS))])
        two = {item["channel"]: item for item in self.get("/api/channels")["bands"]["2ghz"]}
        self.assertEqual((two[6]["values"]["false_alarm_ratio"], two[6]["values"]["edcca_ratio"]), (0.2, 0.0))
        self.assertEqual((two[1]["values"]["false_alarm_ratio"], two[1]["values"]["edcca_ratio"]), (None, None))
        self.assertEqual((two[1]["stage"], two[1]["availability"]["survey"]["state"]), ("A", "supported"))

    def test_false_alarm_ratio_series_and_hour_columns(self) -> None:
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_detail_active_us=800_000, survey_fa_cck_us=200_000,
                        survey_fa_ofdm_us=40_000, survey_edcca_us=0),
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, survey_detail_active_us=800_000,
                        survey_fa_cck_us=40_000, survey_fa_ofdm_us=0, survey_edcca_us=0),
            observation("2ghz", 6, DAY_START + 40 * MINUTE_MS, **dict.fromkeys(SURVEY_DETAIL_COLUMNS)),
        ])
        series = self.get("/api/series", f"band=2ghz&channel=6&metric=false_alarm_ratio&from={DAY_START}"
                                         f"&to={DAY_START + HOUR_MS}")
        self.assertEqual([series["values"][i] for i in (0, 4, 8)], [0.3, 0.05, None])
        # 1 時間の列: 内訳を測れた時間だけで割る。(240 + 40) / (800 + 800) ミリ秒
        body = self.heatmap("2ghz", "false_alarm_ratio", NOW - 31 * DAY_MS, NOW)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", HOUR_MS))
        index = body["times"].index(DAY_START)
        self.assertEqual((self.row(body, 6)["values"][index], self.row(body, 6)["n"][index]), (0.175, 3))

    def test_disabled_channels_have_no_row(self) -> None:
        body = self.heatmap("2ghz", "frame_rate", DAY_START, DAY_START + HOUR_MS)
        self.assertEqual([r["unit_channel"] for r in body["rows"]], list(range(1, 13)))

    def test_excluded_channel_has_no_row_even_with_past_values(self) -> None:
        self.store.write_cycle([replace(observation("2ghz", 1, DAY_START), channel=14, frequency_mhz=2484,
                                        center_frequency_mhz=2484, channels=(14,), bss=(bss(14),))])

        def shown(metric: str, end: int) -> bool:
            rows = self.heatmap("2ghz", metric, DAY_START, end)["rows"]
            return 14 in [row["unit_channel"] for row in rows]

        for metric in ("busy_ratio", "bss_primary"):
            for end in (DAY_START + HOUR_MS, DAY_START + 6 * DAY_MS):  # observation とロールアップ
                with self.subTest(metric=metric, end=end):
                    self.assertFalse(shown(metric, end))
                    with patch.object(api_module, "EXCLUDED_CHANNELS", frozenset()):
                        self.assertTrue(shown(metric, end))  # 記録は DB に残っている

    def test_rollup_source_for_longer_ranges(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START + 1_000, nav_us=100_000),
            observation("5ghz", 36, DAY_START + 14 * MINUTE_MS, nav_us=300_000),
        ])
        body = self.heatmap("5ghz", "nav_ratio", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", BUCKET_MS))
        index = body["times"].index(DAY_START)
        row = self.row(body, 36)
        self.assertEqual((row["values"][index], row["n"][index]), (0.2, 2))

    def test_rollup_coverage_sums_all_bands(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START + 1_000, dwell_ms=60_000),
            observation("2ghz", 6, DAY_START + 2_000, dwell_ms=60_000),
            observation("2ghz", 6, DAY_START + BUCKET_MS, dwell_ms=30_000),
        ])
        body = self.heatmap("5ghz", "nav_ratio", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", BUCKET_MS))
        index = body["times"].index(DAY_START)
        # 帯域を問わず、dwell と切替の合計 / 15 分
        self.assertEqual(body["coverage"][index:index + 3],
                         [round(2 * 60_200 / BUCKET_MS, 3), round(30_200 / BUCKET_MS, 3), 0.0])

    def test_hour_columns_sum_their_quarter_hours(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START, dwell_ms=60_000, nav_us=6_000_000),
            observation("5ghz", 36, DAY_START + 20 * MINUTE_MS, dwell_ms=60_000, nav_us=18_000_000),
        ])
        body = self.heatmap("5ghz", "nav_ratio", NOW - 31 * DAY_MS, NOW)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", HOUR_MS))
        index = body["times"].index(DAY_START)
        row = self.row(body, 36)
        # 2 つの 15 分を足してから割る: (6 + 18) 秒 / 120 秒
        self.assertEqual((row["values"][index], row["n"][index]), (0.2, 2))
        self.assertEqual(body["coverage"][index], round(2 * 60_200 / HOUR_MS, 3))

    def test_columns_are_cut_at_to_and_now(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START + 6 * MINUTE_MS),
            observation("5ghz", 36, DAY_START + 8 * MINUTE_MS),  # to より後
        ])
        body = self.heatmap("5ghz", "nav_ratio", DAY_START + 1, DAY_START + 7 * MINUTE_MS)
        self.assertEqual((body["from"], len(body["times"])), (DAY_START, 2))
        self.assertEqual(self.row(body, 36)["n"], [0, 1])
        self.assertEqual(body["coverage"], [0.0, round(1_200 / (5 * MINUTE_MS), 3)])
        # 今の列は、今までの長さで割る
        self.now = DAY_START + 7 * MINUTE_MS
        body = self.get("/api/heatmap", "band=5ghz&metric=nav_ratio")
        self.assertEqual(body["coverage"][-1], round(1_200 / (2 * MINUTE_MS), 3))

    def test_old_block_records_are_separate_rows(self) -> None:
        self.store.write_cycle([observation("5ghz", 36, DAY_START, nav_us=100_000)])
        add_block_records(self.path, DAY_START)
        self.store.write_cycle([observation("5ghz", 40, DAY_START + MINUTE_MS, nav_us=300_000)])
        for end in (DAY_START + HOUR_MS, DAY_START + 6 * DAY_MS):  # observation とロールアップ
            body = self.heatmap("5ghz", "nav_ratio", DAY_START, end)
            block = body["rows"][-1]  # 20MHz のチャンネルの行の後に置く
            self.assertEqual((block["unit_channel"], block["channels"]), (42, [36, 40, 44, 48]))
            self.assertEqual([self.row(body, channel)["values"][0] for channel in (36, 40, 42)], [None, 0.3, 0.1])

    def test_over_thirty_days_uses_hours(self) -> None:
        body = self.heatmap("5ghz", "nav_ratio", NOW - 31 * DAY_MS, NOW)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", HOUR_MS))

    def test_old_ranges_use_rollup(self) -> None:
        start = NOW - 40 * DAY_MS
        body = self.heatmap("5ghz", "nav_ratio", start, start + HOUR_MS)
        self.assertEqual((body["source"], body["step_ms"]), ("rollup_15m", BUCKET_MS))

    def test_points_are_capped_by_longer_steps(self) -> None:
        body = self.heatmap("5ghz", "bss_overlap", NOW - 3000 * DAY_MS, NOW)
        self.assertLessEqual(len(body["times"]) * len(body["rows"]), api_module.MAX_POINTS)
        self.assertEqual(body["step_ms"], DAY_MS)
        self.assertEqual(body["from"] % body["step_ms"], 0)

    def test_default_range_is_last_day(self) -> None:
        body = self.get("/api/heatmap", "band=6ghz&metric=frame_rate")
        self.assertEqual((body["from"], body["to"], body["source"]), (NOW - DAY_MS, NOW, "observation"))

    def test_channel_metrics_per_20mhz(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START, bss=(bss(36, overlap=3, reports=2, cu_sum=255),)),
            observation("5ghz", 40, DAY_START, bss=(bss(40, visited=False),)),
            observation("5ghz", 44, DAY_START, bss=(bss(44, overlap=1),)),
        ])
        body = self.heatmap("5ghz", "bss_overlap", DAY_START, DAY_START + HOUR_MS)
        self.assertEqual(len(body["rows"]), 20)
        self.assertEqual(self.row(body, 36)["channels"], [36])
        self.assertEqual((self.row(body, 36)["values"][0], self.row(body, 40)["values"][0]), (3.0, None))
        self.assertEqual(self.row(body, 40)["n"][0], 1)  # 受信はしたが、まだ主チャンネルにしていない
        utilization = self.heatmap("5ghz", "channel_utilization", DAY_START, DAY_START + HOUR_MS)
        self.assertEqual(self.row(utilization, 36)["values"][0], 0.5)
        self.assertIsNone(self.row(utilization, 44)["values"][0])  # BSS Load がない

    def test_channel_metrics_from_rollup(self) -> None:
        self.store.write_cycle([
            observation("5ghz", 36, DAY_START, bss=(bss(36, overlap=3),)),
            observation("5ghz", 40, DAY_START, bss=(bss(40, visited=False),)),
            observation("5ghz", 36, DAY_START + MINUTE_MS, bss=(bss(36, overlap=1),)),
            observation("5ghz", 40, DAY_START + MINUTE_MS, bss=(bss(40),)),
        ])
        body = self.heatmap("5ghz", "bss_overlap", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        index = body["times"].index(DAY_START)
        self.assertEqual(self.row(body, 36)["values"][index], 2.0)
        self.assertEqual((self.row(body, 40)["values"][index], self.row(body, 40)["n"][index]), (0.0, 2))


class SeriesTest(ApiTestCase):
    def test_unit_metric_is_per_channel(self) -> None:
        hist = tuple(3 if index == 6 else 0 for index in range(RSSI_BIN_COUNT))
        bad_hist = tuple(1 if index == 6 else 0 for index in range(RSSI_BIN_COUNT))
        snr_hist = tuple(2 if index in (0, 8) else 0 for index in range(SNR_BIN_COUNT))
        snr_bad_hist = tuple(2 if index == 0 else 0 for index in range(SNR_BIN_COUNT))
        self.store.write_cycle([
            observation("5ghz", 44, DAY_START, nav_us=100_000, rssi_hist=hist, rssi_bad_hist=bad_hist,
                        snr_hist=snr_hist, snr_bad_hist=snr_bad_hist),
            observation("5ghz", 36, DAY_START, nav_us=900_000),
        ])
        add_block_records(self.path, DAY_START)  # 36 の記録を、以前のまとまりの形にする。44 の系列には混ぜない
        body = self.get("/api/series", f"band=5ghz&channel=44&metric=nav_ratio&from={DAY_START}&to={DAY_START + HOUR_MS}")
        self.assertEqual((body["band"], body["channel"], body["step_ms"]), ("5ghz", 44, 5 * MINUTE_MS))
        self.assertEqual((body["values"][0], body["n"][0]), (0.1, 1))
        self.assertEqual(body["rssi_hist"], list(hist))
        self.assertEqual(body["rssi_bad_hist"], list(bad_hist))
        self.assertEqual((body["snr_hist"], body["snr_bad_hist"]), (list(snr_hist), list(snr_bad_hist)))

    def test_snr_mean(self) -> None:
        # SNR の平均。SNR を返さない driver の行（snr_count が 0）は値なし
        self.store.write_cycle([
            observation("5ghz", 44, DAY_START, snr_count=4, snr_sum=100),
            observation("5ghz", 48, DAY_START, snr_count=0, snr_sum=0),
        ])
        for channel, value in ((44, 25.0), (48, None)):
            body = self.get("/api/series", f"band=5ghz&channel={channel}&metric=snr_mean&from={DAY_START}&to={DAY_START + HOUR_MS}")
            self.assertEqual(body["values"][0], value)

    def test_ifs_rate_and_hist(self) -> None:
        # 空き時間。回数は測れた時間 1 秒あたり。数えていない observation は分子にも分母にも入れない
        counted = dict(zip(IFS_COLUMNS, (400_000, 0, 40, 20, 10, 90), strict=True))
        no_ifs = dict.fromkeys(IFS_COLUMNS)
        self.store.write_cycle([
            observation("5ghz", 44, DAY_START, **counted),
            observation("5ghz", 44, DAY_START + MINUTE_MS, **no_ifs),
            observation("5ghz", 44, DAY_START + 20 * MINUTE_MS, **no_ifs),
            observation("5ghz", 48, DAY_START, **no_ifs),
        ])
        body = self.get("/api/series", f"band=5ghz&channel=44&metric=ifs_rate&from={DAY_START}&to={DAY_START + HOUR_MS}")
        self.assertEqual(body["metric"]["stage"], "A")
        self.assertEqual((body["values"][0], body["values"][4], body["n"][4]), (225.0, None, 1))
        # 分布の最後の区間は、総数から区間の回数を引いた残り（512us より長い）
        self.assertEqual((body["ifs_upper_us"], body["ifs_hist"]), ([8, 32, 128, 512], [0, 40, 20, 10, 20]))
        body = self.get("/api/series", f"band=5ghz&channel=48&metric=ifs_rate&from={DAY_START}&to={DAY_START + HOUR_MS}")
        self.assertEqual((body["values"][0], body["ifs_hist"]), (None, [0, 0, 0, 0, 0]))
        # ロールアップでも、数えた時間だけで割る
        heatmap = self.heatmap("5ghz", "ifs_rate", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        self.assertEqual(heatmap["source"], "rollup_15m")
        index = heatmap["times"].index(DAY_START)
        self.assertEqual(self.row(heatmap, 44)["values"][index:index + 2], [225.0, None])

    def test_strong_ratio_and_noise_background(self) -> None:
        # 空き時間の電波の強さの分布。1 つの数は 4us。分布のない observation は分子にも分母にも入れない
        quiet = (400_000, 0, 0, 0, 10_000, 40_000, 0, 0, 0, 0, 0, 0)  # −100〜−97 に 2 割、−97〜−94 dBm に 8 割
        loud = (400_000, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 50_000)  # すべて −75 dBm 以上
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_nhm=quiet),
            observation("2ghz", 6, DAY_START + MINUTE_MS, survey_nhm=loud),
            observation("2ghz", 6, DAY_START + 2 * MINUTE_MS, survey_nhm=NO_NHM),
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, survey_nhm=NO_NHM),
            observation("2ghz", 6, DAY_START + 30 * MINUTE_MS, survey_nhm=loud),
            observation("2ghz", 6, DAY_START + 45 * MINUTE_MS, survey_nhm=(400_000, 9, *(0,) * 10)),
            observation("2ghz", 6, DAY_START + 50 * MINUTE_MS, survey_nhm=(400_000, *(0,) * 11)),  # 空き時間がない
        ])
        span = f"&from={DAY_START}&to={DAY_START + HOUR_MS}"
        strong = self.get("/api/series", f"band=2ghz&channel=6&metric=strong_ratio{span}")
        self.assertEqual((strong["metric"]["stage"], strong["metric"]["unit"]), ("A", "ratio"))
        self.assertEqual([strong["values"][i] for i in (0, 4, 6, 9, 10)], [0.25, None, 0.5, 0.0, 0.0])
        noise = self.get("/api/series", f"band=2ghz&channel=6&metric=noise_background{span}")
        self.assertEqual((noise["metric"]["stage"], noise["metric"]["unit"]), ("A", "dBm"))
        # 10 万のうち低い側 10%（1 万）の点は、−100〜−97 dBm の区間の上端。端の区間に入れば区切りの値にする
        self.assertEqual([noise["values"][i] for i in (0, 4, 6, 9, 10)], [-97.0, None, -75.0, -106.0, None])
        self.assertEqual(noise["nhm_edges_dbm"], list(NHM_EDGES_DBM))
        self.assertEqual(noise["nhm_hist_us"], [36, 0, 0, 40_000, 160_000, 0, 0, 0, 0, 0, 400_000])
        # 区間の中は直線で補う: 5 万のうち 5,000 の点は、1 万ある −100〜−97 dBm の区間の中央
        self.store.write_cycle([observation("2ghz", 1, NOW - MINUTE_MS, survey_nhm=quiet),
                                observation("2ghz", 11, NOW - MINUTE_MS, survey_nhm=NO_NHM)])
        two = {item["channel"]: item["values"] for item in self.get("/api/channels")["bands"]["2ghz"]}
        self.assertEqual((two[1]["noise_background"], two[1]["strong_ratio"], two[1]["busy_ratio"]), (-98.5, 0.0, 0.25))
        self.assertEqual((two[11]["noise_background"], two[11]["strong_ratio"], two[11]["busy_ratio"]), (None, None, 0.25))
        # ロールアップ（15 分ごとと、30 日を超える 1 時間ごと）でも、区間の数を足し合わせてから計算する。1 時間の列には
        # 強い電波だけの dwell も入るので、点は次の区間に移る
        for days, expected in ((6, [-97.0, None, -75.0, -106.0]), (40, [-96.6])):
            heatmap = self.heatmap("2ghz", "noise_background", DAY_START - days * DAY_MS, DAY_START + DAY_MS)
            self.assertEqual(heatmap["source"], "rollup_15m")
            index = heatmap["times"].index(DAY_START)
            self.assertEqual(self.row(heatmap, 6)["values"][index:index + len(expected)], expected)

    def test_strong_62_ratio(self) -> None:
        # −62 dBm 以上だった時間（2.4GHz だけ）。測っていない observation は分子にも分母にも入れない
        none = dict.fromkeys(NHM_62_COLUMNS)
        self.store.write_cycle([
            observation("2ghz", 6, DAY_START, survey_nhm_62_active_us=400_000, survey_nhm_62_count=25_000),
            observation("2ghz", 6, DAY_START + MINUTE_MS, **none),
            observation("2ghz", 6, DAY_START + 20 * MINUTE_MS, **none),
            observation("2ghz", 6, DAY_START + 30 * MINUTE_MS, survey_nhm_62_active_us=400_000, survey_nhm_62_count=0),
        ])
        body = self.get("/api/series",
                        f"band=2ghz&channel=6&metric=strong_62_ratio&from={DAY_START}&to={DAY_START + HOUR_MS}")
        self.assertEqual((body["metric"]["stage"], body["metric"]["unit"]), ("A", "ratio"))
        self.assertEqual([body["values"][i] for i in (0, 4, 6)], [0.25, None, 0.0])
        heatmap = self.heatmap("2ghz", "strong_62_ratio", DAY_START - 6 * DAY_MS, DAY_START + DAY_MS)
        self.assertEqual(heatmap["source"], "rollup_15m")
        index = heatmap["times"].index(DAY_START)
        self.assertEqual(self.row(heatmap, 6)["values"][index:index + 3], [0.25, None, 0.0])

    def test_channel_metric(self) -> None:
        self.store.write_cycle([observation("6ghz", 5, DAY_START, bss=(bss(5, overlap=4),))])
        body = self.get("/api/series", f"band=6ghz&channel=5&metric=bss_overlap&from={DAY_START}&to={DAY_START + HOUR_MS}")
        self.assertEqual(body["values"][0], 4.0)

    def test_invalid_channels(self) -> None:
        for band, channel in (("2ghz", "15"), ("2ghz", "0"), ("6ghz", "234"), ("5ghz", "-1"), ("5ghz", "4a"),
                              ("5ghz", "١"), ("5ghz", "")):
            with self.subTest(band=band, channel=channel):
                self.assertEqual(self.error("/api/series", f"band={band}&channel={channel}&metric=nav_ratio"),
                                 (400, "invalid_channel"))


class ParameterTest(ApiTestCase):
    def test_errors_have_fixed_codes(self) -> None:
        cases = {
            "band=7ghz&metric=nav_ratio": "invalid_band",
            "metric=nav_ratio": "missing_parameter",
            "band=5ghz&metric=score": "invalid_metric",
            "band=5ghz&metric=nav_ratio&limit=1": "unknown_parameter",
            "band=5ghz&band=6ghz&metric=nav_ratio": "invalid_parameter",
            "band=5ghz&metric=nav_ratio&from=10&to=10": "invalid_range",
            "band=5ghz&metric=nav_ratio&from=1.5": "invalid_range",
            "band=5ghz&metric=nav_ratio&to=-1": "invalid_range",
            f"band=5ghz&metric=nav_ratio&from=0&to={MAX_RANGE_MS + 1}": "range_too_long",
            "band=5ghz&metric=nav_ratio&" + "x" * 2000: "invalid_parameter",
            "band": "invalid_parameter",
        }
        for query, code in cases.items():
            with self.subTest(query=query[:40]):
                self.assertEqual(self.error("/api/heatmap", query), (400, code))

    def test_parameters_are_checked_before_the_db(self) -> None:
        self.path.unlink()
        self.assertEqual(self.error("/api/heatmap", "band=7ghz&metric=nav_ratio"), (400, "invalid_band"))

    def test_status_takes_no_parameters(self) -> None:
        self.assertEqual(self.error("/api/status", "verbose=1"), (400, "unknown_parameter"))


class DatabaseFailureTest(unittest.TestCase):
    def test_missing_db_is_503_and_not_created(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wpp.db"
            api = Api(path, now_ms=lambda: NOW)
            for route in ("/api/status", "/api/channels", "/api/events"):
                with self.subTest(route=route), self.assertRaises(ApiError) as caught:
                    api.get(route, "")
                self.assertEqual((caught.exception.status, caught.exception.code), (503, "db_unavailable"))
            self.assertFalse(path.exists())

    def test_db_without_schema_is_503(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wpp.db"
            path.write_bytes(b"")
            with self.assertRaises(ApiError) as caught:
                Api(path, now_ms=lambda: NOW).get("/api/status", "")
            self.assertEqual(caught.exception.status, 503)


class StatusTest(ApiTestCase):
    def test_no_sensor_yet_is_stale(self) -> None:
        body = self.get("/api/status")
        self.assertEqual((body["sensor"], body["stale"], body["schema_version"]), (None, True, len(migrations())))

    def test_sensor_status(self) -> None:
        self.store.write_status(at_ms=NOW - 10_000, state="running", driver="rtw89_8852cu", started_ms=NOW - HOUR_MS,
                                cycle=12, planned_ms=44_500, actual_ms=48_800.4)
        body = self.get("/api/status")
        self.assertFalse(body["stale"])
        self.assertEqual(body["sensor"]["cycle_ratio"], round(48_800 / 44_500, 3))
        self.assertEqual(body["sensor"]["driver"], "rtw89_8852cu")
        self.now = NOW - 10_000 + STALE_AFTER_MS + 1
        self.assertTrue(self.get("/api/status")["stale"])

    def test_driver_module_from_last_generation(self) -> None:
        self.store.write_status(at_ms=NOW - 10_000, state="running", driver="rtw89_8852cu", started_ms=NOW - HOUR_MS)
        self.assertIsNone(self.get("/api/status")["sensor"]["driver_module"])  # イベントがない
        self.store.write_event("generation_started", NOW - 2 * HOUR_MS, {"driver": "rtw89_8852cu"})
        self.assertIsNone(self.get("/api/status")["sensor"]["driver_module"])  # 版を残す前の sensor
        self.store.write_event("generation_started", NOW - HOUR_MS,
                               {"driver": "rtw89_8852cu", "module_srcversion": "ABC", "module_taint": "OE"})
        self.store.write_event("device_lost", NOW - 30 * MINUTE_MS, {})
        self.assertEqual(self.get("/api/status")["sensor"]["driver_module"],
                         {"srcversion": "ABC", "taint": "OE", "modified": True})
        self.store.write_event("generation_started", NOW - MINUTE_MS,
                               {"driver": "rtw89_8852cu", "module_srcversion": "STD", "module_taint": ""})
        self.assertFalse(self.get("/api/status")["sensor"]["driver_module"]["modified"])


class ChannelsTest(ApiTestCase):
    def test_current_values_and_states(self) -> None:
        self.store.write_status(at_ms=NOW - 1_000, state="running")
        self.store.write_cycle([
            observation("5ghz", 40, NOW - 60_000, nav_us=100_000, bss=(bss(40, visited=False),)),
            observation("5ghz", 36, NOW - 60_000, nav_us=100_000, bss=(bss(36, reports=1, cu_sum=51),),
                        availability={"survey": GroupAvailability(Availability.SUPPORTED),
                                      "rssi": GroupAvailability(Availability.UNAVAILABLE, "no_frames")}),
            observation("2ghz", 1, NOW - 120_000, survey_active_ms=None, survey_busy_ms=None),
            observation("2ghz", 6, NOW - 10 * MINUTE_MS),  # 最新値の範囲（5分）より前
        ])
        body = self.get("/api/channels")
        self.assertFalse(body["stale"])
        self.assertIn({"name": "bss_overlap", "stage": "D", "level": "channel", "unit": "count", "reference": False},
                      body["metrics"])
        five = {item["channel"]: item for item in body["bands"]["5ghz"]}
        self.assertEqual(five[40]["state"], "ok")
        self.assertEqual((five[40]["unit"]["unit_channel"], five[40]["unit"]["channels"]), (40, [40]))
        self.assertEqual(five[44]["state"], "unavailable")  # 同じまとまりでも、主チャンネルにした観測がなければ値を出さない
        self.assertEqual(five[40]["values"]["nav_ratio"], 0.1)
        self.assertEqual(five[40]["stage"], "A")
        self.assertEqual(five[36]["values"]["channel_utilization"], 0.2)
        self.assertEqual(five[40]["availability"]["bss"], {"state": "unavailable", "reason": "not_visited"})
        self.assertEqual(five[36]["availability"]["rssi"], {"state": "unavailable", "reason": "no_frames"})
        self.assertEqual(five[36]["availability"]["frames"], {"state": "supported", "reason": None})
        self.assertTrue(five[52]["dfs"])
        self.assertEqual(five[52]["state"], "unavailable")
        two = {item["channel"]: item for item in body["bands"]["2ghz"]}
        self.assertIsNone(two[1]["values"]["busy_ratio"])
        self.assertEqual(two[1]["stage"], "C")  # survey も BSS Load もなく、NAV の比（0）がある
        self.assertEqual(two[6]["state"], "unavailable")
        self.assertEqual(two[13]["state"], "disabled")
        self.assertNotIn(14, two)  # 巡回しないチャンネル

    def test_stale_sensor(self) -> None:
        self.store.write_status(at_ms=NOW - HOUR_MS, state="running")
        self.store.write_cycle([observation("5ghz", 36, NOW - 60_000)])
        body = self.get("/api/channels")
        self.assertTrue(body["stale"])
        self.assertEqual({item["state"] for item in body["bands"]["5ghz"]}, {"stale"})


class EventsTest(ApiTestCase):
    def test_range_and_truncation(self) -> None:
        for offset in range(5):
            self.store.write_event("channel_failed", NOW - HOUR_MS + offset, {"band": "5ghz", "retry_in_s": 5})
        self.store.write_event("generation_started", NOW - 3 * DAY_MS, {})
        body = self.get("/api/events")
        self.assertEqual(len(body["events"]), 5)
        self.assertEqual(body["events"][0], {"at_ms": NOW - HOUR_MS, "code": "channel_failed",
                                             "detail": {"band": "5ghz", "retry_in_s": 5}})
        self.assertFalse(body["truncated"])
        with patch.object(api_module, "MAX_EVENTS", 3):
            body = self.get("/api/events", f"from={NOW - 4 * DAY_MS}&to={NOW}")
        self.assertEqual((len(body["events"]), body["truncated"]), (3, True))
        self.assertEqual(body["events"][0]["code"], "generation_started")


    def test_condition_changes(self) -> None:
        # 計測の条件の変化は、範囲より前の generation_started から数える。記録のない項目は比べない
        def started(at_ms: int, **detail: object) -> None:
            self.store.write_event("generation_started", at_ms, {"driver": "rtw89_8852cu", **detail})

        dwell = {"2ghz": 1000, "5ghz": 500, "6ghz": 500}
        started(NOW - 3 * DAY_MS, units=25)  # 範囲の前。版も dwell も残していない古い記録
        started(NOW - 5 * HOUR_MS, units=24, steps=57, module_taint="OE", dwell_ms=dwell, width_mhz=80)
        self.store.write_event("device_lost", NOW - 4 * HOUR_MS, {"retry_in_s": 1})
        started(NOW - 4 * HOUR_MS + 1000, units=24, steps=57, module_taint="OE", dwell_ms=dwell, width_mhz=80)
        started(NOW - HOUR_MS, units=24, steps=57, module_taint="", dwell_ms={**dwell, "5ghz": 600}, width_mhz=80)
        events = self.get("/api/events")["events"]
        self.assertEqual([e.get("changes") for e in events], [
            [{"key": "units", "before": 25, "after": 24}],  # steps は前に記録がないので比べない
            None,  # generation_started のほかには付けない
            [],  # NIC を見つけ直しただけ
            [{"key": "driver_modified", "before": True, "after": False},
             {"key": "dwell_ms_5ghz", "before": 500, "after": 600}],
        ])


class ServerTest(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = ApiServer(("127.0.0.1", 0), self.api)
        # shutdown は serve_forever の poll の間隔（既定 0.5 秒）だけ待つので、試験では短くする
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.stderr = io.StringIO()
        redirect = redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def request(self, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection(*self.server.server_address[:2], timeout=5)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_api_json(self) -> None:
        status, headers, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Server"], "wpp")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(json.loads(body)["schema_version"], len(migrations()))

    def test_errors(self) -> None:
        cases = [
            ("GET", "/api/heatmap?band=7ghz&metric=nav_ratio", 400, "invalid_band"),
            ("GET", "/api/nothing", 404, "not_found"),
            ("GET", "/config.toml", 404, "not_found"),
            ("GET", "/../wpp.db", 404, "not_found"),
            ("GET", "/static/index.html", 404, "not_found"),
            ("POST", "/api/status", 405, "method_not_allowed"),
            ("DELETE", "/", 405, "method_not_allowed"),
        ]
        for method, path, code, error in cases:
            with self.subTest(method=method, path=path):
                status, _, body = self.request(method, path)
                self.assertEqual((status, json.loads(body)), (code, {"error": error}))

    def test_db_failure_is_503(self) -> None:
        self.path.unlink()
        status, _, body = self.request("GET", "/api/status")
        self.assertEqual((status, json.loads(body)), (503, {"error": "db_unavailable"}))

    def test_unexpected_failure_hides_details(self) -> None:
        with patch.object(Api, "get", side_effect=RuntimeError("秘密の詳細")):
            status, _, body = self.request("GET", "/api/status")
        self.assertEqual((status, json.loads(body)), (500, {"error": "internal_error"}))
        self.assertNotIn("秘密の詳細", self.stderr.getvalue())

    def test_static_index_and_head(self) -> None:
        status, headers, body = self.request("GET", "/")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertIn("<h1>WiFi Pulse Peek</h1>".encode(), body)
        for path, (name, content_type) in STATIC_FILES.items():
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual((status, headers["Content-Type"]), (200, content_type))
                self.assertEqual(headers["Cache-Control"], "no-cache")
                self.assertEqual(body, (STATIC_DIR / name).read_bytes())
        status, headers, body = self.request("HEAD", "/api/status")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(headers["Content-Length"]), 0)

    def test_no_access_log(self) -> None:
        self.request("GET", "/api/status")
        self.request("GET", "/api/nothing")
        self.assertNotIn("127.0.0.1", self.stderr.getvalue())

    def test_only_timeouts_during_a_request_are_logged(self) -> None:
        complete = b"GET /api/status HTTP/1.1\r\nHost: x\r\n\r\n"
        cases = [
            ("要求のあと、次の要求が来ない", complete, False),
            ("何も送られてこない", b"", False),
            ("要求の途中で止まった", b"GET /api/status HTTP/1.1\r\nHost:", True),
            ("2つ目の要求の途中で止まった", complete + b"GET / HTTP/1.1\r\nHost:", True),
        ]
        for label, data, logged in cases:
            with self.subTest(label), patch.object(RequestHandler, "timeout", 0.2):
                self.stderr.seek(0)
                self.stderr.truncate()
                with socket.create_connection(self.server.server_address[:2], timeout=5) as connection:
                    connection.sendall(data)
                    while connection.recv(65536):  # サーバが閉じるまで読む
                        pass
                self.assertEqual("timed out" in self.stderr.getvalue(), logged)


STATIC_DIR = Path(api_module.__file__).parent / "static"


class StaticFilesTest(unittest.TestCase):
    """UI のファイルの一覧と、CSP（default-src 'self'）で動くことを確かめる。"""

    def test_every_file_is_served(self) -> None:
        served = {name for name, _ in STATIC_FILES.values()}
        files = {path.relative_to(STATIC_DIR).as_posix() for path in STATIC_DIR.rglob("*") if path.is_file()}
        self.assertEqual(served, files)

    def test_references_are_served_paths(self) -> None:
        for page in ("index.html", "help.html"):
            html = (STATIC_DIR / page).read_text(encoding="utf-8")
            references = re.findall(r'(?:src|href)="([^"#]+)', html)
            self.assertTrue(references)
            for reference in references:
                with self.subTest(page=page, reference=reference):
                    self.assertIn(reference, STATIC_FILES)
        for name in (name for name, _ in STATIC_FILES.values() if name.endswith(".js")):
            source = (STATIC_DIR / name).read_text(encoding="utf-8")
            for module in re.findall(r'^(?:import|}) .*from "([^"]+)";$', source, re.MULTILINE):
                with self.subTest(name=name, module=module):
                    self.assertTrue(module.startswith("./"))
                    self.assertIn(module[1:], STATIC_FILES)

    def test_help_explains_every_metric(self) -> None:
        # 指標を足したら、使い方のページ（help.html）にも説明を足す（docs/ui.md）
        source = (STATIC_DIR / "format.js").read_text(encoding="utf-8")
        block = re.search(r"^export const METRICS = \{\n(.*?)^\};", source, re.MULTILINE | re.DOTALL)
        assert block is not None
        metrics = re.findall(r"^  (\w+): \{", block.group(1), re.MULTILINE)
        self.assertGreaterEqual(len(metrics), 12)
        help_html = (STATIC_DIR / "help.html").read_text(encoding="utf-8")
        anchors = set(re.findall(r'id="([^"]+)"', help_html))
        for metric in metrics:
            with self.subTest(metric=metric):
                self.assertIn(f"metric-{metric}", anchors)
        # ページ内のリンクの行き先があること
        for target in re.findall(r'href="#([^"]+)"', help_html):
            with self.subTest(target=target):
                self.assertIn(target, anchors)

    def test_no_inline_code(self) -> None:
        # CSP で止められるので、インラインのスクリプト、style 属性、イベント属性、外部の URL を使わない
        for name, _ in STATIC_FILES.values():
            text = (STATIC_DIR / name).read_text(encoding="utf-8")
            if name.endswith(".svg"):
                # SVG の名前空間は URL の形だが、取りには行かない
                text = text.replace('xmlns="http://www.w3.org/2000/svg"', "")
                self.assertNotRegex(text, r"<style|<script|\sstyle=|\son[a-z]+=")
            with self.subTest(name=name):
                self.assertNotRegex(text, r"https?://")
                if name.endswith(".html"):
                    self.assertNotRegex(text, r"<script(?![^>]*\bsrc=)[^>]*>")
                    self.assertNotRegex(text, r"<style|\sstyle=|\son[a-z]+=")
                if name.endswith(".js"):
                    self.assertNotRegex(text, r"innerHTML|eval\(|new Function|setAttribute\(\"style")


class ServeCommandTest(unittest.TestCase):
    def test_bad_config_fails(self) -> None:
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(stderr):
            config = Path(tmp) / "config.toml"
            config.write_text('[radio]\ndriver = "rtw89_8852cu"\n[serve]\nlisten = "0.0.0.0:8081"\n', encoding="utf-8")
            parser = argparse.ArgumentParser()
            serve.configure_parser(parser)
            code = serve.handle(parser.parse_args(["--config", str(config)]))
        self.assertEqual(code, 1)
        self.assertIn("loopback", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
