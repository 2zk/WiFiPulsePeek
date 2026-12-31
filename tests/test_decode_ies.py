import struct
import unittest

from tests import frames as f
from wpp.decode.ies import BssLoad, ChannelSpan, HeOperation, HtOperation, SixGhzOperation, VhtOperation, parse_beacon_body

FIXED = struct.pack("<QHH", 0, 100, 0x0401)


def body(*ies: bytes) -> bytes:
    return FIXED + b"".join(ies)


class ParseBeaconBodyTest(unittest.TestCase):
    def test_reads_operation_elements(self) -> None:
        info = parse_beacon_body(body(
            f.ssid_ie(b"example-net"), f.ds_ie(36), f.bss_load_ie(7, 128),
            f.ht_operation_ie(36, 1, True), f.vht_operation_ie(1, 42), f.he_operation_ie(),
        ))
        self.assertEqual((info.ssid, info.ssid_length, info.hidden), (b"example-net", 11, False))
        self.assertEqual(info.ds_channel, 36)
        self.assertEqual(info.bss_load, BssLoad(7, 128))
        self.assertEqual(info.ht_operation, HtOperation(36, 1, True))
        self.assertEqual(info.vht_operation, VhtOperation(1, 42, 0))
        self.assertEqual(info.he_operation, HeOperation())
        self.assertFalse(info.truncated)

    def test_six_ghz_operation_information(self) -> None:
        info = parse_beacon_body(body(f.he_operation_ie((37, 2, 39, 0), duplicate_beacon=True)))
        self.assertEqual(info.he_operation, HeOperation(SixGhzOperation(37, 2, 39, 0, True)))

    def test_six_ghz_information_follows_optional_fields(self) -> None:
        for vht_info, co_hosted in ((True, False), (False, True), (True, True)):
            with self.subTest(vht_info=vht_info, co_hosted=co_hosted):
                info = parse_beacon_body(body(f.he_operation_ie((5, 0, 5, 0), vht_info=vht_info, co_hosted=co_hosted)))
                self.assertEqual(info.he_operation, HeOperation(SixGhzOperation(5, 0, 5, 0, False)))

    def test_short_six_ghz_information_is_ignored(self) -> None:
        info = parse_beacon_body(body(f.he_operation_ie((37, 2, 39, 0), six_ghz_length=4)))
        self.assertEqual(info.he_operation, HeOperation())
        self.assertFalse(info.truncated)
        self.assertEqual(parse_beacon_body(body(f.ie(255, bytes([36, 0, 0])))).he_operation, HeOperation())

    def test_hidden_ssid(self) -> None:
        for ssid in (b"", b"\x00" * 8):
            with self.subTest(ssid=ssid):
                info = parse_beacon_body(body(f.ssid_ie(ssid)))
                self.assertTrue(info.hidden)
                self.assertIsNone(info.ssid)
                self.assertEqual(info.ssid_length, len(ssid))

    def test_truncation_keeps_earlier_elements(self) -> None:
        info = parse_beacon_body(body(f.ds_ie(6), bytes([11, 5, 1, 0])))
        self.assertTrue(info.truncated)
        self.assertEqual(info.ds_channel, 6)
        self.assertIsNone(info.bss_load)
        self.assertTrue(parse_beacon_body(b"\x00" * 5).truncated)
        self.assertTrue(parse_beacon_body(body(f.ds_ie(6)) + b"\x03").truncated)

    def test_bss_load_with_unexpected_length_is_ignored(self) -> None:
        self.assertIsNone(parse_beacon_body(body(f.ie(11, b"\x01\x00\x80\x00"))).bss_load)

    def test_ssid_is_not_in_repr(self) -> None:
        info = parse_beacon_body(body(f.ssid_ie(b"example-private")))
        self.assertNotIn("example-private", repr(info))


class ChannelSpanTest(unittest.TestCase):
    def span(self, *ies: bytes) -> ChannelSpan | None:
        return parse_beacon_body(body(*ies)).channel_span()

    def test_twenty_mhz_from_ds_parameter(self) -> None:
        self.assertEqual(self.span(f.ds_ie(6)), ChannelSpan(6, 20, ((6, 20),)))

    def test_ht40_above_and_below(self) -> None:
        self.assertEqual(self.span(f.ht_operation_ie(1, 1, True)), ChannelSpan(1, 40, ((3, 40),)))
        self.assertEqual(self.span(f.ht_operation_ie(40, 3, True)), ChannelSpan(40, 40, ((38, 40),)))
        self.assertEqual(self.span(f.ht_operation_ie(36, 1, False)), ChannelSpan(36, 20, ((36, 20),)))

    def test_vht_widths(self) -> None:
        ht = f.ht_operation_ie(36, 1, True)
        self.assertEqual(self.span(ht, f.vht_operation_ie(1, 42)), ChannelSpan(36, 80, ((42, 80),)))
        self.assertEqual(self.span(ht, f.vht_operation_ie(1, 42, 50)), ChannelSpan(36, 160, ((50, 160),)))
        self.assertEqual(self.span(ht, f.vht_operation_ie(1, 42, 106)), ChannelSpan(36, 160, ((42, 80), (106, 80))))
        self.assertEqual(self.span(ht, f.vht_operation_ie(2, 50)), ChannelSpan(36, 160, ((50, 160),)))
        self.assertEqual(self.span(ht, f.vht_operation_ie(0, 0)), ChannelSpan(36, 40, ((38, 40),)))

    def test_six_ghz_widths(self) -> None:
        self.assertEqual(self.span(f.he_operation_ie((1, 0, 1, 0))), ChannelSpan(1, 20, ((1, 20),)))
        self.assertEqual(self.span(f.he_operation_ie((5, 1, 3, 0))), ChannelSpan(5, 40, ((3, 40),)))
        self.assertEqual(self.span(f.he_operation_ie((37, 2, 39, 0))), ChannelSpan(37, 80, ((39, 80),)))
        self.assertEqual(self.span(f.he_operation_ie((37, 3, 39, 47))), ChannelSpan(37, 160, ((47, 160),)))
        self.assertEqual(self.span(f.he_operation_ie((37, 3, 39, 71))), ChannelSpan(37, 160, ((39, 80), (71, 80))))
        self.assertIsNone(self.span(f.he_operation_ie((0, 0, 0, 0))))

    def test_six_ghz_information_takes_precedence(self) -> None:
        # 6GHz の BSS は DS Parameter を送らないが、送られても 6GHz の情報を優先する
        self.assertEqual(self.span(f.ds_ie(6), f.he_operation_ie((37, 2, 39, 0))), ChannelSpan(37, 80, ((39, 80),)))
        # 6GHz の情報がない HE Operation は、これまでどおり HT/VHT から求める
        self.assertEqual(self.span(f.ht_operation_ie(36, 1, True), f.he_operation_ie()), ChannelSpan(36, 40, ((38, 40),)))

    def test_covers(self) -> None:
        span = ChannelSpan(37, 80, ((39, 80),))
        self.assertEqual([ch for ch in range(25, 57, 4) if span.covers(ch)], [33, 37, 41, 45])
        split = ChannelSpan(37, 160, ((39, 80), (71, 80)))
        self.assertEqual([ch for ch in range(25, 89, 4) if split.covers(ch)], [33, 37, 41, 45, 65, 69, 73, 77])
        self.assertEqual([ch for ch in (32, 36, 40) if ChannelSpan(36, 20, ((36, 20),)).covers(ch)], [36])

    def test_no_primary_channel(self) -> None:
        self.assertIsNone(self.span(f.ssid_ie(b"example")))


if __name__ == "__main__":
    unittest.main()
