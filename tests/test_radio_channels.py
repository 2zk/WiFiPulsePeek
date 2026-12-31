import unittest

from tests.support import ScriptedRunner
from wpp.commands import CommandError, CommandResult
from wpp.radio.channels import (
    ChannelDiscoverer,
    ChannelError,
    ChannelSetter,
    band_of,
    bonded_center_channel,
    bonded_channels,
    center_frequency_mhz,
    parse_iw_phy_info,
)
from wpp.radio.models import Channel

IW_PHY_INFO = """\
Wiphy phy1
\twiphy index: 1
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (20.0 dBm)
\t\t\t* 2484.0 MHz [14] (disabled)
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (23.0 dBm)
\t\t\t* 5260.0 MHz [52] (23.0 dBm) (no IR, radar detection)
\t\t\t* 5500.0 MHz [100] (23.0 dBm) (DFS) (no IR)
\t\t\t* 5745.0 MHz [149] (disabled)
\tBand 4:
\t\tFrequencies:
\t\t\t* 5955.0 MHz [1] (23.0 dBm)
\t\t\t* 6415.0 MHz [93] (23.0 dBm)
\t\t\t* 6435.0 MHz [97] (disabled)
"""

SET_36 = ("iw", "dev", "wppmon0", "set", "freq", "5180")
INFO = ("iw", "dev", "wppmon0", "info")
CHANNEL_36 = Channel("5ghz", 36, 5180)


class ParseIwPhyInfoTest(unittest.TestCase):
    def test_parses_bands_and_restrictions(self) -> None:
        channels = parse_iw_phy_info(IW_PHY_INFO)
        self.assertEqual(
            [(c.band, c.channel, c.frequency_mhz) for c in channels],
            [("2ghz", 1, 2412), ("2ghz", 14, 2484), ("5ghz", 36, 5180), ("5ghz", 52, 5260),
             ("5ghz", 100, 5500), ("5ghz", 149, 5745), ("6ghz", 1, 5955), ("6ghz", 93, 6415),
             ("6ghz", 97, 6435)],
        )
        six = {c.channel: c for c in channels if c.band == "6ghz"}
        self.assertFalse(six[93].disabled or six[93].no_ir or six[93].dfs)
        self.assertTrue(six[97].disabled)
        by_number = {c.channel: c for c in channels if c.band == "5ghz"}
        self.assertFalse(by_number[36].dfs or by_number[36].no_ir or by_number[36].disabled)
        self.assertTrue(by_number[52].radar and by_number[52].dfs and by_number[52].no_ir)
        self.assertTrue(by_number[100].dfs and by_number[100].no_ir)
        self.assertFalse(by_number[100].radar)
        self.assertTrue(by_number[149].disabled)

    def test_band_boundaries(self) -> None:
        output = "* 5885.0 MHz [177]\n* 5915.0 MHz [183]\n* 5935.0 MHz [2]\n* 7115.0 MHz [233]\n* 7135.0 MHz [237]\n"
        self.assertEqual(
            [(c.band, c.channel) for c in parse_iw_phy_info(output)],
            [("5ghz", 177), ("6ghz", 2), ("6ghz", 233)],
        )
        self.assertIsNone(band_of(58320))

    def test_accepts_zero_decimals_and_rejects_fractional_frequencies(self) -> None:
        output = "* 2412 MHz [1]\n* 5180.00 MHz [36]\n* 2412.5 MHz [1]\n"
        self.assertEqual(
            [(c.channel, c.frequency_mhz) for c in parse_iw_phy_info(output)],
            [(1, 2412), (36, 5180)],
        )


class CenterFrequencyTest(unittest.TestCase):
    def test_six_ghz_channel_numbers(self) -> None:
        # 6GHz は 5950 + 5 × n MHz。2 だけは例外
        self.assertEqual(
            [center_frequency_mhz("6ghz", n) for n in (1, 2, 5, 37, 93, 233)],
            [5955, 5935, 5975, 6135, 6415, 7115],
        )
        # 帯域幅の中心チャンネル（CCFS）: 80MHz の 39、160MHz の 47
        self.assertEqual((center_frequency_mhz("6ghz", 39), center_frequency_mhz("6ghz", 47)), (6145, 6185))

    def test_matches_iw_phy_output(self) -> None:
        for channel in parse_iw_phy_info(IW_PHY_INFO):
            with self.subTest(band=channel.band, channel=channel.channel):
                self.assertEqual(center_frequency_mhz(channel.band, channel.channel), channel.frequency_mhz)

    def test_other_bands_and_errors(self) -> None:
        self.assertEqual(
            [center_frequency_mhz("2ghz", 1), center_frequency_mhz("2ghz", 14), center_frequency_mhz("5ghz", 42)],
            [2412, 2484, 5210],
        )
        with self.assertRaises(ValueError):
            center_frequency_mhz("60ghz", 1)
        with self.assertRaises(ValueError):
            center_frequency_mhz("6ghz", 0)


class BondedChannelTest(unittest.TestCase):
    def test_five_ghz_blocks(self) -> None:
        center = lambda channel, width: bonded_center_channel("5ghz", channel, width)
        self.assertEqual([center(ch, 80) for ch in (36, 40, 48, 52, 100, 116, 132, 149, 161)], [42, 42, 42, 58, 106, 122, 138, 155, 155])
        self.assertEqual([center(ch, 40) for ch in (36, 40, 44, 140, 149, 157)], [38, 38, 46, 142, 151, 159])
        self.assertEqual([center(ch, 160) for ch in (36, 64, 100, 128, 149)], [50, 50, 114, 114, 163])
        self.assertEqual(center(36, 20), 36)
        self.assertIsNone(center(34, 80))
        self.assertIsNone(center(36, 60))

    def test_six_ghz_blocks(self) -> None:
        center = lambda channel, width: bonded_center_channel("6ghz", channel, width)
        self.assertEqual([center(ch, 40) for ch in (1, 5, 9)], [3, 3, 11])
        self.assertEqual([center(ch, 80) for ch in (1, 13, 17, 37, 93)], [7, 7, 23, 39, 87])
        self.assertEqual([center(ch, 160) for ch in (1, 29, 33, 93)], [15, 15, 47, 79])
        self.assertIsNone(center(2, 40))

    def test_two_ghz_forty_only(self) -> None:
        center = lambda channel, width: bonded_center_channel("2ghz", channel, width)
        self.assertEqual([center(ch, 40) for ch in (1, 6, 9, 10, 13)], [3, 8, 11, 8, 11])
        self.assertIsNone(center(14, 40))
        self.assertIsNone(center(1, 80))

    def test_bonded_channels(self) -> None:
        self.assertEqual(bonded_channels(42, 80), [36, 40, 44, 48])
        self.assertEqual(bonded_channels(50, 160), [36, 40, 44, 48, 52, 56, 60, 64])
        self.assertEqual(bonded_channels(3, 40), [1, 5])
        self.assertEqual(bonded_channels(36, 20), [36])


class ChannelDiscovererTest(unittest.TestCase):
    def test_reads_the_phy(self) -> None:
        runner = ScriptedRunner({("iw", "phy", "phy1", "info"): CommandResult(IW_PHY_INFO)})
        self.assertEqual(len(ChannelDiscoverer(runner).discover("phy1")), 9)

    def test_failure_is_sanitized(self) -> None:
        command = ("iw", "phy", "phy1", "info")
        runner = ScriptedRunner({command: CommandError(command, "失敗", returncode=1, stderr="SSID private")})
        with self.assertRaises(ChannelError) as caught:
            ChannelDiscoverer(runner).discover("phy1")
        self.assertEqual(str(caught.exception), "利用できるチャンネルを取得できない")


class ChannelSetterTest(unittest.TestCase):
    def test_sets_and_verifies_without_route_commands(self) -> None:
        runner = ScriptedRunner({
            SET_36: CommandResult(""),
            INFO: CommandResult("Interface wppmon0\n\tchannel 36 (5180 MHz), width: 20 MHz (no HT), center1: 5180 MHz\n"),
        })
        ChannelSetter(runner).set_and_verify("wppmon0", CHANNEL_36)
        self.assertEqual(runner.calls, [SET_36, INFO])

    def test_sets_width_and_center(self) -> None:
        command = ("iw", "dev", "wppmon0", "set", "freq", "5180", "80", "5210")
        runner = ScriptedRunner({
            command: CommandResult(""),
            INFO: CommandResult("Interface wppmon0\n\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n"),
        })
        ChannelSetter(runner).set_and_verify("wppmon0", CHANNEL_36, 80, 5210)
        self.assertEqual(runner.calls, [command, INFO])

    def test_rejects_mismatching_width_readback(self) -> None:
        command = ("iw", "dev", "wppmon0", "set", "freq", "5180", "80", "5210")
        for output in (
            "\tchannel 36 (5180 MHz), width: 20 MHz (no HT), center1: 5180 MHz\n",
            "\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5290 MHz\n",
            "\tchannel 36 (5180 MHz)\n",
        ):
            with self.subTest(output=output):
                runner = ScriptedRunner({command: CommandResult(""), INFO: CommandResult(output)})
                with self.assertRaisesRegex(ChannelError, "幅を読み戻し"):
                    ChannelSetter(runner).set_and_verify("wppmon0", CHANNEL_36, 80, 5210)

    def test_rejects_mismatching_or_missing_readback(self) -> None:
        for output in ("\tchannel 40 (5200 MHz), width: 20 MHz\n", "Interface wppmon0\n\ttype monitor\n"):
            with self.subTest(output=output):
                runner = ScriptedRunner({SET_36: CommandResult(""), INFO: CommandResult(output)})
                with self.assertRaisesRegex(ChannelError, "読み戻し") as caught:
                    ChannelSetter(runner).set_and_verify("wppmon0", CHANNEL_36)
                self.assertFalse(caught.exception.unsupported)

    def test_explicit_driver_unsupported_is_classified(self) -> None:
        error = CommandError(SET_36, "失敗", returncode=161, stderr="command failed: Operation not supported (-95)")
        runner = ScriptedRunner({SET_36: error})
        with self.assertRaises(ChannelError) as caught:
            ChannelSetter(runner).set_and_verify("wppmon0", CHANNEL_36)
        self.assertTrue(caught.exception.unsupported)

    def test_temporary_errors_are_not_unsupported(self) -> None:
        busy = CommandError(SET_36, "失敗", returncode=240, stderr="command failed: Device or resource busy (-16)")
        readback_failure = CommandError(INFO, "失敗", returncode=237, stderr="No such device")
        scenarios = (
            {SET_36: busy},
            {SET_36: CommandResult(""), INFO: readback_failure},
        )
        for responses in scenarios:
            with self.subTest(responses=responses):
                with self.assertRaises(ChannelError) as caught:
                    ChannelSetter(ScriptedRunner(responses)).set_and_verify("wppmon0", CHANNEL_36)
                self.assertFalse(caught.exception.unsupported)


if __name__ == "__main__":
    unittest.main()
