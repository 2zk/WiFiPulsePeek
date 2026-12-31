import struct
import unittest

from tests import frames as f
from wpp.decode.radiotap import parse_radiotap


class ParseRadiotapTest(unittest.TestCase):
    def test_header_without_fields(self) -> None:
        radiotap = parse_radiotap(f.build_radiotap())
        self.assertEqual((radiotap.length, radiotap.present, radiotap.complete), (8, frozenset(), True))
        self.assertIsNone(radiotap.signal_dbm)

    def test_typical_mac80211_layout_with_alignment(self) -> None:
        # flags(1) rate(1) channel(境界2) signal(1) rx_flags(境界2)
        data = f.build_radiotap([f.flags(0x10), f.rate(6), f.channel(5180, 0x0140), f.signal(-61), f.rx_flags()])
        radiotap = parse_radiotap(data + b"\x80\x00")
        self.assertTrue(radiotap.complete)
        self.assertEqual(radiotap.length, len(data))
        self.assertEqual(radiotap.present, frozenset({1, 2, 3, 5, 14}))
        self.assertEqual((radiotap.flags, radiotap.rate_500kbps), (0x10, 12))
        self.assertEqual((radiotap.channel_mhz, radiotap.channel_flags), (5180, 0x0140))
        self.assertEqual(radiotap.signal_dbm, -61)
        self.assertTrue(radiotap.has_fcs)
        self.assertFalse(radiotap.bad_fcs_flag)

    def test_tsft_is_aligned_to_eight_bytes(self) -> None:
        data = f.build_radiotap([f.tsft(0x0102030405060708), f.flags(0), f.channel(2412)])
        radiotap = parse_radiotap(data)
        self.assertEqual(radiotap.tsft, 0x0102030405060708)
        self.assertEqual(radiotap.channel_mhz, 2412)

    def test_alignment_padding_is_respected(self) -> None:
        # flags の後ろの A-MPDU status は4バイト境界に揃う
        data = f.build_radiotap([f.flags(0), f.ampdu(0xDEADBEEF), f.mcs(7)])
        radiotap = parse_radiotap(data)
        self.assertEqual(radiotap.ampdu_reference, 0xDEADBEEF)
        self.assertEqual(radiotap.mcs, (0x07, 0, 7))

    def test_multiple_antennas_use_the_strongest_signal(self) -> None:
        data = f.build_radiotap(
            [f.flags(0), f.channel(2412), f.signal(-60)],
            [f.signal(-58), f.antenna(0)],
            [f.signal(-65), f.antenna(1)],
        )
        radiotap = parse_radiotap(data)
        self.assertTrue(radiotap.complete)
        self.assertEqual(radiotap.signal_dbm, -58)
        self.assertIn(11, radiotap.present)
        self.assertEqual(radiotap.channel_mhz, 2412)

    def test_vht_and_he_raw_values(self) -> None:
        radiotap = parse_radiotap(f.build_radiotap([f.vht(((9, 2),), bandwidth=4), f.he(1, 2, 3, 4, 5, 6)]))
        self.assertEqual(len(radiotap.vht), 12)
        self.assertEqual(radiotap.he, (1, 2, 3, 4, 5, 6))

    def test_vendor_namespace_is_skipped(self) -> None:
        # 語0: flags + vendor 名前空間、語1: vendor（3バイト）、語1 の bit29 で radiotap に戻り、語2: signal
        word0 = (1 << 1) | (1 << 30) | (1 << 31)
        word1 = 0x1 | (1 << 29) | (1 << 31)
        word2 = 1 << 5
        body = bytes([0x00])  # flags（位置 16）
        body += b"\x00"  # vendor 名前空間ヘッダの2バイト境界
        body += bytes.fromhex("00005e") + bytes([0]) + struct.pack("<H", 3)  # OUI、sub namespace、skip_length
        body += b"\xaa\xbb\xcc"  # vendor のデータ
        body += struct.pack("<b", -47)
        header = struct.pack("<BBH", 0, 0, 16 + len(body)) + struct.pack("<III", word0, word1, word2)
        radiotap = parse_radiotap(header + body)
        self.assertTrue(radiotap.complete)
        self.assertEqual(radiotap.flags, 0)
        self.assertEqual(radiotap.signal_dbm, -47)

    def test_unknown_field_stops_parsing_but_keeps_earlier_values(self) -> None:
        # 2語目が radiotap 名前空間を再開しない → フィールド番号 32 以降は未知
        word0 = (1 << 5) | (1 << 31)
        word1 = 1 << 0
        data = struct.pack("<BBH", 0, 0, 13) + struct.pack("<II", word0, word1) + struct.pack("<b", -70)
        radiotap = parse_radiotap(data)
        self.assertFalse(radiotap.complete)
        self.assertEqual(radiotap.signal_dbm, -70)

    def test_tlv_area_is_not_parsed(self) -> None:
        word = (1 << 5) | (1 << 28)
        data = struct.pack("<BBH", 0, 0, 16) + struct.pack("<I", word) + struct.pack("<b", -55) + b"\x00" * 7
        radiotap = parse_radiotap(data)
        self.assertEqual(radiotap.signal_dbm, -55)
        self.assertIn(28, radiotap.present)

    def test_rx_quality_tlv(self) -> None:
        # 改修版の rtw89 の受信の品質。EHT などほかの TLV は読み飛ばす。アンテナごとの語の後ろでも読める
        eht = f.tlv(34, b"\x00" * 40)
        data = f.build_radiotap([f.channel(5220), f.signal(-60)], [f.signal(-61)],
                                tlvs=eht + f.rx_quality_tlv(31, 120))
        radiotap = parse_radiotap(data)
        self.assertEqual((radiotap.snr_db, radiotap.evm_min_qdb, radiotap.signal_dbm), (31, 120, -60))
        self.assertTrue(radiotap.complete)
        self.assertEqual(parse_radiotap(f.build_radiotap([f.signal(-60)])).snr_db, None)
        others = {
            "別の OUI": f.rx_quality_tlv(31, oui=b"\x00\x11\x22"),
            "別の種類": f.rx_quality_tlv(31, vendor_type=2),
            "EHT だけ": eht,
        }
        for name, tlvs in others.items():
            with self.subTest(name=name):
                self.assertIsNone(parse_radiotap(f.build_radiotap([f.signal(-60)], tlvs=tlvs)).snr_db)
        # TLV のビットが最後でない語に立つときは読まず、解析できないとする
        misplaced = bytearray(f.build_radiotap([f.signal(-60)], [f.signal(-61)], tlvs=f.rx_quality_tlv(31)))
        first, last = struct.unpack_from("<II", misplaced, 4)
        struct.pack_into("<II", misplaced, 4, first | (1 << 28), last & ~(1 << 28))
        self.assertEqual((parse_radiotap(bytes(misplaced)).snr_db, parse_radiotap(bytes(misplaced)).complete),
                         (None, False))
        # 長さがヘッダを超える TLV は読まない
        broken = bytearray(f.build_radiotap([f.signal(-60)], tlvs=f.rx_quality_tlv(31)))
        broken[2:4] = struct.pack("<H", len(broken) - 4)
        self.assertIsNone(parse_radiotap(bytes(broken)).snr_db)

    def test_both_namespace_bits_are_invalid(self) -> None:
        word = (1 << 5) | (1 << 29) | (1 << 30) | (1 << 31)
        data = struct.pack("<BBH", 0, 0, 13) + struct.pack("<II", word, 0) + struct.pack("<b", -50)
        self.assertFalse(parse_radiotap(data).complete)

    def test_field_overrunning_the_header_is_incomplete(self) -> None:
        data = struct.pack("<BBH", 0, 0, 9) + struct.pack("<I", 1 << 3) + b"\x00" + b"\x00" * 8
        radiotap = parse_radiotap(data)
        self.assertFalse(radiotap.complete)
        self.assertIsNone(radiotap.channel_mhz)

    def test_invalid_headers_return_none(self) -> None:
        cases = {
            "too short": b"\x00\x00\x08",
            "version 1": struct.pack("<BBHI", 1, 0, 8, 0),
            "length below 8": struct.pack("<BBHI", 0, 0, 4, 0),
            "length beyond data": struct.pack("<BBHI", 0, 0, 64, 0),
            "bitmap chain cut": struct.pack("<BBHI", 0, 0, 8, 1 << 31),
        }
        for label, data in cases.items():
            with self.subTest(case=label):
                self.assertIsNone(parse_radiotap(data))


if __name__ == "__main__":
    unittest.main()
