import random
import unittest

from tests import frames as f
from wpp.decode import FcsStatus, decode_frame
from wpp.decode.frame import TYPE_CONTROL, TYPE_DATA, TYPE_MANAGEMENT

AP = f.mac(1)
STA = f.mac(2)
RADIO = [f.rate(6), f.channel(5180), f.signal(-60)]


class BeaconFrameTest(unittest.TestCase):
    def setUp(self) -> None:
        mpdu = f.beacon(AP, f.ssid_ie(b"example-net") + f.ds_ie(36) + f.bss_load_ie(3, 64))
        self.frame = decode_frame(f.capture(RADIO, mpdu))

    def test_header_and_beacon(self) -> None:
        frame = self.frame
        self.assertTrue(frame.header_valid)
        self.assertEqual((frame.frame_type, frame.subtype), (TYPE_MANAGEMENT, 8))
        self.assertEqual(frame.bssid, AP)
        self.assertEqual(frame.beacon.ssid, b"example-net")
        self.assertEqual(frame.beacon.ds_channel, 36)
        self.assertEqual(frame.beacon.bss_load.channel_utilization, 64)
        self.assertEqual((frame.signal_dbm, frame.frequency_mhz), (-60, 5180))
        self.assertEqual(frame.fcs, FcsStatus.GOOD)
        self.assertEqual(frame.phy.kind, "legacy")

    def test_lengths(self) -> None:
        mpdu_with_fcs = self.frame.mpdu_length
        self.assertEqual(self.frame.psdu_length, mpdu_with_fcs)
        no_fcs = decode_frame(f.capture(RADIO, f.ack(STA), fcs=False))
        self.assertEqual(no_fcs.psdu_length, no_fcs.mpdu_length + 4)

    def test_identifiers_are_not_in_repr(self) -> None:
        text = repr(self.frame)
        self.assertNotIn("example-net", text)
        self.assertNotIn(repr(AP), text)
        self.assertNotIn(AP.hex(), text)

    def test_probe_response_and_order_bit(self) -> None:
        probe = decode_frame(f.capture(RADIO, f.beacon(AP, f.ds_ie(11), subtype=5)))
        self.assertEqual(probe.beacon.ds_channel, 11)
        htc = decode_frame(f.capture(RADIO, f.beacon(AP, f.ds_ie(44), order=True)))
        self.assertEqual(htc.beacon.ds_channel, 44)


class FcsTest(unittest.TestCase):
    def test_corrupted_fcs_is_bad_but_fields_are_still_decoded(self) -> None:
        frame = decode_frame(f.capture(RADIO, f.beacon(AP, f.ds_ie(1)), corrupt=True))
        self.assertEqual(frame.fcs, FcsStatus.BAD)
        self.assertTrue(frame.header_valid)

    def test_without_fcs_uses_radiotap_flag(self) -> None:
        self.assertEqual(decode_frame(f.capture(RADIO, f.ack(STA), fcs=False)).fcs, FcsStatus.UNVERIFIED)
        self.assertEqual(decode_frame(f.capture(RADIO, f.ack(STA), fcs=False, bad_fcs_flag=True)).fcs, FcsStatus.BAD)


class DataFrameTest(unittest.TestCase):
    def test_bssid_position_follows_ds_bits(self) -> None:
        cases = {
            (False, False): (STA, f.mac(3), AP, AP),
            (True, False): (AP, STA, f.mac(3), AP),
            (False, True): (STA, AP, f.mac(3), AP),
            (True, True): (AP, STA, f.mac(3), None),
        }
        for (to_ds, from_ds), (a1, a2, a3, expected) in cases.items():
            with self.subTest(to_ds=to_ds, from_ds=from_ds):
                frame = decode_frame(f.capture(RADIO, f.data_frame(a1, a2, a3, to_ds=to_ds, from_ds=from_ds)))
                self.assertTrue(frame.header_valid)
                self.assertEqual(frame.bssid, expected)

    def test_flags_duration_and_qos(self) -> None:
        mpdu = f.data_frame(AP, STA, AP, to_ds=True, qos=True, retry=True, protected=True, duration=48)
        frame = decode_frame(f.capture([f.mcs(7), f.channel(2412)], mpdu))
        self.assertEqual((frame.frame_type, frame.subtype), (TYPE_DATA, 8))
        self.assertEqual((frame.retry, frame.protected, frame.duration_us), (True, True, 48))
        self.assertEqual(frame.phy.kind, "ht")

    def test_short_qos_header_is_invalid(self) -> None:
        mpdu = f.data_frame(AP, STA, AP, to_ds=True, qos=True, payload=b"")[:-1]
        self.assertFalse(decode_frame(f.capture(RADIO, mpdu)).header_valid)


class ControlFrameTest(unittest.TestCase):
    def test_ack_cts_rts(self) -> None:
        for mpdu, subtype in ((f.ack(STA), 13), (f.cts(STA), 12), (f.rts(AP, STA), 11)):
            with self.subTest(subtype=subtype):
                frame = decode_frame(f.capture([f.channel(5180)], mpdu))
                self.assertTrue(frame.header_valid)
                self.assertEqual((frame.frame_type, frame.subtype), (TYPE_CONTROL, subtype))
                self.assertIsNone(frame.bssid)
                self.assertIsNone(frame.signal_dbm)  # TXE のように control frame に signal がない場合

    def test_truncated_rts_is_invalid(self) -> None:
        self.assertFalse(decode_frame(f.capture(RADIO, f.rts(AP, STA)[:12])).header_valid)

    def test_aid_in_duration_field_is_not_a_duration(self) -> None:
        ps_poll = f.frame_control(1, 10) + bytes([0x01, 0xC0]) + AP + STA
        self.assertIsNone(decode_frame(f.capture(RADIO, ps_poll)).duration_us)


class BrokenFrameTest(unittest.TestCase):
    def test_broken_header_still_yields_signal(self) -> None:
        cases = {
            "version 1": f.frame_control(0, 8, version=1) + b"\x00" * 30,
            "type 3": f.frame_control(3, 0) + b"\x00" * 30,
            "too short": b"\x80\x00\x00",
        }
        for label, mpdu in cases.items():
            with self.subTest(case=label):
                frame = decode_frame(f.capture(RADIO, mpdu, corrupt=True))
                self.assertFalse(frame.header_valid)
                self.assertEqual(frame.signal_dbm, -60)
                self.assertEqual(frame.fcs, FcsStatus.BAD)

    def test_unparseable_radiotap(self) -> None:
        frame = decode_frame(b"\x01\x00\x08\x00\x00\x00\x00\x00")
        self.assertIsNone(frame.radiotap)
        self.assertFalse(frame.header_valid)
        self.assertEqual(frame.phy.kind, "unknown")
        self.assertIsNone(frame.signal_dbm)

    def test_random_and_mutated_input_never_raises(self) -> None:
        rng = random.Random(20261130)
        samples = [
            f.capture(RADIO, f.beacon(AP, f.ssid_ie(b"example") + f.ht_operation_ie(6) + f.bss_load_ie(1, 2))),
            f.capture([f.he(0x4020), f.channel(5500), f.signal(-70)], f.data_frame(AP, STA, AP, qos=True)),
            f.capture([f.channel(2412)], f.ack(STA)),
        ]
        for _ in range(3000):
            if rng.random() < 0.3:
                data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 80)))
            else:
                data = bytearray(rng.choice(samples))
                for _ in range(rng.randrange(1, 6)):
                    data[rng.randrange(len(data))] = rng.randrange(256)
                data = bytes(data[:rng.randrange(0, len(data) + 1)])
            decode_frame(data)


if __name__ == "__main__":
    unittest.main()
