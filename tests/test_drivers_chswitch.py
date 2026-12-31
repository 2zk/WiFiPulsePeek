"""drivers/scripts/summarize-chswitch.py（チャンネル切替の時間の集計）のテスト。"""

import importlib.util
import pathlib
import unittest

_PATH = pathlib.Path(__file__).resolve().parent.parent / "drivers" / "scripts" / "summarize-chswitch.py"
_spec = importlib.util.spec_from_file_location("summarize_chswitch", _PATH)
assert _spec is not None and _spec.loader is not None
chswitch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chswitch)

# function_graph（funcgraph-abstime、funcgraph-tail あり）の出力を模したもの
SAMPLE = """\
# tracer: function_graph
#
#     TIME        CPU  DURATION                  FUNCTION CALLS
#      |          |     |   |                     |   |   |   |
  100.000001 |   1)               |  /* rdev_set_monitor_channel: phy3, netdev:wppmon0(9), band: 0, control freq: 2412.000, width: 1, cf1: 2412.000, cf2: 0, punct: 0x0 */
  100.000010 |   1)               |  ieee80211_set_monitor_channel [mac80211]() {
  100.000020 |   1)               |    rtw8852c_rfk_channel [rtw89_8852c]() {
  100.010000 |   1) # 9876.543 us |      rtw8852c_iqk [rtw89_8852c]();
  100.040000 |   1) * 30012.00 us |      rtw89_btc_ntfy_preserve_bt_time();
  100.300000 |   1) @ 290000.0 us |    } /* rtw8852c_rfk_channel [rtw89_8852c] */
  100.480000 |   1) @ 480000.0 us |  } /* ieee80211_set_monitor_channel [mac80211] */
  101.000001 |   0)               |  /* rdev_set_monitor_channel: phy3, netdev:wppmon0(9), band: 1, control freq: 5180.000, width: 1, cf1: 5180.000, cf2: 0, punct: 0x0 */
  101.000002 |   0)               |  ieee80211_set_monitor_channel [mac80211]() {
  101.000003 |   0)               |    rtw89_ops_unassign_vif_chanctx [rtw89_core]() {
  101.005000 |   0) # 6000.000 us |      rtw8852c_iqk [rtw89_8852c]();
  101.006000 |   0) @ 200000.0 us |    } /* rtw89_ops_unassign_vif_chanctx [rtw89_core] */
  101.006001 |   0)               |    rtw89_ops_assign_vif_chanctx [rtw89_core]() {
  101.010000 |   0) # 7000.000 us |      rtw8852c_iqk();
  101.011000 |   0) @ 210000.0 us |    } /* rtw89_ops_assign_vif_chanctx */
  101.020000 |   0)   3.250 us    |    rtw89_fw_h2c_rf_ntfy_mcc [rtw89_core]();
  101.500000 |   0) @ 450000.0 us |  } /* ieee80211_set_monitor_channel */
  102.000001 |   0)               |  /* rdev_set_monitor_channel: phy3, netdev:wppmon0(9), band: 3, control freq: 5955.000, width: 1, cf1: 5955.000, cf2: 0, punct: 0x0 */
  102.010000 |   0) # 5000.000 us |    rtw8852c_iqk();
"""


class SummarizeChswitchTest(unittest.TestCase):
    def test_band_of(self) -> None:
        self.assertEqual(chswitch.band_of(2484), "2.4GHz")
        self.assertEqual(chswitch.band_of(5825), "5GHz")
        self.assertEqual(chswitch.band_of(5955), "6GHz")

    def test_parse_groups_durations_by_band(self) -> None:
        samples, order = chswitch.parse(SAMPLE.splitlines())
        self.assertEqual(samples["2.4GHz"]["rtw8852c_iqk"], [9.876543])
        self.assertEqual(samples["2.4GHz"]["rtw89_btc_ntfy_preserve_bt_time"], [30.012])
        self.assertEqual(samples["2.4GHz"]["rtw8852c_rfk_channel"], [290.0])
        self.assertEqual(samples["2.4GHz"]["ieee80211_set_monitor_channel"], [480.0])
        self.assertEqual(samples["5GHz"]["unassign:rtw8852c_iqk"], [6.0])
        self.assertEqual(samples["5GHz"]["assign:rtw8852c_iqk"], [7.0])
        self.assertEqual(samples["5GHz"]["rtw89_ops_unassign_vif_chanctx"], [200.0])
        self.assertEqual(samples["5GHz"]["rtw89_ops_assign_vif_chanctx"], [210.0])
        self.assertEqual(samples["5GHz"]["rtw89_fw_h2c_rf_ntfy_mcc"], [0.00325])
        self.assertEqual(samples["5GHz"]["ieee80211_set_monitor_channel"], [450.0])
        self.assertEqual(samples["6GHz"]["rtw8852c_iqk"], [5.0])
        self.assertEqual(order[0], "rtw8852c_iqk")

    def test_lines_before_first_event_are_ignored(self) -> None:
        lines = ["  1.0 |   0) # 5000.000 us |    rtw8852c_iqk();"]
        samples, _ = chswitch.parse(lines)
        self.assertEqual(dict(samples), {})

    def test_render_has_table_per_band(self) -> None:
        samples, order = chswitch.parse(SAMPLE.splitlines())
        text = chswitch.render(samples, order)
        self.assertIn("### 2.4GHz", text)
        self.assertIn("### 6GHz", text)
        self.assertIn("| `rtw8852c_iqk` | 1 | 9.88 | 9.88 | 9.88 |", text)


if __name__ == "__main__":
    unittest.main()
