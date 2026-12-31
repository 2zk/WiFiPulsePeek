import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests import frames as f
from tests.support import DOC_MAC, FakeClock, iw_dev_output, make_sysfs
from wpp.cli import main
from wpp.commands import CommandError, CommandResult
from wpp.decode import decode_frame
from wpp.probe import (
    ChannelStats,
    PacketSocket,
    ProbeConfig,
    ProbeError,
    check_survey,
    run_probe,
    select_channels,
)
from wpp.radio.channels import parse_iw_phy_info
from wpp.radio.devices import DeviceSelector
from wpp.radio.models import Channel
from wpp.radio.monitor import MonitorInterrupted
from wpp.radio.regulatory import RegulatoryDomainError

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
\t\t\t* 5260.0 MHz [52] (23.0 dBm) (no IR, radar detection)
\tBand 4:
\t\tFrequencies:
\t\t\t* 5955.0 MHz [1] (23.0 dBm)
\t\t\t* 6135.0 MHz [37] (23.0 dBm)
\t\t\t* 6435.0 MHz [97] (disabled)
"""
CHANNEL_OF = {2412: 1, 2437: 6, 5180: 36, 5200: 40, 5220: 44, 5240: 48, 5260: 52, 5955: 1, 6135: 37}
IW_PHY_80 = """\
Wiphy phy1
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (23.0 dBm)
\t\t\t* 5200.0 MHz [40] (23.0 dBm)
\t\t\t* 5220.0 MHz [44] (23.0 dBm)
\t\t\t* 5240.0 MHz [48] (23.0 dBm)
\t\t\t* 5260.0 MHz [52] (23.0 dBm)
\t\t\t* 5280.0 MHz [56] (disabled)
"""
OK = CommandResult("")
AP1, AP2, AP3, STA = f.mac(1), f.mac(2), f.mac(3), f.mac(9)


class FakeHost:
    """iw / ip の状態を持つ偽のホスト。想定外のコマンドはテストを失敗させる。"""

    def __init__(self, *, country: str = "JP", unsupported: set[int] = frozenset(), survey: str = "", phy_info: str = IW_PHY) -> None:
        self.country = country
        self.phy_info = phy_info
        self.width: tuple[str, str] | None = None
        self.unsupported = unsupported
        self.survey = survey
        self.created = False
        self.frequency: int | None = None
        self.calls: list[tuple[str, ...]] = []

    def run(self, argv, *, timeout=None) -> CommandResult:
        key = tuple(argv)
        self.calls.append(key)
        match key:
            case ("ip", "-j", "route", "show", "default"):
                return CommandResult('[{"dev":"enp1s0","gateway":"192.0.2.1","metric":100}]')
            case ("iw", "dev"):
                return CommandResult(iw_dev_output(("phy1", "wlan1", "managed")))
            case ("iw", "dev", "wlan1", "link"):
                return CommandResult("Not connected.\n")
            case ("iw", "reg", "get"):
                return CommandResult(f"global\ncountry {self.country}: DFS-JP\n")
            case ("iw", "phy", "phy1", "info"):
                return CommandResult(self.phy_info)
            case ("iw", "phy", "phy1", "interface", "add", "wppmon0", "type", "monitor", "flags", "fcsfail"):
                self.created = True
                return OK
            case ("iw", "dev", "wppmon0", "info"):
                if not self.created:
                    raise CommandError(key, "失敗", returncode=237)
                text = f"Interface wppmon0\n\tifindex 41\n\taddr {DOC_MAC}\n\ttype monitor\n\twiphy 1\n"
                if self.frequency is not None:
                    channel = f"\tchannel {CHANNEL_OF[self.frequency]} ({self.frequency} MHz)"
                    if self.width is None:
                        text += f"{channel}, width: 20 MHz (no HT), center1: {self.frequency} MHz\n"
                    else:
                        text += f"{channel}, width: {self.width[0]} MHz, center1: {self.width[1]} MHz\n"
                return CommandResult(text)
            case ("ip", "-j", "link", "show", "dev", "wppmon0"):
                if not self.created:
                    raise CommandError(key, "失敗", returncode=1)
                return CommandResult('[{"ifindex":41}]')
            case ("ip", "link", "set", "wppmon0", "up" | "down"):
                return OK
            case ("iw", "dev", "wppmon0", "del"):
                self.created = False
                return OK
            case ("iw", "dev", "wppmon0", "set", "freq", frequency, *width):
                if int(frequency) in self.unsupported:
                    raise CommandError(key, "失敗", returncode=161, stderr="command failed: Operation not supported (-95)")
                self.frequency = int(frequency)
                self.width = tuple(width) if width else None
                return OK
            case ("iw", "dev", "wppmon0", "survey", "dump"):
                return CommandResult(self.survey)
        raise AssertionError(f"想定外のコマンド: {key!r}")


class FakeSource:
    """今のチャンネルに用意したフレームを順に返す偽の受信元。"""

    def __init__(self, host: FakeHost, clock: FakeClock, frames: dict[int, list[bytes]]) -> None:
        self._host = host
        self._clock = clock
        self._frames = {frequency: list(items) for frequency, items in frames.items()}
        self.closed = False

    def receive(self, timeout: float):
        queue = self._frames.get(self._host.frequency, [])
        if not queue:
            self._clock.advance(timeout)
            return None
        self._clock.advance(0.01)
        return queue.pop(0), self._clock.now_ms() * 1_000_000

    def drops(self) -> int:
        return 0

    def close(self) -> None:
        self.closed = True


def radio(frequency: int, dbm: int | None = -60, *extra) -> list:
    fields = [f.channel(frequency), *extra]
    if dbm is not None:
        fields.append(f.signal(dbm))
    return fields


SCENARIO = {
    2412: [
        f.capture(radio(2412, -50, f.rate(1)), f.beacon(AP1, f.ssid_ie(b"example-a") + f.ds_ie(1) + f.bss_load_ie(5, 90) + f.ht_operation_ie(1))),
        f.capture(radio(2412, -55, f.mcs(7)), f.data_frame(STA, AP1, AP1, from_ds=True, qos=True)),
        f.capture(radio(2412, None), f.ack(STA)),
    ],
    5180: [
        # 前のチャンネル（2437）のラベルのまま届いたフレーム
        f.capture(radio(2437, -70, f.rate(1)), f.beacon(AP2, f.ds_ie(6))),
        f.capture(radio(5180, -48, f.rate(6)), f.beacon(AP3, f.ssid_ie(b"example-b") + f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42))),
        # 周波数は今のチャンネルなのに主チャンネルが違う beacon（5GHz では残りを疑う）
        f.capture(radio(5180, -66, f.rate(6)), f.beacon(AP2, f.ds_ie(40))),
        f.capture(radio(5180, -58, f.vht(((7, 2),), bandwidth=4)), f.data_frame(STA, AP3, AP3, from_ds=True, qos=True), corrupt=True),
    ],
    6135: [
        # 主チャンネル 37、80MHz（中心 39）の BSS の beacon
        f.capture(radio(6135, -62, f.rate(6)), f.beacon(AP1, f.ssid_ie(b"example-c") + f.he_operation_ie((37, 2, 39, 0)))),
        # 主チャンネル 33 の 80MHz（中心 39）の複製 beacon。37 は範囲に入るので食い違いではない
        f.capture(radio(6135, -64, f.rate(6)), f.beacon(AP2, f.he_operation_ie((33, 2, 39, 0), duplicate_beacon=True))),
        # 範囲（49〜61）に 37 が入らない beacon は食い違い
        f.capture(radio(6135, -70, f.rate(6)), f.beacon(AP3, f.he_operation_ie((53, 2, 55, 0)))),
    ],
}


class RunProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sysfs = Path(tmp.name)
        make_sysfs(self.sysfs, {"wlan1": ("1-2", "2357:0120", "rtw88_8821au")})
        self.clock = FakeClock()

    def probe(self, host: FakeHost, frames=SCENARIO, **config):
        sources: list[FakeSource] = []

        def open_source(interface: str) -> FakeSource:
            self.assertEqual(interface, "wppmon0")
            sources.append(FakeSource(host, self.clock, frames))
            return sources[-1]

        report = run_probe(
            ProbeConfig(DeviceSelector(driver="rtw88_8821au"), dwell_ms=500, **config),
            runner=host,
            clock=self.clock,
            open_source=open_source,
            sysfs_root=self.sysfs,
            progress=lambda _message: None,
        )
        return report, sources

    def test_full_run(self) -> None:
        host = FakeHost(unsupported={5260})
        report, sources = self.probe(host)
        channels = {item["channel"]: item for item in report["channels"]}
        self.assertEqual(list(channels), [1, 6, 36, 52])  # disabled の 14 は除く
        self.assertEqual(report["device"], {"driver": "rtw88_8821au"})
        self.assertEqual(report["survey"], "empty")

        ch1 = channels[1]
        self.assertEqual((ch1["frames"], ch1["decodable"], ch1["header_valid"]), (3, 3, 3))
        self.assertEqual(ch1["radiotap_fields"]["signal"], 2)
        self.assertEqual(ch1["radiotap_fields"]["mcs"], 1)
        self.assertEqual(ch1["types"], {"management": 1, "control": 1, "data": 1})
        self.assertEqual(ch1["beacons"]["bss_load"], 1)
        self.assertEqual(ch1["beacon_signal_dbm"], {"count": 1, "median": -50, "p10": -50})
        self.assertEqual(ch1["distinct_bss"], 1)
        self.assertGreater(ch1["dwell_ms"], 0)

        self.assertEqual(channels[6]["frames"], 0)

        ch36 = channels[36]
        self.assertEqual(ch36["frequency"]["previous"], 1)
        self.assertIsNotNone(ch36["timing_ms"]["last_previous_frame"])
        self.assertEqual(ch36["beacons"]["total"], 2)  # 前のチャンネルのラベルのものは数えない
        self.assertEqual(ch36["beacons"]["vht_operation"], 1)
        self.assertEqual(ch36["beacons"]["ds_mismatch"], 1)
        self.assertEqual(ch36["fcs"]["bad"], 1)
        self.assertEqual(ch36["types"]["data"], 1)
        self.assertEqual(ch36["good_fcs_types"]["data"], 0)  # Bad FCS のデータフレームは数えない
        self.assertEqual(ch36["phy"]["vht"], 1)

        self.assertEqual(channels[52]["error"], "channel_switch_unsupported")
        summary = report["summary"]
        self.assertEqual((summary["channels_probed"], summary["channels_failed"]), (3, 1))
        self.assertEqual(summary["frames"], 7)
        self.assertEqual(summary["channels_with_bss_load"], 1)

        self.assertFalse(host.created)
        self.assertTrue(sources[0].closed)
        self.assertNotIn(("iw", "reg", "set", "JP"), host.calls)

    def test_report_contains_no_identifiers(self) -> None:
        report, _ = self.probe(FakeHost())
        text = json.dumps(report, ensure_ascii=False)
        for secret in (DOC_MAC, "00005e0053", "example-a", "example-b", "enp1s0", "192.0.2.1", "wlan1", "1-2"):
            self.assertNotIn(secret, text)

    def test_route_is_checked_for_every_channel(self) -> None:
        host = FakeHost()
        self.probe(host)
        route_checks = host.calls.count(("ip", "-j", "route", "show", "default"))
        self.assertGreaterEqual(route_checks, 4 + 3)  # 検出・作成前後・cleanup に加えてチャンネルごと

    def test_regulatory_mismatch_stops_before_creating_monitor(self) -> None:
        host = FakeHost(country="US")
        with self.assertRaises(RegulatoryDomainError):
            self.probe(host)
        self.assertFalse(any(call[:3] == ("iw", "phy", "phy1") and "add" in call for call in host.calls))

    def test_channel_selection(self) -> None:
        host = FakeHost()
        report, _ = self.probe(host, bands=("5ghz",), channels=(36,))
        self.assertEqual([item["channel"] for item in report["channels"]], [36])

    def test_width(self) -> None:
        frames = {5180: [
            f.capture(radio(5180, -58, f.vht(((7, 2),), bandwidth=4)), f.data_frame(STA, AP3, AP3, from_ds=True, qos=True)),
            f.capture(radio(5180, -60, f.rate(6)), f.beacon(AP3, f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42))),
        ]}
        host = FakeHost(phy_info=IW_PHY_80)
        report, _ = self.probe(host, frames=frames, bands=("5ghz",), width_mhz=80)
        channels = {item["channel"]: item for item in report["channels"]}
        self.assertEqual(report["width_mhz"], 80)
        self.assertEqual(list(channels), [36, 40, 44, 48, 52])
        self.assertEqual((channels[36]["width_mhz"], channels[36]["center_frequency_mhz"]), (80, 5210))
        self.assertEqual(channels[48]["center_frequency_mhz"], 5210)
        self.assertEqual(channels[36]["bandwidth_mhz"], {"20": 0, "40": 0, "80": 1, "160": 0, "unknown": 1})
        # 52〜64 は 56 が使えないので、80MHz で受信しない（切替もしない）
        self.assertEqual((channels[52]["error"], channels[52]["center_frequency_mhz"]), ("width_unavailable", None))
        self.assertNotIn(("iw", "dev", "wppmon0", "set", "freq", "5260", "80", "5290"), host.calls)
        self.assertIn(("iw", "dev", "wppmon0", "set", "freq", "5180", "80", "5210"), host.calls)
        self.assertEqual(report["summary"]["bandwidth_mhz"]["80"], 1)

    def test_six_ghz_band(self) -> None:
        report, _ = self.probe(FakeHost(), bands=("6ghz",))
        channels = {item["channel"]: item for item in report["channels"]}
        self.assertEqual(list(channels), [1, 37])  # disabled の 97 は除く
        self.assertTrue(all(item["band"] == "6ghz" for item in channels.values()))
        ch37 = channels[37]
        self.assertEqual(ch37["frequency_mhz"], 6135)
        self.assertEqual(ch37["beacons"]["total"], 3)
        self.assertEqual(ch37["beacons"]["he_operation"], 3)
        self.assertEqual(ch37["beacons"]["ds_mismatch"], 1)


class SelectChannelsTest(unittest.TestCase):
    def test_filters_and_rejects_unavailable_channels(self) -> None:
        catalog = parse_iw_phy_info(IW_PHY)
        self.assertEqual([c.channel for c in select_channels(catalog, ("2ghz",), None)], [1, 6])
        self.assertEqual([c.channel for c in select_channels(catalog, ("2ghz", "5ghz"), (36, 1))], [36, 1])
        with self.assertRaisesRegex(ProbeError, "14"):
            select_channels(catalog, ("2ghz",), (14,))

    def test_channel_numbers_shared_by_bands_need_one_band(self) -> None:
        catalog = parse_iw_phy_info(IW_PHY)
        with self.assertRaisesRegex(ProbeError, "複数の帯域.*1"):
            select_channels(catalog, ("2ghz", "6ghz"), (1,))
        self.assertEqual([(c.band, c.channel) for c in select_channels(catalog, ("6ghz",), (1, 37))], [("6ghz", 1), ("6ghz", 37)])
        self.assertEqual([(c.band, c.channel) for c in select_channels(catalog, ("2ghz", "6ghz"), (6, 37))], [("2ghz", 6), ("6ghz", 37)])


class ChannelStatsTest(unittest.TestCase):
    def add(self, stats: ChannelStats, data: bytes, relative_ms: float | None = 5.0, previous: int | None = None) -> None:
        stats.add(decode_frame(data), 1000, relative_ms, previous)

    def test_ds_mismatch_is_counted_only_on_5ghz(self) -> None:
        stats = ChannelStats(Channel("2ghz", 6, 2437))
        self.add(stats, f.capture(radio(2437), f.beacon(AP1, f.ds_ie(1))))
        self.assertEqual(stats.beacons["ds_mismatch"], 0)
        self.assertEqual(stats.beacons["total"], 1)

    def test_bad_fcs_beacons_are_not_counted(self) -> None:
        stats = ChannelStats(Channel("5ghz", 36, 5180))
        self.add(stats, f.capture(radio(5180), f.beacon(AP1, f.ds_ie(36)), corrupt=True))
        self.assertEqual(stats.beacons["total"], 0)
        self.assertEqual(stats.to_dict()["distinct_bss"], 0)

    def test_signal_summary_and_good_types(self) -> None:
        stats = ChannelStats(Channel("5ghz", 36, 5180))
        for index, dbm in enumerate(range(-90, -40, 5)):  # -90〜-45 の 10件
            self.add(stats, f.capture(radio(5180, dbm, f.rate(6)), f.beacon(f.mac(index + 1), f.ds_ie(36))))
        self.add(stats, f.capture(radio(5180, None, f.rate(6)), f.beacon(AP1, f.ds_ie(36))))  # 信号強度なし
        self.add(stats, f.capture(radio(5180, -30), f.ack(STA), corrupt=True))
        result = stats.to_dict()
        self.assertEqual(result["beacon_signal_dbm"], {"count": 10, "median": -67.5, "p10": -90})
        self.assertEqual(result["good_fcs_types"], {"management": 11, "control": 0, "data": 0})
        self.assertEqual(ChannelStats(Channel("5ghz", 36, 5180)).to_dict()["beacon_signal_dbm"], {"count": 0, "median": None, "p10": None})

    def test_timing_and_undecodable_frames(self) -> None:
        stats = ChannelStats(Channel("5ghz", 36, 5180))
        self.add(stats, f.capture(radio(5180), f.ack(STA)), relative_ms=3.0)
        self.add(stats, f.capture(radio(5180), f.ack(STA)), relative_ms=1.0)
        self.add(stats, f.capture(radio(2412), f.ack(STA)), relative_ms=-2.0, previous=2412)
        self.add(stats, b"\x01\x00")
        result = stats.to_dict()
        self.assertEqual(result["timing_ms"]["first_current_frame"], 1.0)
        self.assertEqual(result["timing_ms"]["last_previous_frame"], -2.0)
        self.assertEqual((result["frames"], result["decodable"]), (4, 3))


class CheckSurveyTest(unittest.TestCase):
    def test_states(self) -> None:
        command = ("iw", "dev", "wppmon0", "survey", "dump")

        class Runner:
            def __init__(self, response):
                self.response = response

            def run(self, argv, *, timeout=None):
                self.argv = tuple(argv)
                if isinstance(self.response, Exception):
                    raise self.response
                return CommandResult(self.response)

        present = "Survey data from wppmon0\n\tfrequency:\t5180 MHz [in use]\n\tchannel active time:\t100 ms\n"
        self.assertEqual(check_survey(Runner(present), "wppmon0"), "present")
        self.assertEqual(check_survey(Runner(""), "wppmon0"), "empty")
        self.assertEqual(check_survey(Runner(CommandError(command, "失敗", returncode=1)), "wppmon0"), "error")


class ProbeCommandTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(argv)
            except SystemExit as exit_:
                code = exit_.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_argument_errors(self) -> None:
        for argv in (
            ["probe"],
            ["probe", "--driver", "x", "--usb-path", "1-2"],
            ["probe", "--driver", "x", "--bands", "7"],
            ["probe", "--driver", "x", "--dwell-ms", "50"],
            ["probe", "--driver", "x", "--channels", "a"],
            ["probe", "--driver", "x", "--expected-country", "JPN"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_main(argv)[0], 2)

    def test_success_prints_json(self) -> None:
        with patch("wpp.probe.run_probe", return_value={"probe_version": 1}) as run:
            code, stdout, _ = self.run_main(["probe", "--usb-path", "1-2", "--bands", "5", "--channels", "36,40", "--dwell-ms", "1500"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"probe_version": 1})
        config = run.call_args.args[0]
        self.assertEqual((config.selector.usb_path, config.bands, config.channels, config.dwell_ms), ("1-2", ("5ghz",), (36, 40), 1500))

    def test_six_ghz_band_option(self) -> None:
        with patch("wpp.probe.run_probe", return_value={"probe_version": 1}) as run:
            code, _, _ = self.run_main(["probe", "--driver", "x", "--bands", "5,6"])
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.args[0].bands, ("5ghz", "6ghz"))
        self.assertEqual(run.call_args.args[0].width_mhz, 20)
        with patch("wpp.probe.run_probe", return_value={"probe_version": 1}) as run:
            self.assertEqual(self.run_main(["probe", "--driver", "x", "--width", "80"])[0], 0)
        self.assertEqual(run.call_args.args[0].width_mhz, 80)
        self.assertEqual(self.run_main(["probe", "--driver", "x", "--width", "60"])[0], 2)

    def test_failures_are_reported_briefly(self) -> None:
        with patch("wpp.probe.run_probe", side_effect=RegulatoryDomainError("規制ドメインが期待値と一致しない")):
            code, stdout, stderr = self.run_main(["probe", "--driver", "x"])
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("規制ドメインが期待値と一致しない", stderr)

    def test_interrupt_keeps_signal_exit_code(self) -> None:
        with patch("wpp.probe.run_probe", side_effect=MonitorInterrupted(2)):
            code, _, _ = self.run_main(["probe", "--driver", "x"])
        self.assertEqual(code, 130)


@unittest.skipIf(hasattr(socket, "AF_PACKET"), "Linux では実際のソケットを開いてしまう")
class PacketSocketTest(unittest.TestCase):
    def test_requires_linux(self) -> None:
        with self.assertRaisesRegex(OSError, "Linux"):
            PacketSocket("wppmon0")


if __name__ == "__main__":
    unittest.main()
