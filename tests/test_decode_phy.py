import unittest

from tests import frames as f
from wpp.decode.phy import phy_info
from wpp.decode.radiotap import parse_radiotap


def phy(*fields):
    return phy_info(parse_radiotap(f.build_radiotap(list(fields))))


class PhyInfoTest(unittest.TestCase):
    def test_unknown_without_radiotap_or_rate(self) -> None:
        self.assertEqual(phy_info(None).kind, "unknown")
        self.assertEqual(phy(f.channel(2412)).kind, "unknown")

    def test_legacy_rate_and_preamble(self) -> None:
        info = phy(f.flags(0x02), f.rate(11))
        self.assertEqual((info.kind, info.rate_500kbps, info.short_preamble), ("legacy", 22, True))
        self.assertIsNone(phy(f.rate(6)).short_preamble)

    def test_ht(self) -> None:
        info = phy(f.mcs(15, bandwidth=1, short_gi=True))
        self.assertEqual(
            (info.kind, info.mcs, info.nss, info.bandwidth_mhz, info.guard_interval_ns),
            ("ht", 15, 2, 40, 400),
        )
        self.assertEqual(phy(f.mcs(7, bandwidth=2)).bandwidth_mhz, 20)  # 40MHz 内の 20L

    def test_ht_unknown_bits(self) -> None:
        info = phy(f.mcs(7, known=0x00))
        self.assertEqual((info.mcs, info.nss, info.bandwidth_mhz, info.guard_interval_ns), (None, None, None, None))

    def test_vht(self) -> None:
        info = phy(f.vht(((9, 2),), bandwidth=4, short_gi=True, known=0x0044))
        self.assertEqual(
            (info.kind, info.mcs, info.nss, info.bandwidth_mhz, info.guard_interval_ns),
            ("vht", 9, 2, 80, 400),
        )
        self.assertEqual(phy(f.vht(((0, 0), (5, 1)), bandwidth=11)).mcs, 5)  # 最初に現れるユーザー
        self.assertEqual(phy(f.vht(((5, 1),), bandwidth=11)).bandwidth_mhz, 160)
        self.assertIsNone(phy(f.vht(((5, 1),), bandwidth=4, known=0)).bandwidth_mhz)

    def test_he_su(self) -> None:
        data1 = 0x0000 | 0x0020 | 0x4000  # SU、MCS と BW を既知
        data2 = 0x0002 | 0x0004  # GI と LTF 数を既知
        data3 = 11 << 8
        data5 = 2 | (0 << 4) | (2 << 6) | (1 << 8)  # 80MHz、GI 0.8us、2x LTF、LTF 2個
        info = phy(f.he(data1, data2, data3, 0, data5, 2))
        self.assertEqual(
            (info.kind, info.he_format, info.mcs, info.nss, info.bandwidth_mhz, info.guard_interval_ns,
             info.he_ltf_size, info.he_ltf_count),
            ("he", 0, 11, 2, 80, 800, 2, 2),
        )

    def test_he_ru_and_unknown_values(self) -> None:
        info = phy(f.he(0x0002 | 0x4000, 0, 0, 0, 6, 0))  # MU、106-tone RU
        self.assertEqual((info.he_format, info.he_ru_code, info.bandwidth_mhz), (2, 6, None))
        self.assertEqual((info.mcs, info.nss, info.guard_interval_ns, info.he_ltf_count), (None, None, None, None))

    def test_he_takes_priority(self) -> None:
        self.assertEqual(phy(f.rate(6), f.mcs(7), f.he()).kind, "he")


if __name__ == "__main__":
    unittest.main()
