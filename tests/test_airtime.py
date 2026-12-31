"""airtime の推定。期待値は IEEE 802.11-2020 の TXTIME の式から手で計算した。"""

import unittest

from tests import frames as f
from wpp.aggregate.airtime import estimate_airtime, nav_sum_us, ppdu_airtime_us
from wpp.decode import decode_frame
from wpp.decode.phy import PhyInfo

STA, AP = f.mac(9), f.mac(1)


def legacy(rate_mbps: float, short_preamble: bool | None = None) -> PhyInfo:
    return PhyInfo("legacy", rate_500kbps=round(rate_mbps * 2), short_preamble=short_preamble)


class PpduAirtimeTest(unittest.TestCase):
    def test_table(self) -> None:
        cases = [
            # (説明, PHY, PSDU のバイト数, 帯域, 期待値 µs)
            ("DSSS 1Mbps、長いプリアンブル、ACK", legacy(1), 14, "2ghz", 192 + 112),
            ("DSSS 1Mbps は短いプリアンブルを使えない", legacy(1, True), 14, "2ghz", 304),
            ("CCK 11Mbps、短いプリアンブル", legacy(11, True), 1500, "2ghz", 96 + 1091),  # ceil(12000 / 11)
            ("CCK 5.5Mbps、長いプリアンブル", legacy(5.5), 100, "2ghz", 192 + 146),  # ceil(800 / 5.5)
            ("OFDM 6Mbps、5GHz、ACK", legacy(6), 14, "5ghz", 20 + 4 * 6),  # ceil(134 / 24) = 6
            ("ERP-OFDM 24Mbps、2.4GHz は信号拡張 6µs", legacy(24), 14, "2ghz", 20 + 4 * 2 + 6),
            ("OFDM 54Mbps、1500 バイト", legacy(54), 1500, "5ghz", 20 + 4 * 56),  # ceil(12022 / 216) = 56
            ("HT MCS7、20MHz、長い GI", PhyInfo("ht", mcs=7, nss=1, bandwidth_mhz=20, guard_interval_ns=800),
             1500, "5ghz", 36 + 4 * 47),  # ceil(12022 / 260) = 47
            ("HT MCS15、40MHz、短い GI、2.4GHz", PhyInfo("ht", mcs=15, nss=2, bandwidth_mhz=40, guard_interval_ns=400),
             1500, "2ghz", 40 + 44 + 6),  # 12 シンボル → 4 × ceil(43.2 / 4)
            ("VHT MCS9、80MHz、2SS、短い GI", PhyInfo("vht", mcs=9, nss=2, bandwidth_mhz=80, guard_interval_ns=400),
             4000, "5ghz", 44 + 40),  # N_DBPS 3120、11 シンボル → 4 × ceil(39.6 / 4)
            ("VHT MCS0、20MHz、3SS は VHT-LTF が4つ", PhyInfo("vht", mcs=0, nss=3, bandwidth_mhz=20, guard_interval_ns=800),
             100, "5ghz", (16 + 4 + 8 + 4 + 16 + 4) + 4 * 11),  # N_DBPS 78、ceil(822 / 78) = 11
            ("HE SU MCS11、80MHz、2SS、GI 0.8、2x LTF",
             PhyInfo("he", mcs=11, nss=2, bandwidth_mhz=80, guard_interval_ns=800, he_format=0, he_ltf_size=2, he_ltf_count=2),
             4000, "6ghz", 36 + 2 * 7.2 + 2 * 13.6),  # N_DBPS 16333.3、2 シンボル
            ("HE EXT SU は HE-SIG-A が 16µs",
             PhyInfo("he", mcs=0, nss=1, bandwidth_mhz=20, guard_interval_ns=3200, he_format=1, he_ltf_size=3, he_ltf_count=1),
             100, "5ghz", (16 + 4 + 4 + 16 + 4 + 16.0) + 8 * 16.0),  # N_DBPS 117、ceil(822 / 117) = 8
        ]
        for name, phy, length, band, expected in cases:
            with self.subTest(name):
                self.assertAlmostEqual(ppdu_airtime_us(phy, length, band), expected, places=6)

    def test_unknown_inputs_are_not_estimated(self) -> None:
        for name, phy in (
            ("PBCC 22Mbps", legacy(22)),
            ("レートなし", PhyInfo("legacy")),
            ("HT MCS32", PhyInfo("ht", mcs=32, nss=None, bandwidth_mhz=40)),
            ("HT の帯域幅が不明", PhyInfo("ht", mcs=7, nss=1, bandwidth_mhz=None)),
            ("VHT の帯域幅が不明", PhyInfo("vht", mcs=7, nss=1, bandwidth_mhz=None)),
            ("VHT MCS10", PhyInfo("vht", mcs=10, nss=1, bandwidth_mhz=80)),
            ("HE MU", PhyInfo("he", mcs=7, nss=1, bandwidth_mhz=80, he_format=2)),
            ("HE の MCS が不明", PhyInfo("he", mcs=None, nss=1, bandwidth_mhz=80, he_format=0)),
            ("不明な PHY", PhyInfo("unknown")),
        ):
            with self.subTest(name):
                self.assertIsNone(ppdu_airtime_us(phy, 100, "5ghz"))
        self.assertIsNone(ppdu_airtime_us(legacy(6), 0, "5ghz"))

    def test_unknown_gi_and_ltf_take_the_short_side(self) -> None:
        phy = PhyInfo("he", mcs=7, nss=1, bandwidth_mhz=20, he_format=0)
        known = PhyInfo("he", mcs=7, nss=1, bandwidth_mhz=20, he_format=0, guard_interval_ns=800, he_ltf_size=2, he_ltf_count=1)
        self.assertAlmostEqual(ppdu_airtime_us(phy, 500, "5ghz"), ppdu_airtime_us(known, 500, "5ghz"))


class EstimateAirtimeTest(unittest.TestCase):
    def test_ampdu_is_one_ppdu(self) -> None:
        def vht_frame(payload: int, reference: int) -> bytes:
            fields = [f.channel(5180), f.vht(((7, 1),), bandwidth=4), f.ampdu(reference)]
            return f.capture(fields, f.data_frame(STA, AP, AP, from_ds=True, payload=b"\x00" * payload))

        frames = [decode_frame(vht_frame(1472, 1)), decode_frame(vht_frame(1473, 1)), decode_frame(vht_frame(1472, 2))]
        self.assertEqual([frame.psdu_length for frame in frames], [1500, 1501, 1500])
        result = estimate_airtime(frames, "5ghz")
        # 参照番号 1: PSDU = 4 + 1500、4 バイト境界に埋めて + 4 + 1501 = 3009 → N_DBPS 1170 で 21 シンボル
        # 参照番号 2: PSDU = 4 + 1504 → 11 シンボル。プリアンブルはどちらも 40µs
        self.assertEqual(result.airtime_us, (40 + 4 * 21) + (40 + 4 * 11))
        self.assertEqual(result.rated_frames, 3)

    def test_frames_without_rate_and_fcs(self) -> None:
        no_rate = decode_frame(f.capture([f.channel(2412)], f.ack(STA)))
        no_fcs = decode_frame(f.capture([f.channel(2412), f.rate(1)], f.ack(STA), fcs=False))
        bad = decode_frame(f.capture([f.channel(2412), f.rate(1)], f.ack(STA), corrupt=True))
        self.assertEqual(no_fcs.psdu_length, 14)  # FCS がなければ 4 バイト足す
        result = estimate_airtime([no_rate, no_fcs, bad, decode_frame(b"\x00\x01")], "2ghz")
        self.assertEqual((result.airtime_us, result.rated_frames), (304 * 2, 2))  # FCS 不良も媒体を占有した

    def test_nav_sum(self) -> None:
        frames = [
            decode_frame(f.capture([f.channel(5180)], f.rts(STA, AP, duration=300))),
            decode_frame(f.capture([f.channel(5180)], f.cts(STA, duration=250))),
            decode_frame(f.capture([f.channel(5180)], f.cts(STA, duration=999), corrupt=True)),  # FCS 不良は除く
            decode_frame(f.capture([f.channel(5180)], f.data_frame(STA, AP, AP, duration=44))),  # データは除く
            decode_frame(f.capture([f.channel(5180)], f.ack(STA, duration=0x8001))),  # NAV でない Duration/ID
        ]
        self.assertEqual(nav_sum_us(frames), 550)


if __name__ == "__main__":
    unittest.main()
