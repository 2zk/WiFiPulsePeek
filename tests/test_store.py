import sqlite3
import tempfile
from contextlib import closing
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests import frames as f
from tests.test_aggregate import START_MS, beacon, capture, make_dwell, step
from wpp.aggregate.observation import IFS_COLUMNS, NHM_62_COLUMNS, NHM_COLUMNS, DwellAggregator
from wpp.config import StorageConfig
from wpp.radio.channels import parse_iw_phy_info
from wpp.radio.survey import SurveyDetail, SurveySample
from wpp.store import db
from wpp.store.db import (
    BUCKET_MS,
    DAY_MS,
    NULLABLE_SUM_COLUMNS,
    PURGE_INTERVAL_MS,
    SUM_COLUMNS,
    SURVEY_DETAIL_COLUMNS,
    Store,
    StoreError,
    bucket_start,
    connect,
    migrate,
    migrations,
    open_readonly,
)

STA, AP1 = f.mac(9), f.mac(1)


class StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "wpp.db"
        self.retention = StorageConfig(self.path, 30, 730)
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.aggregator = DwellAggregator()

    def observe(self, band: str, frames: list[bytes], *, index: int = 0, cycle: int = 0, started_ms: int = START_MS,
                survey: SurveySample | None = None):
        return self.aggregator.observe(make_dwell(step(band, index), frames, cycle=cycle, started_ms=started_ms,
                                                  survey=survey))

    def query(self, sql: str, *params):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute(sql, params).fetchall()


class MigrationTest(StoreTestCase):
    def test_schema_and_version(self) -> None:
        tables = {row[0] for row in self.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({"observation", "observation_bss", "rollup_15m", "rollup_bss_15m", "channel_catalog",
                         "sensor_status", "event"} <= tables)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        self.assertEqual(self.query("PRAGMA journal_mode"), [("wal",)])
        # 2回目は何もしない
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(migrate(connection), len(migrations()))

    def test_upgrade_keeps_rows(self) -> None:
        # 版 1 の DB に行があるまま版 2（busy の内訳）に上げる。今ある行の内訳は NULL のまま
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript(migrations()[0][1] + "\nPRAGMA user_version = 1;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "survey_dwells, survey_active_ms) VALUES (?, '2ghz', 1, 20, 1, 1, 800)",
                               (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        self.assertEqual(self.query("SELECT survey_active_ms, survey_detail_active_us FROM rollup_15m"), [(800, None)])
        # 内訳のある dwell が加わると、NULL だった列に足し始める
        detail = SurveyDetail(2412, 1_800_400, 100_000, 200_000, 300_000, 49_600, 0, (8,), (0,), 0)
        self.store.write_cycle([self.observe("2ghz", [], survey=SurveySample(2412, 1800, 900, 300, 0, detail=detail))])
        self.assertEqual(self.query(f"SELECT survey_active_ms, {', '.join(SURVEY_DETAIL_COLUMNS)} FROM rollup_15m"),
                         [(2600, 1_800_400, 100_000, 200_000, 300_000, 49_600, 0)])

    def test_upgrade_adds_rssi_bad(self) -> None:
        # 版 2 の DB に行があるまま版 3（FCS 不良の信号強度）に上げる。今ある行の rssi_bad_* は 0
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("\n".join(sql for _, sql in migrations()[:2]) + "\nPRAGMA user_version = 2;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "rssi_count, rssi_sum) VALUES (?, '2ghz', 1, 20, 1, 3, -210)", (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        self.assertEqual(self.query("SELECT rssi_count, rssi_bad_count, rssi_bad_sum, rssi_bad_b06 FROM rollup_15m"),
                         [(3, 0, 0, 0)])
        bad = capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True), -68, corrupt=True)
        self.store.write_cycle([self.observe("2ghz", [bad, capture(2412, f.ack(STA), -50)])])
        self.assertEqual(self.query("SELECT rssi_count, rssi_bad_count, rssi_bad_sum, rssi_bad_b06 FROM rollup_15m"),
                         [(5, 1, -68, 1)])
        self.assertEqual(self.query("SELECT rssi_count, rssi_bad_count, rssi_bad_sum, rssi_bad_b06 FROM observation"),
                         [(2, 1, -68, 1)])

    def test_upgrade_adds_rx_quality(self) -> None:
        # 版 3 の DB に行があるまま版 4（受信の品質）に上げる。今ある行の snr_* と evm_* は 0
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("\n".join(sql for _, sql in migrations()[:3]) + "\nPRAGMA user_version = 3;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "rssi_count, rssi_sum) VALUES (?, '2ghz', 1, 20, 1, 3, -210)", (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        columns = "snr_count, snr_sum, snr_b08, snr_bad_count, snr_bad_b00, evm_count, evm_sum"
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [(0, 0, 0, 0, 0, 0, 0)])
        bad = capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True), -88, corrupt=True, tlvs=f.rx_quality_tlv(2, 40))
        good = capture(2412, f.ack(STA), -50, tlvs=f.rx_quality_tlv(41, 140))
        self.store.write_cycle([self.observe("2ghz", [bad, good])])
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [(2, 43, 1, 1, 1, 2, 180)])
        self.assertEqual(self.query(f"SELECT {columns} FROM observation"), [(2, 43, 1, 1, 1, 2, 180)])

    def test_upgrade_adds_survey_ifs(self) -> None:
        # 版 4 の DB に行があるまま版 5（空き時間の長さの分布）に上げる。今ある行は NULL のまま
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("\n".join(sql for _, sql in migrations()[:4]) + "\nPRAGMA user_version = 4;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "survey_dwells, survey_active_ms) VALUES (?, '2ghz', 1, 20, 1, 1, 800)",
                               (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        columns = ", ".join(IFS_COLUMNS)
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [(None,) * 6])
        # 空き時間を数えた dwell が加わると、NULL だった列に足し始める。数えていない dwell は足さない
        detail = SurveyDetail(2412, 800_000, 0, 0, 0, 0, 0, (8, 32, 128, 512), (0, 9_126, 875, 131), 0, 10_162)
        self.store.write_cycle([
            self.observe("2ghz", [], survey=SurveySample(2412, 800, 500, 300, 0, detail=detail)),
            self.observe("2ghz", [], started_ms=START_MS + 60_000,
                         survey=SurveySample(2412, 800, 500, 300, 0, detail=replace(detail, ifs_total=None))),
        ])
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [(800_000, 0, 9_126, 875, 131, 10_162)])
        self.assertEqual(self.query(f"SELECT {columns} FROM observation ORDER BY id"),
                         [(800_000, 0, 9_126, 875, 131, 10_162), (None,) * 6])

    def test_upgrade_adds_survey_nhm(self) -> None:
        # 版 5 の DB に行があるまま版 6（空き時間の電波の強さの分布）に上げる。今ある行は NULL のまま
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("\n".join(sql for _, sql in migrations()[:5]) + "\nPRAGMA user_version = 5;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "survey_dwells, survey_active_ms) VALUES (?, '2ghz', 1, 20, 1, 1, 800)",
                               (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        columns = ", ".join(NHM_COLUMNS)
        empty = (None,) * len(NHM_COLUMNS)
        self.assertEqual(self.query(f"SELECT {columns}, survey_active_ms FROM rollup_15m"), [(*empty, 800)])
        # 分布のある dwell が加わると、NULL だった列に足し始める。分布のない dwell は足さない
        detail = SurveyDetail(2412, 800_000, 0, 0, 0, 0, 0, (8, 32, 128, 512), (0, 0, 0, 0), 0, 0,
                              nhm_count=tuple(range(12)))
        for index, item in enumerate((detail, replace(detail, nhm_count=None), detail)):
            self.store.write_cycle([self.observe("2ghz", [], started_ms=START_MS + index * 60_000,
                                                 survey=SurveySample(2412, 800, 500, 300, 0, detail=item))])
        one = (800_000, *range(11))
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [tuple(2 * value for value in one)])
        self.assertEqual(self.query(f"SELECT {columns} FROM observation ORDER BY id"), [one, empty, one])

    def test_upgrade_adds_survey_nhm_62(self) -> None:
        # 版 6 の DB に行があるまま版 7（−62 dBm 以上だった時間）に上げる。今ある行は NULL のまま
        self.store.close()
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("\n".join(sql for _, sql in migrations()[:6]) + "\nPRAGMA user_version = 6;")
            connection.execute("INSERT INTO rollup_15m (bucket_start_ms, band, unit_channel, width_mhz, observations, "
                               "survey_dwells, survey_nhm_active_us, survey_nhm_b10) VALUES (?, '2ghz', 1, 20, 1, 1, 800, 5)",
                               (bucket_start(START_MS),))
            connection.commit()
        self.store = Store.open(self.retention)
        self.addCleanup(self.store.close)
        self.assertEqual(self.query("PRAGMA user_version"), [(len(migrations()),)])
        columns = ", ".join(NHM_62_COLUMNS)
        self.assertEqual(self.query(f"SELECT {columns}, survey_nhm_active_us, survey_nhm_b10 FROM rollup_15m"),
                         [(None, None, 800, 5)])
        detail = SurveyDetail(2412, 800_000, 0, 0, 0, 0, 0, (8, 32, 128, 512), (0, 0, 0, 0), 0, 0,
                              nhm_count=tuple(range(12)))
        for index, count in enumerate((3, None, 4)):
            self.store.write_cycle([self.observe("2ghz", [], started_ms=START_MS + index * 60_000, survey=SurveySample(
                2412, 800, 500, 300, 0, detail=replace(detail, nhm_over_62=count)))])
        self.assertEqual(self.query(f"SELECT {columns} FROM rollup_15m"), [(1_600_000, 7)])
        self.assertEqual(self.query(f"SELECT {columns} FROM observation ORDER BY id"),
                         [(800_000, 3), (None, None), (800_000, 4)])

    def test_newer_database_is_rejected(self) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(StoreError, "新しい"):
            connect(self.path)

    def test_columns_match_observation(self) -> None:
        columns = {row[1] for row in self.query("PRAGMA table_info(observation)")}
        self.assertEqual(columns - {"id"}, set(db.OBSERVATION_COLUMNS))
        rollup = {row[1] for row in self.query("PRAGMA table_info(rollup_15m)")}
        self.assertTrue(set(SUM_COLUMNS) | set(NULLABLE_SUM_COLUMNS) <= rollup)

    def test_db_file_is_group_writable(self) -> None:
        # serve が作った -wal と -shm にも sensor（group）が書けるように
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o660)
        self.store.close()
        self.path.chmod(0o640)  # 0640 で作られた DBも直す
        reopened = Store.open(self.retention)
        self.addCleanup(reopened.close)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o660)

    def test_readonly_connection(self) -> None:
        self.store.write_cycle([self.observe("2ghz", [capture(2412, f.ack(STA))])])
        connection = open_readonly(self.path)
        self.addCleanup(connection.close)
        self.assertEqual(connection.execute("SELECT count(*) FROM observation").fetchone(), (1,))
        with self.assertRaises(sqlite3.OperationalError):
            connection.execute("DELETE FROM observation")


class RollupTest(StoreTestCase):
    def test_rollup_equals_sum_of_observations(self) -> None:
        frames = [
            capture(2412, beacon(f.ds_ie(1), load=(128, 5)), -50),
            capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True, retry=True), -70),
            capture(2412, f.ack(STA), None),
            capture(2412, f.ack(STA), -40, corrupt=True),
        ]
        observations = []
        for index in range(6):  # 15分の境界をまたぐ
            observations.append(self.observe("2ghz", frames[: index % 4 + 1], cycle=index,
                                             started_ms=START_MS + index * 5 * 60 * 1000))
        self.store.write_cycle(observations[:3])
        self.store.write_cycle(observations[3:])
        sums = ", ".join(f"sum({c})" for c in SUM_COLUMNS)
        expected = self.query(
            f"SELECT started_ms - started_ms % {BUCKET_MS} AS bucket, count(*), {sums}, min(rssi_min), max(rssi_max) "
            "FROM observation GROUP BY bucket ORDER BY bucket")
        actual = self.query(
            f"SELECT bucket_start_ms, observations, {', '.join(SUM_COLUMNS)}, rssi_min, rssi_max "
            "FROM rollup_15m ORDER BY bucket_start_ms")
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 2)

    def test_zero_and_null_are_kept(self) -> None:
        no_survey = self.observe("2ghz", [])  # survey なし、フレームなし
        self.store.write_cycle([no_survey])
        row = self.query("SELECT frames_mgmt, rssi_min, survey_busy_ms, survey_dwells FROM rollup_15m")[0]
        self.assertEqual(row, (0, None, None, 0))
        stored = self.query("SELECT frames_mgmt, rssi_min, survey_busy_ms, availability FROM observation")[0]
        self.assertEqual(stored[:3], (0, None, None))
        self.assertIn('"survey":{"reason":"driver_no_survey","state":"unsupported"}', stored[3])
        self.assertNotIn('"frames"', stored[3])  # supported で理由のないグループは省く
        # survey がある dwell が加わると、NULL でない値だけを足す
        with_survey = self.observe("2ghz", [], survey=SurveySample(2412, 1800, 900, 450, 0), started_ms=START_MS + 1000)
        self.store.write_cycle([with_survey])
        self.assertEqual(self.query("SELECT survey_busy_ms, survey_active_ms, survey_dwells, observations FROM rollup_15m"),
                         [(900, 1800, 1, 2)])

    def test_wide_unit_and_bss(self) -> None:
        ap = beacon(f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42), AP1)
        first = self.observe("5ghz", [capture(5180, ap)], cycle=0)
        second = self.observe("5ghz", [], index=1, started_ms=START_MS + 700)
        self.store.write_cycle([first, second])
        # 観測とロールアップは、受信の幅が 80MHz でも主チャンネルごと
        self.assertEqual(self.query("SELECT channel, unit_channel, width_mhz FROM observation ORDER BY id"),
                         [(36, 36, 80), (40, 40, 80)])
        self.assertEqual(self.query("SELECT unit_channel, width_mhz, observations FROM rollup_15m ORDER BY unit_channel"),
                         [(36, 80, 1), (40, 80, 1)])
        rows = self.query("SELECT channel, observations, samples, bss_primary_sum, bss_primary_max, bss_overlap_max "
                          "FROM rollup_bss_15m ORDER BY channel")
        self.assertEqual(rows, [(36, 1, 1, 1, 1, 0), (40, 1, 1, 0, 0, 1)])
        self.assertEqual(self.query("SELECT count(*), sum(bss_primary IS NULL) FROM observation_bss"), [(2, 0)])


class PurgeTest(StoreTestCase):
    def write_at(self, ms: int) -> None:
        self.store.write_cycle([self.observe("2ghz", [capture(2412, f.ack(STA))], started_ms=ms)])
        self.store.write_event("generation_started", ms, {"driver": "rtw89_8852cu"})

    def counts(self) -> tuple[int, ...]:
        return tuple(self.query(f"SELECT count(*) FROM {table}")[0][0]
                     for table in ("observation", "observation_bss", "rollup_15m", "event"))

    def test_retention(self) -> None:
        now = START_MS + 800 * DAY_MS
        self.write_at(now - 731 * DAY_MS)  # rollup と event も期限切れ
        self.write_at(now - 31 * DAY_MS)  # observation だけ期限切れ
        self.write_at(now - DAY_MS)
        self.assertEqual(self.counts(), (3, 3, 3, 3))
        self.assertEqual(self.store.purge(now), 2 + 2 + 1 + 1 + 1)  # observation、observation_bss、rollup の2表、event
        self.assertEqual(self.counts(), (1, 1, 2, 2))
        # 1時間たつまでは次の削除を始めない
        self.write_at(now - 40 * DAY_MS)
        self.assertEqual(self.store.purge(now + PURGE_INTERVAL_MS - 1), 0)
        self.assertEqual(self.store.purge(now + PURGE_INTERVAL_MS), 2)

    def test_batches_continue(self) -> None:
        now = START_MS + 100 * DAY_MS
        for index in range(5):
            self.write_at(now - 40 * DAY_MS + index)
        with patch.object(db, "PURGE_BATCH", 2):
            self.assertEqual(self.store.purge(now), 4)  # observation 2、observation_bss 2
            self.assertEqual(self.store.purge(now + 1), 4)  # 消しきれていないので、1時間を待たずに続ける
            self.assertEqual(self.store.purge(now + 2), 2)
            self.assertEqual(self.store.purge(now + 3), 0)
        self.assertEqual(self.counts()[:2], (0, 0))


class StatusTest(StoreTestCase):
    def test_status_event_and_catalog(self) -> None:
        catalog = parse_iw_phy_info("* 2412.0 MHz [1] (20.0 dBm)\n* 2484.0 MHz [14] (disabled)\n")
        self.store.write_catalog(catalog, START_MS)
        self.store.write_status(at_ms=START_MS, state="running", driver="rtw89_8852cu", started_ms=START_MS)
        self.store.write_cycle([self.observe("2ghz", [], started_ms=START_MS + 10)])
        self.store.write_status(at_ms=START_MS + 49_000, state="running", cycle=0, planned_ms=44_500, actual_ms=48_624.4)
        self.store.write_event("device_lost", START_MS + 50_000, {"retry_in_s": 1.0, "reason": "DeviceLost"})
        self.assertEqual(self.query("SELECT band, channel, disabled, last_observed_ms FROM channel_catalog ORDER BY channel"),
                         [("2ghz", 1, 0, START_MS + 10), ("2ghz", 14, 1, None)])
        self.assertEqual(self.query("SELECT state, driver, started_ms, heartbeat_ms, cycle, cycle_actual_ms, last_event_code "
                                    "FROM sensor_status"),
                         [("retrying", "rtw89_8852cu", START_MS, START_MS + 50_000, 0, 48_624, "device_lost")])
        self.assertEqual(self.query("SELECT code, detail FROM event"),
                         [("device_lost", '{"reason": "DeviceLost", "retry_in_s": 1.0}')])


class InspectTest(StoreTestCase):
    def test_report(self) -> None:
        from wpp.store.inspect import main, report
        self.store.write_status(at_ms=START_MS, state="running", driver="rtw89_8852cu", started_ms=START_MS)
        self.store.write_cycle([self.observe("2ghz", [], started_ms=START_MS + 10)])
        self.store.write_status(at_ms=START_MS + 49_000, state="running", cycle=0, planned_ms=44_500, actual_ms=48_624)
        self.store.write_event("generation_started", START_MS, {"driver": "rtw89_8852cu"})
        connection = open_readonly(self.path)
        self.addCleanup(connection.close)
        text = "\n".join(report(connection, events=5, now_ms=START_MS + 60_000))
        self.assertIn("状態: running", text)
        self.assertIn("1.093", text)
        self.assertIn("直近1時間: observation 1 件、drops 0", text)
        self.assertIn("generation_started", text)
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([str(self.path.parent / "missing.db")]), 1)


class SyntheticTest(unittest.TestCase):
    def test_generate_small(self) -> None:
        from wpp.store.synthetic import generate
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.db"
            count = generate(path, days=1 / 24, end_ms=START_MS, seed=1)  # 1時間分
            with closing(sqlite3.connect(path)) as connection:
                rows = connection.execute("SELECT count(*), count(DISTINCT band), min(started_ms) FROM observation").fetchone()
                rollup = connection.execute("SELECT sum(observations) FROM rollup_15m").fetchone()[0]
                bss = connection.execute("SELECT count(DISTINCT channel) FROM rollup_bss_15m WHERE band = '6ghz'").fetchone()[0]
        self.assertEqual(rows[0], count)
        self.assertGreater(count, 25 * 70)  # 1巡（約 49 秒）× 25 回
        self.assertEqual(rows[1], 3)
        self.assertGreaterEqual(rows[2], START_MS - 3_600_000)
        self.assertEqual(rollup, count)
        self.assertEqual(bss, 24)


if __name__ == "__main__":
    unittest.main()
