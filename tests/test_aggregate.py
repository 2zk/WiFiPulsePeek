import json
import re
import unittest
from dataclasses import replace
from pathlib import Path

from tests import frames as f
from wpp.aggregate.bss import BssTable, channel_range_mhz
from wpp.aggregate.observation import (
    IFS_COLUMNS, IFS_UPPER_US, NHM_COLUMNS, NHM_EDGES_DBM, DwellAggregator, GroupAvailability, Observation, rssi_bin, snr_bin,
)
from wpp.availability import Availability
from wpp.capture.plan import CyclePlanner, Step
from wpp.capture.dwell import Dwell
from wpp.config import SamplingConfig
from wpp.decode import decode_frame
from wpp.decode.ies import ChannelSpan
from wpp.radio.channels import parse_iw_phy_info
from wpp.radio.survey import SurveyDetail, SurveySample

IW_PHY = """\
Wiphy phy1
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (20.0 dBm)
\t\t\t* 2422.0 MHz [3] (20.0 dBm)
\t\t\t* 2437.0 MHz [6] (20.0 dBm)
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (23.0 dBm)
\t\t\t* 5200.0 MHz [40] (23.0 dBm)
\t\t\t* 5220.0 MHz [44] (23.0 dBm)
\t\t\t* 5240.0 MHz [48] (23.0 dBm)
"""
START_MS = 1_767_225_600_000
AP1, AP2, AP3, STA = f.mac(1), f.mac(2), f.mac(3), f.mac(9)
PLANNER = CyclePlanner(parse_iw_phy_info(IW_PHY), SamplingConfig(width_mhz=80))


def step(band: str, index: int = 0) -> Step:
    return [s for s in PLANNER.steps() if s.unit.band == band][index]


def capture(frequency: int, mpdu: bytes, dbm: int | None = -60, **options) -> bytes:
    fields = [f.channel(frequency), f.rate(6)]
    if dbm is not None:
        fields.append(f.signal(dbm))
    return f.capture(fields, mpdu, **options)


def make_dwell(s: Step, frames: list[bytes], *, cycle: int = 0, started_ms: int = START_MS, drops: int = 0,
               survey: SurveySample | None = None) -> Dwell:
    return Dwell(
        step=s, cycle=cycle, started_ms=started_ms, dwell_ms=s.dwell_ms + 0.4, switch_ms=159.6, guard_ms=0,
        drops=drops, frames=tuple(decode_frame(data) for data in frames), discarded={}, survey=survey,
    )


def beacon(primary_ies: bytes, bssid: bytes = AP1, ssid: bytes = b"example-net", load: tuple[int, int] | None = None) -> bytes:
    ies = f.ssid_ie(ssid) + primary_ies
    if load is not None:
        ies += f.bss_load_ie(load[1], load[0])
    return f.beacon(bssid, ies)


class RssiBinTest(unittest.TestCase):
    def test_bins(self) -> None:
        self.assertEqual([rssi_bin(v) for v in (-120, -100, -96, -95, -61, -60, -26, -25, 0)], [0, 0, 0, 1, 7, 8, 14, 15, 15])


class CountsTest(unittest.TestCase):
    def test_rx_quality(self) -> None:
        # 改修版の rtw89 が radiotap で渡す SNR と EVM。FCS 不良も数え、その分を内数で持つ
        s = step("5ghz")
        frames = [
            capture(5180, beacon(f.ds_ie(36)), -50, tlvs=f.rx_quality_tlv(42, 150)),
            capture(5180, f.data_frame(STA, AP1, AP1, from_ds=True), -88, corrupt=True, tlvs=f.rx_quality_tlv(3, 50)),
            capture(5180, f.data_frame(STA, AP1, AP1, from_ds=True), -60, tlvs=f.rx_quality_tlv(49, 160)),
            capture(5180, f.ack(STA), -55),  # SNR なし（CCK や、PPDU 状態と対応しなかったフレーム）
        ]
        obs = DwellAggregator().observe(make_dwell(s, frames))
        self.assertEqual((obs.snr_count, obs.snr_sum), (3, 94))
        self.assertEqual([obs.snr_hist[snr_bin(v)] for v in (42, 3, 49)], [1, 1, 1])
        self.assertEqual((snr_bin(49), snr_bin(70), snr_bin(0)), (9, 9, 0))
        self.assertEqual((obs.snr_bad_count, obs.snr_bad_sum, obs.snr_bad_hist[0]), (1, 3, 1))
        self.assertEqual(sum(obs.snr_bad_hist), obs.snr_bad_count)
        self.assertEqual((obs.evm_count, obs.evm_sum), (3, 360))
        self.assertEqual(obs.rssi_count, 4)
        self.assertEqual(obs.to_dict()["snr_hist"], list(obs.snr_hist))

    def test_counts_are_consistent(self) -> None:
        s = step("2ghz")
        frames = [
            capture(2412, beacon(f.ds_ie(1)), -50),
            capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True, qos=True, retry=True), -70),
            capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True), -55, corrupt=True),  # Bad FCS
            capture(2412, f.ack(STA), None),  # 信号強度なし
            capture(2412, b"\x08\x00"),  # ヘッダが短い
            b"\x00\x01",  # radiotap を解析できない
        ]
        obs = DwellAggregator().observe(make_dwell(s, frames))
        self.assertEqual((obs.frames_mgmt, obs.frames_ctrl, obs.frames_data), (1, 1, 1))
        self.assertEqual((obs.fcs_good, obs.fcs_bad, obs.fcs_unverified), (4, 1, 0))
        self.assertEqual((obs.header_invalid, obs.undecodable), (1, 1))
        self.assertEqual((obs.retry_count, obs.retry_eligible), (1, 2))
        # 解析できた 5 件 = FCS の 3 区分の合計。MAC 系はそこから Bad FCS とヘッダ不正を除いたもの
        self.assertEqual(obs.fcs_good + obs.fcs_bad + obs.fcs_unverified, 5)
        self.assertEqual(obs.frames_mgmt + obs.frames_ctrl + obs.frames_data, 5 - obs.fcs_bad - obs.header_invalid)
        # 信号強度は Bad FCS も含める
        self.assertEqual((obs.rssi_count, obs.rssi_sum, obs.rssi_min, obs.rssi_max), (4, -235, -70, -50))
        self.assertEqual(sum(obs.rssi_hist), obs.rssi_count)
        self.assertEqual(obs.rssi_hist[rssi_bin(-55)], 1)
        # そのうち FCS 不良の分（内数）
        self.assertEqual((obs.rssi_bad_count, obs.rssi_bad_sum), (1, -55))
        self.assertEqual(obs.rssi_bad_hist[rssi_bin(-55)], 1)
        self.assertEqual(sum(obs.rssi_bad_hist), obs.rssi_bad_count)
        self.assertGreater(obs.bytes_total, 0)
        self.assertEqual((obs.dwell_ms, obs.switch_ms, obs.channels), (1000, 160, (1,)))
        # rate 6Mbps の付いた 5 件は推定でき、radiotap を解析できない1件は除く
        self.assertEqual(obs.airtime_rated_frames, 5)
        self.assertGreater(obs.airtime_est_us, 0)
        self.assertEqual(obs.availability["airtime"].state, Availability.SUPPORTED)

    def test_zero_and_null_are_distinguished(self) -> None:
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), []))
        self.assertEqual((obs.frames_mgmt, obs.fcs_good, obs.rssi_count), (0, 0, 0))
        self.assertIsNone(obs.rssi_min)
        self.assertIsNone(obs.survey_busy_ms)
        availability = {k: (v.state, v.reason) for k, v in obs.availability.items()}
        self.assertEqual(availability["frames"], (Availability.SUPPORTED, None))
        self.assertEqual(availability["rssi"], (Availability.UNAVAILABLE, "no_frames"))
        self.assertEqual(availability["retry"], (Availability.UNAVAILABLE, "no_frames"))
        self.assertEqual(availability["survey"], (Availability.UNSUPPORTED, "driver_no_survey"))
        self.assertEqual(availability["airtime"], (Availability.UNAVAILABLE, "no_frames"))
        self.assertEqual((obs.airtime_est_us, obs.airtime_rated_frames, obs.nav_us), (0, 0, 0))
        self.assertEqual(availability["bss_load"], (Availability.UNAVAILABLE, "no_reports"))
        self.assertEqual(availability["bss"], (Availability.SUPPORTED, None))  # 受信したので、BSS 0 は実測の 0
        self.assertEqual(obs.bss[0].bss_primary, 0)

    def test_signal_missing_and_drops(self) -> None:
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [capture(2412, f.ack(STA), None)], drops=3))
        self.assertEqual(obs.availability["rssi"].state, Availability.UNSUPPORTED)
        self.assertEqual(obs.availability["rssi"].reason, "no_signal_field")
        self.assertEqual(obs.availability["frames"].reason, "capture_drops")
        self.assertEqual(obs.drops, 3)

    def test_signal_missing_only_on_bad_fcs_is_not_unsupported(self) -> None:
        bad = capture(2412, f.ack(STA), None, corrupt=True)
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [bad, bad]))
        self.assertEqual((obs.fcs_bad, obs.rssi_count, obs.rssi_bad_count), (2, 0, 0))
        self.assertEqual(obs.availability["rssi"], GroupAvailability(Availability.UNAVAILABLE, "bad_fcs_only"))
        mixed = DwellAggregator().observe(make_dwell(step("2ghz"), [bad, capture(2412, f.ack(STA), None)]))
        self.assertEqual(mixed.availability["rssi"], GroupAvailability(Availability.UNSUPPORTED, "no_signal_field"))

    def test_survey(self) -> None:
        survey = SurveySample(2412, 1800, 900, 450, 0, -92)
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=survey))
        self.assertEqual((obs.survey_active_ms, obs.survey_busy_ms, obs.survey_rx_ms, obs.survey_tx_ms), (1800, 900, 450, 0))
        self.assertEqual((obs.noise_sum, obs.noise_count), (-92, 1))
        self.assertEqual(obs.availability["survey"].state, Availability.SUPPORTED)
        no_noise = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=SurveySample(2412, 1800, 900)))
        self.assertEqual((no_noise.noise_sum, no_noise.noise_count), (0, 0))

    def test_survey_detail(self) -> None:
        # busy の内訳は us のまま入れる（5GHz の誤検出は 1 dwell で 1ms に満たないことが多い）
        detail = SurveyDetail(5180, 400_000, 0, 18_724, 0, 432, 0, (8, 32, 128, 512), (0, 0, 0, 0), 0)
        obs = DwellAggregator().observe(make_dwell(step("5ghz"), [], survey=SurveySample(5180, 400, 19, 18, 0,
                                                                                         detail=detail)))
        self.assertEqual((obs.survey_detail_active_us, obs.survey_rx_cck_us, obs.survey_rx_ofdm_us,
                          obs.survey_fa_cck_us, obs.survey_fa_ofdm_us, obs.survey_edcca_us),
                         (400_000, 0, 18_724, 0, 432, 0))
        # 空き時間の総数を返さない版の driverでは、空き時間は NULL
        self.assertEqual({getattr(obs, name) for name in IFS_COLUMNS}, {None})
        # survey はあるが内訳がない（内訳を返さない版の driver）。survey は supported のまま、内訳は 6 つとも NULL
        plain = DwellAggregator().observe(make_dwell(step("5ghz"), [], survey=SurveySample(5180, 400, 19, 18, 0)))
        self.assertEqual(plain.survey_active_ms, 400)
        self.assertEqual(plain.availability["survey"].state, Availability.SUPPORTED)
        self.assertEqual({plain.survey_detail_active_us, plain.survey_rx_cck_us, plain.survey_rx_ofdm_us,
                          plain.survey_fa_cck_us, plain.survey_fa_ofdm_us, plain.survey_edcca_us}, {None})

    def test_survey_ifs(self) -> None:
        # 空き時間の長さの分布。区間ごとの回数と総数を、測れた時間と一緒に入れる
        detail = SurveyDetail(2412, 800_000, 0, 0, 0, 0, 0, IFS_UPPER_US, (0, 9_126, 875, 131), 0, 10_162)
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=SurveySample(2412, 800, 500, 300, 0,
                                                                                         detail=detail)))
        self.assertEqual([getattr(obs, name) for name in IFS_COLUMNS], [800_000, 0, 9_126, 875, 131, 10_162])
        # 区間が違えば回数の意味が違うので、入れない
        moved = replace(detail, ifs_upper_us=(64, 256, 1024, 4096))
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=SurveySample(2412, 800, 500, 300, 0,
                                                                                         detail=moved)))
        self.assertEqual({getattr(obs, name) for name in IFS_COLUMNS}, {None})
        self.assertEqual(obs.survey_detail_active_us, 800_000)  # busy の内訳は入れる

    def test_survey_nhm(self) -> None:
        # 空き時間の電波の強さの分布。測れた時間と区間ごとの数を入れ、driver の最後の区間（回避策）は除く
        detail = SurveyDetail(2412, 800_000, 0, 0, 0, 0, 0, IFS_UPPER_US, (0, 0, 0, 0), 0, 0, nhm_count=tuple(range(12)))
        sample = SurveySample(2412, 800, 500, 300, 0, detail=detail)
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=sample))
        self.assertEqual(obs.survey_nhm, (800_000, *range(11)))
        self.assertEqual(len(obs.survey_nhm), len(NHM_COLUMNS))
        self.assertEqual((obs.survey_nhm_62_active_us, obs.survey_nhm_62_count), (None, None))
        json.dumps(obs.to_dict())
        # −62 dBm 以上の数を返す版の driver。0 と、返さないこと（NULL）を分ける
        for count in (7, 0):
            over = replace(sample, detail=replace(detail, nhm_over_62=count))
            obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=over))
            self.assertEqual((obs.survey_nhm_62_active_us, obs.survey_nhm_62_count), (800_000, count))
        # 分布がなければ NULL。busy の内訳は入れる
        without = replace(sample, detail=replace(detail, nhm_count=None))
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), [], survey=without))
        self.assertEqual((set(obs.survey_nhm), obs.survey_detail_active_us), ({None}, 800_000))
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), []))
        self.assertEqual((set(obs.survey_nhm), len(obs.survey_nhm)), ({None}, len(NHM_COLUMNS)))

    def test_nhm_edges_match_driver(self) -> None:
        # driver は区切りを出力しないので、driver の表とずれていないことをソースで確かめる
        source = (Path(__file__).parent.parent / "drivers" / "rtw89" / "phy.c").read_text(encoding="utf-8")
        def table(name: str) -> tuple[int, ...]:
            match = re.search(name + r"\[RTW89_NHM_TH_NUM\] = \{(.*?)\};", source, re.DOTALL)
            assert match is not None
            return tuple(int(value) for value in re.findall(r"RTW89_MON_NHM_TH\((-\d+)\)", match[1]))

        self.assertEqual(table("rtw89_mon_nhm_th"), NHM_EDGES_DBM)
        # 2.4GHz の表は、最初の区切りの代わりに −62 dBm で区切る。driver が今の区間に直せるのは、この並びのときだけ
        self.assertEqual(table("rtw89_mon_nhm_th_2ghz"), (*NHM_EDGES_DBM[1:], -62))

    def test_output_has_no_identifiers(self) -> None:
        frames = [
            capture(2412, beacon(f.ds_ie(1), ssid=b"example-private", load=(128, 5))),
            capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True)),
        ]
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), frames))
        text = json.dumps(obs.to_dict(), ensure_ascii=False)
        for secret in ("example-private", "00:00:5e", "00005e", AP1.hex(), STA.hex()):
            self.assertNotIn(secret, text)
        self.assertNotIn("example-private", repr(obs))
        self.assertIsInstance(Observation, type)


class BssTest(unittest.TestCase):
    def test_two_ghz_primary_overlap_and_attribution(self) -> None:
        frames = [
            capture(2412, beacon(f.ds_ie(1), AP1, b"net-a", load=(64, 3))),
            capture(2412, beacon(f.ds_ie(1), AP1, b"net-a", load=(96, 4))),  # 同じ BSS の2つ目は最後の値を使う
            capture(2412, beacon(f.ds_ie(3), AP2, b"net-b")),  # 隣のチャンネルの BSS（主チャンネル 3）
            capture(2412, beacon(f.ds_ie(1), AP3, b"")),  # hidden
            capture(2412, f.data_frame(STA, AP2, AP2, from_ds=True)),  # 主チャンネル 3 の BSS のデータ
            capture(2412, f.data_frame(STA, AP1, AP1, from_ds=True)),
        ]
        obs = DwellAggregator().observe(make_dwell(step("2ghz"), frames))
        ch1 = obs.bss[0]
        self.assertEqual((ch1.channel, ch1.bss_primary, ch1.bss_overlap), (1, 2, 1))
        self.assertEqual((ch1.ssid_count, ch1.hidden_count, ch1.bss_seen), (1, 1, 2))
        self.assertEqual((ch1.bssload_reports, ch1.cu_sum, ch1.cu_max, ch1.sta_sum, ch1.sta_max), (1, 96, 96, 4, 4))
        self.assertEqual(obs.frames_other_primary, 2)  # 主チャンネル 3 の BSS の beacon とデータ
        self.assertEqual(obs.availability["bss_load"].state, Availability.SUPPORTED)

    def test_wide_reception_is_attributed_to_the_primary(self) -> None:
        aggregator = DwellAggregator()
        ap1 = beacon(f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42), AP1)  # 36 が主、80MHz
        ap2 = beacon(f.ds_ie(44), AP2)  # 44 が主、20MHz
        frames = [[capture(5180, ap1)], [], [capture(5220, ap2)], []]
        results = [aggregator.observe(make_dwell(step("5ghz", index), frames[index], started_ms=START_MS + index * 700))
                   for index in range(4)]  # 1巡の中で、まとまりの4つの主チャンネルを続けて受信する
        self.assertEqual([r.channel for r in results], [36, 40, 44, 48])
        # BSS の量は主チャンネルの分だけ。36 の 80MHz の BSS は、40、44、48 にかぶって見える
        self.assertEqual([[(b.channel, b.bss_primary, b.bss_overlap) for b in r.bss] for r in results],
                         [[(36, 1, 0)], [(40, 0, 1)], [(44, 1, 1)], [(48, 0, 1)]])
        self.assertTrue(all(r.availability["bss"].state is Availability.SUPPORTED for r in results))
        last = results[3]
        self.assertEqual((last.width_mhz, last.center_frequency_mhz, last.channels), (80, 5210, (36, 40, 44, 48)))

    def test_ttl_and_capacity(self) -> None:
        table = BssTable(ttl_ms=1000, max_entries=2)
        span = ChannelSpan(36, 20, ((36, 20),))
        table.update(AP1, "5ghz", span, b"a", False, 0)
        table.update(AP2, "5ghz", span, b"b", False, 10)
        table.update(AP3, "5ghz", span, b"c", False, 20)  # 最大件数を超えたので AP1 が消える
        self.assertEqual(len(table), 2)
        self.assertIsNone(table.primary_of(AP1, "5ghz", 20))
        self.assertEqual(table.primary_of(AP2, "5ghz", 20), 36)
        self.assertIsNone(table.primary_of(AP2, "6ghz", 20))  # 帯域が違えば別物
        self.assertEqual(table.summary("5ghz", 36, 1010).primary, 2)  # TTL ちょうどまでは残る
        self.assertEqual(table.summary("5ghz", 36, 1011).primary, 1)  # AP2 は期限切れ、AP3 は残る
        table.expire(1021)
        self.assertEqual(len(table), 0)

    def test_invalid_span_is_ignored(self) -> None:
        table = BssTable()
        table.update(AP1, "5ghz", ChannelSpan(0, 20, ((0, 20),)), None, True, 0)
        self.assertEqual(len(table), 0)

    def test_frequency_overlap(self) -> None:
        self.assertEqual(channel_range_mhz("2ghz", 1), (2402, 2422))
        table = BssTable()
        table.update(AP1, "2ghz", ChannelSpan(6, 20, ((6, 20),)), b"a", False, 0)
        overlaps = {ch: table.summary("2ghz", ch, 0).overlap for ch in (1, 2, 3, 9, 10, 11)}
        # 6（2427〜2447MHz）とかぶるのは 3〜9（中心が 20MHz 未満の差）
        self.assertEqual(overlaps, {1: 0, 2: 0, 3: 1, 9: 1, 10: 0, 11: 0})


if __name__ == "__main__":
    unittest.main()
