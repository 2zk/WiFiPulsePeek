import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests import frames as f
from tests.support import DOC_MAC, FakeClock, iw_dev_output, make_sysfs
from wpp.capture.plan import CyclePlanner
from wpp.capture.sensor import CHANNEL_BACKOFF_SECONDS, GUARD_MS, Backoff, Sensor
from wpp.cli import main
from wpp.commands import CommandError, CommandResult
from wpp.config import Config, RadioConfig, SamplingConfig
from wpp.radio.channels import parse_iw_phy_info
from wpp.radio.devices import DeviceSelector
from wpp.radio.monitor import MonitorInterrupted
from wpp.radio.regulatory import RegulatoryDomainError
from wpp.radio.routes import RouteChangedError
from wpp.radio.survey import SurveyDetail, SurveyReader, SurveySample, parse_survey_detail, parse_survey_dump
from wpp.store.synthetic import jp_txe_catalog

IW_PHY = """\
Wiphy phy1
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (20.0 dBm)
\t\t\t* 2437.0 MHz [6] (20.0 dBm)
\t\t\t* 2484.0 MHz [14] (disabled)
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (23.0 dBm)
\t\t\t* 5200.0 MHz [40] (23.0 dBm)
\t\t\t* 5220.0 MHz [44] (23.0 dBm)
\t\t\t* 5240.0 MHz [48] (23.0 dBm)
\t\t\t* 5260.0 MHz [52] (23.0 dBm) (no IR, radar detection)
\t\t\t* 5280.0 MHz [56] (disabled)
\t\t\t* 5300.0 MHz [60] (23.0 dBm) (no IR, radar detection)
\tBand 4:
\t\tFrequencies:
\t\t\t* 5955.0 MHz [1] (23.0 dBm)
\t\t\t* 5975.0 MHz [5] (23.0 dBm)
\t\t\t* 5995.0 MHz [9] (23.0 dBm)
\t\t\t* 6015.0 MHz [13] (23.0 dBm)
"""
CHANNEL_OF = {2412: 1, 2437: 6, 5180: 36, 5200: 40, 5220: 44, 5240: 48, 5260: 52, 5300: 60,
              5955: 1, 5975: 5, 5995: 9, 6015: 13}
ROUTE = '[{"dev":"enp1s0","gateway":"192.0.2.1","metric":100}]'
OK = CommandResult("")
STA = f.mac(9)
SWITCH_SECONDS = 0.16


def config(width_mhz: int = 80, dwell_ms: int = 200) -> Config:
    return Config(
        radio=RadioConfig(DeviceSelector(driver="rtw89_8852cu")),
        sampling=SamplingConfig(dwell_ms, dwell_ms, dwell_ms, width_mhz),
    )


def detail_text(frequency: int, active_us: int, scale: int = 1, upper: str = "8 32 128 512") -> str:
    """改修版の rtw89 の monitor_survey の形（drivers/rtw89/phy.c の rtw89_phy_mon_survey_show）。"""
    return (
        f"frequency {frequency}\nwindows 4\nactive_us {active_us}\nbusy_us {100_000 * scale}\ntx_us 0\n"
        f"cck_rx_us {10_000 * scale}\nofdm_rx_us {50_000 * scale}\ncck_fa_us {20_000 * scale}\n"
        f"ofdm_fa_us {5_000 * scale}\nedcca_us {15_000 * scale}\n"
        f"ifs_upper_us {upper}\nifs_count {40 * scale} {30 * scale} {20 * scale} {10 * scale}\n"
        f"ifs_total {120 * scale}\nifs_saturated {scale}\n"
    )


def survey_text(frequency: int, active: int, busy: int) -> str:
    return (
        "Survey data from wppmon0\n"
        f"\tfrequency:\t\t\t{frequency} MHz [in use]\n"
        f"\tchannel active time:\t\t{active} ms\n"
        f"\tchannel busy time:\t\t{busy} ms\n"
        f"\tchannel receive time:\t\t{busy // 2} ms\n"
        "\tchannel transmit time:\t\t0 ms\n"
        "\tfrequency:\t\t\t5200 MHz\n"
        "\tchannel active time:\t\t999 ms\n"
    )


class FakeHost:
    """iw / ip の状態を持つ偽のホスト。想定外のコマンドはテストを失敗させる。"""

    def __init__(self, clock: FakeClock, *, country: str = "JP") -> None:
        self.clock = clock
        self.country = country
        self.route = ROUTE
        self.created = False
        self.ifindex = 40
        self.frequency: int | None = None
        self.width: tuple[str, ...] = ()
        self.failing: dict[int, str] = {}  # 周波数 → "busy" / "unsupported"
        self.survey = False
        self.survey_since: float = 0.0
        self.discovery_failures = 0
        self.calls: list[tuple[str, ...]] = []

    def run(self, argv, *, timeout=None) -> CommandResult:
        key = tuple(argv)
        self.calls.append(key)
        match key:
            case ("ip", "-j", "route", "show", "default"):
                return CommandResult(self.route)
            case ("iw", "dev"):
                if self.discovery_failures > 0:
                    self.discovery_failures -= 1
                    raise CommandError(key, "失敗", returncode=1)
                return CommandResult(iw_dev_output(("phy1", "wlan1", "managed")))
            case ("iw", "dev", "wlan1", "link"):
                return CommandResult("Not connected.\n")
            case ("iw", "reg", "get"):
                return CommandResult(f"global\ncountry {self.country}: DFS-JP\n")
            case ("iw", "phy", "phy1", "info"):
                return CommandResult(IW_PHY)
            case ("iw", "phy", "phy1", "interface", "add", "wppmon0", "type", "monitor", "flags", "fcsfail"):
                self.created = True
                self.ifindex += 1
                return OK
            case ("iw", "dev", "wppmon0", "info"):
                if not self.created:
                    raise CommandError(key, "失敗", returncode=237, stderr="No such device")
                text = f"Interface wppmon0\n\tifindex {self.ifindex}\n\taddr {DOC_MAC}\n\ttype monitor\n\twiphy 1\n"
                if self.frequency is not None:
                    width, center = (self.width[0], self.width[1]) if self.width else ("20", str(self.frequency))
                    text += (f"\tchannel {CHANNEL_OF[self.frequency]} ({self.frequency} MHz), "
                             f"width: {width} MHz, center1: {center} MHz\n")
                return CommandResult(text)
            case ("ip", "-j", "link", "show", "dev", "wppmon0"):
                if not self.created:
                    raise CommandError(key, "失敗", returncode=1)
                return CommandResult(f'[{{"ifindex":{self.ifindex}}}]')
            case ("ip", "link", "set", "wppmon0", "up" | "down"):
                return OK
            case ("iw", "dev", "wppmon0", "del"):
                self.created = False
                self.frequency = None
                return OK
            case ("iw", "dev", "wppmon0", "set", "freq", frequency, *width):
                self.clock.advance(SWITCH_SECONDS)
                failure = self.failing.get(int(frequency))
                if failure == "unsupported":
                    raise CommandError(key, "失敗", returncode=161, stderr="command failed: Operation not supported (-95)")
                if failure == "busy":
                    raise CommandError(key, "失敗", returncode=240, stderr="command failed: Device or resource busy (-16)")
                self.frequency = int(frequency)
                self.width = tuple(width)
                self.survey_since = self.clock.monotonic()
                return OK
            case ("iw", "dev", "wppmon0", "survey", "dump"):
                if not self.survey or self.frequency is None:
                    return OK
                active = round((self.clock.monotonic() - self.survey_since) * 1000)
                return CommandResult(survey_text(self.frequency, active, active // 4))
        raise AssertionError(f"想定外のコマンド: {key!r}")


class FakeSource:
    """今の周波数に用意したフレームを順に返す偽の受信元。

    frames は 周波数 → [(フレーム, 受信時刻の now_ms からのずれ ms) | OSError] の並び。
    """

    def __init__(self, host: FakeHost, clock: FakeClock, frames: dict[int, list]) -> None:
        self._host = host
        self._clock = clock
        self._frames = frames
        self.closed = False
        self.drop_values: list[int] = []

    def receive(self, timeout: float):
        queue = self._frames.get(self._host.frequency, [])
        if not queue:
            self._clock.advance(timeout)
            return None
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        data, offset_ms = item
        self._clock.advance(0.001)
        return data, (self._clock.now_ms() + offset_ms) * 1_000_000

    def drops(self) -> int:
        return self.drop_values.pop(0) if self.drop_values else 0

    def close(self) -> None:
        self.closed = True


class Recorder:
    def __init__(self) -> None:
        self.dwells = []
        self.cycles = []
        self.events = []
        self.catalogs = []

    def dwell(self, dwell) -> None:
        self.dwells.append(dwell)

    def cycle(self, report) -> None:
        self.cycles.append(report)

    def event(self, event) -> None:
        self.events.append(event)

    def catalog(self, channels, at_ms) -> None:
        self.catalogs.append((tuple(channels), at_ms))


def radio(frequency: int) -> list:
    return [f.channel(frequency), f.signal(-60)]


class CyclePlannerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = parse_iw_phy_info(IW_PHY)

    def describe(self, planner: CyclePlanner) -> list[tuple[str, int, int, int]]:
        return [(s.unit.band, s.channel.channel, s.width_mhz, s.center_mhz) for s in planner.steps()]

    def test_every_member_of_a_block_is_primary_once_per_cycle(self) -> None:
        planner = CyclePlanner(self.catalog, config(80).sampling)
        self.assertEqual(self.describe(planner), [
            ("2ghz", 1, 20, 2412), ("2ghz", 6, 20, 2437),
            # 同じ中心周波数の受信を続けて並べる
            ("5ghz", 36, 80, 5210), ("5ghz", 40, 80, 5210), ("5ghz", 44, 80, 5210), ("5ghz", 48, 80, 5210),
            ("5ghz", 52, 20, 5260), ("5ghz", 60, 20, 5300),  # 56 が disabled なので 52〜64 はまとまりにしない
            ("6ghz", 1, 80, 5985), ("6ghz", 5, 80, 5985), ("6ghz", 9, 80, 5985), ("6ghz", 13, 80, 5985),
        ])
        self.assertEqual(planner.steps()[2].channels, (36, 40, 44, 48))

    def test_twenty_mhz_and_bands(self) -> None:
        planner = CyclePlanner(self.catalog, config(20).sampling)
        self.assertEqual(len(planner.units), 2 + 6 + 4)
        self.assertTrue(all(s.width_mhz == 20 for s in planner.steps()))
        only_5 = CyclePlanner(self.catalog, config(80).sampling, bands=("5ghz",))
        self.assertEqual({u.band for u in only_5.units}, {"5ghz"})

    def test_channel_14_is_not_visited(self) -> None:
        planner = CyclePlanner(jp_txe_catalog(), config(80).sampling)
        self.assertEqual([u.center_channel for u in planner.units if u.band == "2ghz"], list(range(1, 14)))
        self.assertEqual(len(planner.units), 13 + 5 + 6)
        self.assertEqual(len(planner.steps()), 13 + 20 + 24)  # どの 20MHz も1巡に1回

    def test_dwell_by_band(self) -> None:
        planner = CyclePlanner(self.catalog, SamplingConfig(2000, 1500, 1200, 80))
        self.assertEqual({s.unit.band: s.dwell_ms for s in planner.steps()}, {"2ghz": 2000, "5ghz": 1500, "6ghz": 1200})


class SurveyTest(unittest.TestCase):
    def test_parse_in_use_entry(self) -> None:
        self.assertEqual(parse_survey_dump(survey_text(5180, 400, 100)), SurveySample(5180, 400, 100, 50, 0, None))
        self.assertIsNone(parse_survey_dump(""))
        self.assertIsNone(parse_survey_dump("Survey data from wppmon0\n\tfrequency:\t5180 MHz [in use]\n\tnoise:\t-95 dBm\n"))

    def test_since(self) -> None:
        before = SurveySample(5180, 100, 20, 10, 0)
        self.assertEqual(SurveySample(5180, 400, 100, 50, 0).since(before), SurveySample(5180, 300, 80, 40, 0))
        reset = SurveySample(5180, 50, 5, 2, 0)
        self.assertEqual(reset.since(before), reset)  # 測り直された
        other = SurveySample(5200, 400, 1, 1, 0)
        self.assertEqual(other.since(before), other)
        self.assertEqual(SurveySample(5180, 400).since(None), SurveySample(5180, 400))

    def test_reader_remembers_unsupported(self) -> None:
        class Runner:
            calls = 0

            def run(self, argv, *, timeout=None):
                Runner.calls += 1
                return CommandResult("")

        reader = SurveyReader(Runner(), "wppmon0")
        self.assertIsNone(reader.read())
        self.assertIsNone(reader.read())
        self.assertEqual((reader.supported, Runner.calls), (False, 1))

    def test_parse_detail(self) -> None:
        detail = parse_survey_detail(detail_text(2437, 400_000))
        self.assertEqual(detail, SurveyDetail(2437, 400_000, 10_000, 50_000, 20_000, 5_000, 15_000,
                                              (8, 32, 128, 512), (40, 30, 20, 10), 1, 120))
        # 空き時間の総数を返さない版の driverでも、内訳は読める
        without_total = detail_text(2437, 400_000).replace("ifs_total 120\n", "")
        self.assertEqual(parse_survey_detail(without_total), replace(detail, ifs_total=None))
        self.assertIsNone(parse_survey_detail(""))  # 測っていない、または monitor_survey_detail=N
        self.assertIsNone(parse_survey_detail("frequency 2437\nactive_us 1\n"))  # 項目が欠けている
        # 雑音を測っている dwell では、空き時間の電波の強さの分布（NHM）の行も付く
        nhm = "nhm_windows 4\nnhm_count 0 1 2 3 4 5 6 7 8 9 10 11\n"
        with_nhm = detail_text(2437, 400_000) + nhm
        self.assertEqual(parse_survey_detail(with_nhm), replace(detail, nhm_count=tuple(range(12))))
        # −62 dBm 以上の数は、返す版の driver の 2.4GHz だけにある。分布が使えなければ、これも使わない
        with_62 = with_nhm + "nhm_over_62 7\n"
        self.assertEqual(parse_survey_detail(with_62), replace(detail, nhm_count=tuple(range(12)), nhm_over_62=7))
        self.assertEqual(parse_survey_detail(with_62.replace("nhm_windows 4", "nhm_windows 3")), detail)
        self.assertIsNone(parse_survey_detail(with_nhm + "nhm_over_62 7 1\n").nhm_over_62)
        # 読めなかった窓があるか、区間の数が違えば、分布だけを使わない
        for text in (with_nhm.replace("nhm_windows 4", "nhm_windows 3"), with_nhm.replace(" 10 11\n", " 10\n"),
                     with_nhm.replace("nhm_windows 4\n", "")):
            with self.subTest(text=text[-60:]):
                self.assertEqual(parse_survey_detail(text), detail)
        broken = {
            "区間と回数の数が違う": detail_text(2437, 1).replace("ifs_count 40", "ifs_count"),
            "区間がない": detail_text(2437, 1).replace("ifs_upper_us 8 32 128 512", "ifs_upper_us")
                                               .replace("ifs_count 40 30 20 10", "ifs_count"),
            "数でない": detail_text(2437, 1).replace("edcca_us 15000", "edcca_us x"),
            "負": detail_text(2437, 1).replace("edcca_us 15000", "edcca_us -5"),
            "同じ名前が2回": detail_text(2437, 1) + "edcca_us 1\n",
            "総数が 2 つ": detail_text(2437, 1).replace("ifs_total 120", "ifs_total 120 1"),
        }
        for name, text in broken.items():
            with self.subTest(name=name):
                self.assertIsNone(parse_survey_detail(text))

    def test_detail_since(self) -> None:
        before = parse_survey_detail(detail_text(2437, 100_000))
        after = parse_survey_detail(detail_text(2437, 400_000, scale=3))
        self.assertEqual(after.since(before), SurveyDetail(2437, 300_000, 20_000, 100_000, 40_000, 10_000, 30_000,
                                                           (8, 32, 128, 512), (80, 60, 40, 20), 2, 240))
        # 前に総数がなければ（driver を入れ替えた直後など）、同じ期間の総数は求められないので None
        no_total = replace(before, ifs_total=None)
        self.assertIsNone(after.since(no_total).ifs_total)
        self.assertIsNone(replace(after, ifs_total=None).since(before).ifs_total)
        # 空き時間の電波の強さの分布も差を取り、どちらかになければ None
        self.assertEqual(replace(after, nhm_count=(5,) * 12).since(replace(before, nhm_count=(2,) * 12)).nhm_count,
                         (3,) * 12)
        self.assertIsNone(replace(after, nhm_count=(5,) * 12).since(before).nhm_count)
        self.assertIsNone(after.since(replace(before, nhm_count=(2,) * 12)).nhm_count)
        self.assertEqual(replace(after, nhm_over_62=9).since(replace(before, nhm_over_62=4)).nhm_over_62, 5)
        self.assertIsNone(replace(after, nhm_over_62=9).since(before).nhm_over_62)
        self.assertIsNone(after.since(replace(before, nhm_over_62=4)).nhm_over_62)
        self.assertEqual(before.since(after), before)  # 測り直された
        moved = parse_survey_detail(detail_text(2437, 400_000, upper="64 256 1024 4096"))
        self.assertEqual(moved.since(before), moved)  # 区間が変わった
        sample = SurveySample(2437, 400, 100, 60, 0, detail=after)
        self.assertEqual(sample.since(SurveySample(2437, 100, 30, 10, 0, detail=before)).detail, after.since(before))
        self.assertIsNone(SurveySample(2437, 400).since(SurveySample(2437, 100, detail=before)).detail)
        # dwell の前に読めなかったら、累計のままの値は使わない
        self.assertIsNone(sample.since(SurveySample(2437, 100, 30, 10, 0)).detail)

    def test_reader_adds_detail_from_sysfs(self) -> None:
        class Runner:
            frequency = 2437

            def run(self, argv, *, timeout=None):
                return CommandResult(survey_text(Runner.frequency, 400, 100))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "class" / "net" / "wppmon0" / "device" / "monitor_survey"
            path.parent.mkdir(parents=True)
            path.write_text(detail_text(2437, 400_000))
            reader = SurveyReader(Runner(), "wppmon0", root)
            self.assertEqual(reader.read().detail.edcca_us, 15_000)
            Runner.frequency = 2412  # iw と sysfs の周波数が違えば付けない
            self.assertIsNone(reader.read().detail)
            path.write_text("")  # 測っていない
            Runner.frequency = 2437
            self.assertIsNone(reader.read().detail)
            self.assertTrue(reader.detail_supported)
            with patch.object(Path, "read_text", side_effect=PermissionError):  # 一時的な失敗では読み続ける
                self.assertIsNone(reader.read().detail)
            self.assertTrue(reader.detail_supported)
            path.unlink()  # 標準のドライバ。以後は読まない
            self.assertIsNone(reader.read().detail)
            path.write_text(detail_text(2437, 400_000))
            self.assertIsNone(reader.read().detail)
            self.assertFalse(reader.detail_supported)


class BackoffTest(unittest.TestCase):
    def test_doubles_up_to_maximum(self) -> None:
        clock = FakeClock()
        backoff = Backoff(clock, 5, 300)
        self.assertEqual([backoff.fail("k") for _ in range(8)], [5, 10, 20, 40, 80, 160, 300, 300])
        self.assertTrue(backoff.blocked("k"))
        clock.advance(299)
        self.assertTrue(backoff.blocked("k"))
        clock.advance(1)
        self.assertFalse(backoff.blocked("k"))
        backoff.succeed("k")
        self.assertEqual(backoff.fail("k"), 5)
        self.assertEqual(backoff.next_retry_in(), 5)


class SensorTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sysfs = Path(tmp.name)
        make_sysfs(self.sysfs, {"wlan1": ("1-2", "35bc:0102", "rtw89_8852cu")})
        self.clock = FakeClock()
        self.host = FakeHost(self.clock)
        self.sources: list[FakeSource] = []

    def run_sensor(self, frames: dict[int, list] | None = None, *, cycles: int = 1, width: int = 80,
                   bands=("2ghz", "5ghz", "6ghz"), drops: list[int] | None = None) -> Recorder:
        def open_source(name: str) -> FakeSource:
            self.assertEqual(name, "wppmon0")
            source = FakeSource(self.host, self.clock, frames if frames is not None else {})
            source.drop_values = list(drops or [])
            self.sources.append(source)
            return source

        recorder = Recorder()
        Sensor(config(width), runner=self.host, clock=self.clock, open_source=open_source,
               sysfs_root=self.sysfs, bands=bands).run(recorder, max_cycles=cycles)
        return recorder

    def test_cycle_switches_every_primary_with_width(self) -> None:
        recorder = self.run_sensor(cycles=2)
        sets = [call[5:] for call in self.host.calls if call[3:5] == ("set", "freq")]
        block = lambda center, *channels: [(str(c), "80", str(center)) for c in channels]
        cycle = [("2412",), ("2437",), *block(5210, 5180, 5200, 5220, 5240), ("5260",), ("5300",),
                 *block(5985, 5955, 5975, 5995, 6015)]
        self.assertEqual(sets, cycle * 2)  # 2巡目も同じ
        self.assertEqual([(c.cycle, c.dwells, c.failed, c.skipped) for c in recorder.cycles], [(0, 12, 0, 0), (1, 12, 0, 0)])
        report = recorder.cycles[0]
        self.assertEqual(report.planned_dwell_ms, 12 * 200)
        self.assertAlmostEqual(report.actual_ms, 12 * (200 + SWITCH_SECONDS * 1000), delta=1)
        self.assertAlmostEqual(report.overhead_ratio, 1.8, places=2)
        self.assertAlmostEqual(recorder.dwells[0].switch_ms, SWITCH_SECONDS * 1000)
        self.assertEqual([e.code for e in recorder.events], ["generation_started"])
        self.assertEqual(len(recorder.catalogs), 1)
        self.assertEqual(len(recorder.catalogs[0][0]), len(parse_iw_phy_info(IW_PHY)))
        self.assertFalse(self.host.created)  # 終わったらモニタ IF を消す
        self.assertTrue(self.sources[0].closed)
        self.assertNotIn(("iw", "reg", "set", "JP"), self.host.calls)
        route_checks = self.host.calls.count(("ip", "-j", "route", "show", "default"))
        self.assertGreaterEqual(route_checks, 3 + 2)  # 検出・作成・cleanup に加えて巡ごと

    def test_generation_event_records_module_build(self) -> None:
        # 改修版の rtw89 かどうかを後から見分けられるように、srcversion と taint を残す
        module = self.sysfs / "module" / "rtw89_8852cu"
        module.mkdir(parents=True)
        (module / "srcversion").write_text("ABC123\n")
        (module / "taint").write_text("OE\n")
        recorder = self.run_sensor(cycles=1)
        detail = recorder.events[0].detail
        self.assertEqual((detail["module_srcversion"], detail["module_taint"]), ("ABC123", "OE"))

    def test_generation_event_without_module_info(self) -> None:
        detail = self.run_sensor(cycles=1).events[0].detail
        self.assertEqual((detail["module_srcversion"], detail["module_taint"]), (None, None))

    def test_generation_event_records_sampling(self) -> None:
        # 計測の条件の変化を画面で見分けられるように、巡回する帯域の dwell と受信幅を残す
        detail = self.run_sensor(cycles=1, width=80, bands=("2ghz", "5ghz")).events[0].detail
        self.assertEqual((detail["dwell_ms"], detail["width_mhz"]), ({"2ghz": 200, "5ghz": 200}, 80))
        # 受信の単位（80MHz のまとまりは1つ）と、1巡の受信の回数（まとまりの主チャンネルごと）は別に残す
        self.assertEqual((detail["units"], detail["steps"]), (5, 8))

    def test_window_filters_frames(self) -> None:
        frames = {2412: [
            (f.capture(radio(2412), f.ack(STA)), -50),       # 切替完了より前
            (f.capture(radio(2437), f.ack(STA)), 0),         # 前のチャンネルの周波数
            (f.capture([f.signal(-60)], f.ack(STA)), 0),     # 周波数なし、guard の中
            (f.capture(radio(2412), f.ack(STA)), 0),         # 窓の中
            (f.capture([f.signal(-60)], f.ack(STA)), GUARD_MS + 10),  # 周波数なし、guard の後
            (b"\x00\x01", 0),                                # 解析できないもの（周波数なし、guard の中）
        ]}
        recorder = self.run_sensor(frames, bands=("2ghz",))
        dwell = recorder.dwells[0]
        self.assertEqual((dwell.step.channel.channel, len(dwell.frames)), (1, 2))
        self.assertEqual(dwell.discarded, {"before_window": 1, "other_frequency": 1, "guard": 2})
        self.assertEqual(dwell.guard_ms, GUARD_MS)
        self.assertAlmostEqual(dwell.dwell_ms, 200, delta=1)
        self.assertEqual(recorder.dwells[1].guard_ms, 0)  # 周波数のないフレームがなければ guard は使わない

    def test_drops_and_survey(self) -> None:
        self.host.survey = True
        recorder = self.run_sensor(bands=("2ghz",), drops=[0, 9, 3, 0, 4])
        # drops() は 開始時・切替後（捨てる）・dwell の後 の順に呼ばれる
        self.assertEqual([d.drops for d in recorder.dwells], [3, 4])
        survey = recorder.dwells[0].survey
        self.assertEqual((survey.frequency_mhz, survey.active_ms, survey.busy_ms), (2412, 200, 50))

    def test_survey_unsupported_is_not_read_again(self) -> None:
        recorder = self.run_sensor(cycles=2, bands=("2ghz",))
        self.assertIsNone(recorder.dwells[0].survey)
        self.assertEqual(self.host.calls.count(("iw", "dev", "wppmon0", "survey", "dump")), 1)

    def test_failed_channel_backs_off_and_unsupported_is_skipped(self) -> None:
        self.host.failing = {2437: "busy", 5260: "unsupported"}
        recorder = self.run_sensor(cycles=3, bands=("2ghz", "5ghz"))
        self.assertEqual([(c.dwells, c.failed, c.skipped) for c in recorder.cycles], [(6, 2, 0), (6, 0, 2), (6, 0, 2)])
        codes = [(e.code, e.detail.get("channel")) for e in recorder.events]
        self.assertIn(("channel_failed", 6), codes)
        self.assertIn(("channel_unsupported", 52), codes)
        failed = next(e for e in recorder.events if e.code == "channel_failed")
        self.assertEqual(failed.detail["retry_in_s"], CHANNEL_BACKOFF_SECONDS[0])

    def test_backoff_expires(self) -> None:
        self.host.failing = {2437: "busy"}
        recorder = self.run_sensor(cycles=40, bands=("2ghz",))
        # 2.4GHz の 1 だけ受信する巡は約 0.36 秒。5 秒を過ぎたら 6 をもう一度試す
        retried = [c.cycle for c in recorder.cycles if c.failed]
        self.assertEqual(retried[0], 0)
        self.assertGreater(len(retried), 1)
        self.assertGreater(retried[1], 10)

    def test_device_lost_is_rediscovered(self) -> None:
        frames = {2412: [OSError(19, "No such device")]}
        recorder = self.run_sensor(frames, cycles=1, bands=("2ghz",))
        self.assert_rediscovered(recorder)

    def test_cycles_before_device_lost_are_counted(self) -> None:
        # 1巡目は通り、2巡目の途中で NIC を見失う。--cycles 2 なら、再検出の後は1巡だけ行う
        frames = {2437: [(f.capture(radio(2437), f.ack(STA)), 0), OSError(19, "No such device")]}
        recorder = self.run_sensor(frames, cycles=2, bands=("2ghz",))
        self.assertEqual([c.cycle for c in recorder.cycles], [0, 1])
        self.assertEqual([e.code for e in recorder.events], ["generation_started", "device_lost", "generation_started"])

    def assert_rediscovered(self, recorder: Recorder) -> None:
        codes = [e.code for e in recorder.events]
        self.assertEqual(codes, ["generation_started", "device_lost", "generation_started"])
        self.assertEqual(self.clock.sleeps, [1.0])
        self.assertEqual(len(self.sources), 2)
        self.assertTrue(all(source.closed for source in self.sources))
        self.assertEqual(len(recorder.cycles), 1)
        self.assertFalse(self.host.created)

    def test_discovery_failures_back_off(self) -> None:
        self.host.discovery_failures = 3
        recorder = self.run_sensor(bands=("2ghz",))
        self.assertEqual(self.clock.sleeps, [1.0, 2.0, 4.0])
        self.assertEqual([e.code for e in recorder.events][:3], ["device_unavailable"] * 3)

    def test_regulatory_mismatch_stops(self) -> None:
        self.host.country = "US"
        with self.assertRaises(RegulatoryDomainError):
            self.run_sensor()
        self.assertFalse(any("add" in call for call in self.host.calls))

    def test_route_change_stops_and_cleans_up(self) -> None:
        host = self.host
        original = host.run

        def run(argv, *, timeout=None):
            if tuple(argv[3:5]) == ("set", "freq") and argv[5] == "2437":
                host.route = '[{"dev":"wlan0","gateway":"192.0.2.9","metric":50}]'
            return original(argv, timeout=timeout)

        host.run = run
        with self.assertRaises(RouteChangedError):
            self.run_sensor(bands=("2ghz",))
        self.assertFalse(host.created)

    def test_interrupt_cleans_up(self) -> None:
        frames = {2412: [MonitorInterrupted(15)]}
        with self.assertRaises(MonitorInterrupted):
            self.run_sensor(frames, bands=("2ghz",))
        self.assertFalse(self.host.created)
        self.assertTrue(self.sources[0].closed)


class SensorCommandTest(unittest.TestCase):
    def test_writes_json_lines(self) -> None:
        def fake_run(self_sensor, sink, *, max_cycles=None):
            from wpp.capture.dwell import CycleReport, Dwell, SensorEvent
            planner = CyclePlanner(parse_iw_phy_info(IW_PHY), config(80).sampling, bands=("5ghz",))
            step = planner.steps()[1]
            sink.event(SensorEvent("generation_started", 1, {"driver": "rtw89_8852cu", "units": 3}))
            sink.dwell(Dwell(step, 1, 2, 1500.0, 160.0, 0, 3, (), {"other_frequency": 4}, SurveySample(5200, 1400, 70, 30, 0)))
            sink.cycle(CycleReport(1, 2, 4500, 4980.0, 3, 0, 0))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            db = Path(tmp) / "data" / "wpp.db"
            path.write_text(f'[radio]\ndriver = "rtw89_8852cu"\n[sampling]\nwidth_mhz = 80\n[storage]\npath = "{db}"\n',
                            encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch("wpp.capture.sensor.Sensor.run", fake_run), redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["sensor", "--config", str(path), "--cycles", "1", "--jsonl"])
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(db)) as connection:
                stored = connection.execute("SELECT count(*), max(survey_busy_ms) FROM observation").fetchone()
                events = connection.execute("SELECT code FROM event").fetchall()
                status = connection.execute("SELECT state, driver, cycle, cycle_actual_ms FROM sensor_status").fetchone()
            self.assertEqual(stored, (1, 70))
            self.assertEqual(events, [("generation_started",)])
            self.assertEqual(status, ("running", "rtw89_8852cu", 1, 4980))
        self.assertEqual(code, 0, stderr.getvalue())
        records = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([r["type"] for r in records], ["event", "observation", "cycle"])
        observation = records[1]
        self.assertEqual((observation["channel"], observation["width_mhz"], observation["center_frequency_mhz"],
                          observation["channels"]), (40, 80, 5210, [36, 40, 44, 48]))
        self.assertEqual((observation["survey_busy_ms"], observation["dwell_ms"], observation["drops"]), (70, 1500, 3))
        self.assertEqual(observation["availability"]["survey"], {"state": "supported", "reason": None})
        self.assertEqual(records[2]["overhead_ratio"], round(4980 / 4500, 4))
        self.assertNotIn(DOC_MAC, stdout.getvalue())

    def test_config_error(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), redirect_stdout(io.StringIO()):
            code = main(["sensor", "--config", "/nonexistent/wpp/config.toml"])
        self.assertEqual(code, 1)
        self.assertIn("設定ファイルを読めない", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
