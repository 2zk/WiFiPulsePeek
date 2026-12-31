"""wpp replay の結合テスト: 合成フレーム → pcap → replay → observation。"""

import io
import json
import struct
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tests import frames as f
from wpp.capture.pcap import PcapError, read_pcap, write_pcap
from wpp.cli import main
from wpp.radio.channels import center_frequency_mhz, channel_of
from wpp.replay import reconstruct_dwells, step_for
from wpp.config import SamplingConfig

START_NS = 1_767_225_600_000_000_000
AP1, AP2, STA = f.mac(1), f.mac(2), f.mac(9)


def at(ms: float) -> int:
    return START_NS + round(ms * 1_000_000)


def frame(frequency: int, mpdu: bytes, dbm: int = -60) -> bytes:
    return f.capture([f.channel(frequency), f.rate(6), f.signal(dbm)], mpdu)


def beacon(ies: bytes, bssid: bytes = AP1) -> bytes:
    return f.beacon(bssid, f.ssid_ie(b"example-net") + ies)


SCENARIO = [
    # ch1 の dwell（0〜2000ms）
    (at(0), frame(2412, beacon(f.ds_ie(1) + f.bss_load_ie(3, 128)))),
    (at(100), frame(2412, f.data_frame(STA, AP1, AP1, from_ds=True, retry=True))),
    (at(1500), frame(2412, f.ack(STA))),
    # ch36 の dwell（2000〜3500ms）。最初に ch1 の残りが届く
    (at(2000), frame(5180, beacon(f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42), AP2))),
    (at(2010), frame(2412, f.ack(STA))),  # 前のチャンネルの残り（捨てる）
    (at(2100), f.capture([f.signal(-70)], f.ack(STA))),  # 周波数のないフレームは今の dwell に入れる
    (at(2200), frame(5180, f.data_frame(STA, AP2, AP2, from_ds=True), dbm=-55)),
    # 2巡目の ch1（3500ms〜）
    (at(3500), frame(2412, beacon(f.ds_ie(1)))),
    (at(3600), frame(2412, f.ack(STA))),
]


class ChannelOfTest(unittest.TestCase):
    def test_inverse_of_center_frequency(self) -> None:
        for band, numbers in (("2ghz", (1, 6, 13, 14)), ("5ghz", (36, 64, 144, 177)), ("6ghz", (1, 2, 37, 233))):
            for number in numbers:
                with self.subTest(band=band, channel=number):
                    self.assertEqual(channel_of(band, center_frequency_mhz(band, number)), number)
        self.assertIsNone(channel_of("2ghz", 2413))
        self.assertIsNone(channel_of("2ghz", 2482))
        self.assertIsNone(channel_of("60ghz", 58320))


class PcapTest(unittest.TestCase):
    def test_round_trip_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.pcap"
            write_pcap(path, SCENARIO)
            self.assertEqual(list(read_pcap(path)), SCENARIO)

            # マイクロ秒精度・ビッグエンディアンの pcap も読める
            big = Path(tmp) / "big.pcap"
            data = b"\x01\x02\x03"
            big.write_bytes(struct.pack(">IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127)
                            + struct.pack(">IIII", 10, 5, len(data), len(data)) + data)
            self.assertEqual(list(read_pcap(big)), [(10_000_005_000, data)])

            for name, content, pattern in (
                ("short.pcap", b"\xd4\xc3", "ヘッダが短い"),
                ("ng.pcap", b"\x0a\x0d\x0d\x0a" + b"\x00" * 20, "pcapng"),
                ("ether.pcap", struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1), "linktype"),
                ("cut.pcap", path.read_bytes()[:-3], "途中で終わっている"),
            ):
                with self.subTest(name):
                    bad = Path(tmp) / name
                    bad.write_bytes(content)
                    with self.assertRaisesRegex(PcapError, pattern):
                        list(read_pcap(bad))


class ReconstructTest(unittest.TestCase):
    def test_dwells(self) -> None:
        dwells = list(reconstruct_dwells(SCENARIO, 80))
        self.assertEqual([(d.step.channel.channel, d.cycle) for d in dwells], [(1, 0), (36, 0), (1, 1)])
        first, second, third = dwells
        self.assertEqual((first.dwell_ms, len(first.frames)), (2000.0, 3))
        self.assertEqual((second.dwell_ms, len(second.frames), second.discarded), (1500.0, 3, {"other_frequency": 1}))
        self.assertEqual((second.step.width_mhz, second.step.center_mhz, second.step.channels), (80, 5210, (36, 40, 44, 48)))
        self.assertEqual(third.dwell_ms, 100.0)
        self.assertEqual(first.started_ms, START_NS // 1_000_000)

    def test_twenty_mhz_and_unknown_frequency(self) -> None:
        packets = [(at(0), frame(5180, f.ack(STA))), (at(10), frame(4920, f.ack(STA))), (at(700), frame(5200, f.ack(STA)))]
        dwells = list(reconstruct_dwells(packets, 20))
        # 4920MHz（4.9GHz 帯）はチャンネル番号にできないので、その dwell は出さない
        self.assertEqual([(d.step.channel.channel, d.step.width_mhz) for d in dwells], [(36, 20), (40, 20)])
        self.assertIsNone(step_for(4920, 20, SamplingConfig()))
        self.assertIsNone(step_for(3000, 20, SamplingConfig()))
        # 20MHz の指定なら、5GHz もまとまりにしない
        self.assertEqual(step_for(5180, 20, SamplingConfig()).channels, (36,))


class ReplayCommandTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_pcap_to_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture.pcap"
            write_pcap(path, SCENARIO)
            code, stdout, stderr = self.run_main(["replay", str(path), "--width", "80"])
        self.assertEqual(code, 0, stderr)
        records = [json.loads(line) for line in stdout.splitlines()]
        self.assertEqual([r["type"] for r in records], ["observation"] * 3)
        ch1, ch36, again = records
        self.assertEqual((ch1["frames_mgmt"], ch1["frames_ctrl"], ch1["frames_data"]), (1, 1, 1))
        self.assertEqual((ch1["retry_count"], ch1["retry_eligible"]), (1, 2))
        self.assertEqual(ch1["bss"][0]["bssload_reports"], 1)
        self.assertEqual(ch1["bss"][0]["cu_max"], 128)
        self.assertEqual((ch1["dwell_ms"], ch1["survey_active_ms"]), (2000, None))
        self.assertEqual(ch1["availability"]["survey"]["reason"], "driver_no_survey")
        self.assertEqual((ch36["width_mhz"], ch36["channels"], ch36["rssi_count"]), (80, [36, 40, 44, 48], 3))
        self.assertEqual([(b["channel"], b["visited"]) for b in ch36["bss"]], [(36, True)])
        self.assertEqual(ch36["bss"][0]["bss_primary"], 1)
        self.assertGreater(ch36["airtime_est_us"], 0)
        self.assertEqual(again["bss"][0]["bss_primary"], 1)  # 同じ BSS は一時表で1つ
        for secret in ("example-net", "00:00:5e", "00005e"):
            self.assertNotIn(secret, stdout)

    def test_errors(self) -> None:
        code, stdout, stderr = self.run_main(["replay", "/nonexistent/wpp.pcap"])
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("wpp replay:", stderr)


if __name__ == "__main__":
    unittest.main()
