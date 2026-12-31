"""dwell 単位の集計（docs/design.md「指標と根拠の段階」「識別子とプライバシー」）。

1 dwell（Dwell）から、足し合わせられる量だけの Observation を作る。比率や平均は読み出すときに計算する。

- 広帯域のまとまりで受信したときも、観測は主チャンネル（20MHz）のものとする。survey の busy も beacon も
  主チャンネルの値になり、広帯域のデータフレームはどの主チャンネルでも受信できるため。
  BSS の量は、主チャンネルについて BSS の一時表から出す。
- 指標グループごとに availability と理由コードを付け、0（受信がなかった）と None（取得できなかった）を分ける。
- 出力には識別子（MAC、SSID、BSSID）を入れない。BSSID と SSID は BssTable の中だけで使う。
"""

from dataclasses import asdict, dataclass, field

from wpp.aggregate.airtime import estimate_airtime
from wpp.aggregate.bss import BssTable
from wpp.availability import Availability
from wpp.capture.dwell import Dwell
from wpp.decode import DecodedFrame, FcsStatus
from wpp.decode.frame import SUBTYPE_BEACON, SUBTYPE_PROBE_RESPONSE, TYPE_CONTROL, TYPE_DATA, TYPE_MANAGEMENT
from wpp.radio.survey import SurveyDetail

RSSI_BIN_COUNT = 16
RSSI_BIN_FLOOR_DBM = -100  # bin 0 は -100 dBm 未満も含む。bin i は [-100 + 5i, -95 + 5i)。bin 15 は -25 dBm 以上も含む
RSSI_BIN_WIDTH_DB = 5
PRIMARY_CHANNELS_2G = range(1, 15)
SNR_BIN_COUNT = 10  # bin i は [5i, 5i + 5) dB。bin 9 は 45 dB 以上も含む
SNR_BIN_WIDTH_DB = 5


def rssi_bin(dbm: int) -> int:
    return min(max((dbm - RSSI_BIN_FLOOR_DBM) // RSSI_BIN_WIDTH_DB, 0), RSSI_BIN_COUNT - 1)


def snr_bin(db: int) -> int:
    return min(max(db // SNR_BIN_WIDTH_DB, 0), SNR_BIN_COUNT - 1)


@dataclass(frozen=True)
class GroupAvailability:
    state: Availability
    reason: str | None = None


@dataclass(frozen=True)
class ChannelBss:
    """20MHz のチャンネルの BSS の量。

    visited は、そのチャンネルを主チャンネルとして受信したか。今は受信したチャンネルについてだけ作るので、いつも True。
    古い版の 80MHz の記録には False の行（値は None）があり、DB の列はそのために残している。
    """

    channel: int
    visited: bool
    bss_primary: int | None
    bss_overlap: int | None
    ssid_count: int | None
    hidden_count: int | None
    bss_seen: int  # この dwell で beacon を受信した、この 20MHz が主チャンネルの BSS の数
    bssload_reports: int
    cu_sum: int
    cu_max: int | None
    sta_sum: int
    sta_max: int | None


@dataclass(frozen=True)
class Observation:
    # 識別
    started_ms: int
    cycle: int
    band: str
    channel: int  # 主チャンネル
    frequency_mhz: int
    width_mhz: int
    center_frequency_mhz: int
    channels: tuple[int, ...]  # 受信した範囲の 20MHz のチャンネル
    # coverage
    dwell_ms: int
    guard_ms: int
    switch_ms: int
    drops: int
    # frames（FCS が不良でなく、ヘッダを解析できたもの）
    frames_mgmt: int
    frames_ctrl: int
    frames_data: int
    frames_other_primary: int  # 主チャンネルが受信した範囲の外にある BSS のフレーム（2.4GHz の隣のチャンネルなど）
    bytes_total: int  # radiotap を解析できたフレームの 802.11 の長さの合計（FCS 不良を含む）
    undecodable: int  # radiotap を解析できなかったフレーム
    # retry
    retry_count: int
    retry_eligible: int  # management と data
    # fcs
    fcs_good: int
    fcs_bad: int
    fcs_unverified: int
    header_invalid: int
    # rssi（FCS 不良を含め、信号強度の付くすべてのフレーム）
    rssi_hist: tuple[int, ...]
    rssi_count: int
    rssi_sum: int
    rssi_min: int | None
    rssi_max: int | None
    # rssi のうち FCS 不良のフレームの分（内数）
    rssi_bad_hist: tuple[int, ...]
    rssi_bad_count: int
    rssi_bad_sum: int
    # 受信の品質（改修版の rtw89 が radiotap で渡す SNR と EVM）。snr_bad_* は FCS 不良のフレームの分（内数）。
    # evm_sum は EVM の最小の合計（0.25dB 単位）
    snr_hist: tuple[int, ...]
    snr_count: int
    snr_sum: int
    snr_bad_hist: tuple[int, ...]
    snr_bad_count: int
    snr_bad_sum: int
    evm_count: int
    evm_sum: int
    # airtime（推定。FCS 不良を含め、レート情報から求められたフレームの PPDU の所要時間の合計）
    airtime_est_us: int
    airtime_rated_frames: int
    nav_us: int  # 制御フレームの Duration の合計
    # bss と bss_load（主チャンネルの分だけ。どの 20MHz も毎巡主チャンネルになる）
    bss: tuple[ChannelBss, ...]
    # survey（対応する driver だけ）
    survey_active_ms: int | None
    survey_busy_ms: int | None
    survey_rx_ms: int | None
    survey_tx_ms: int | None
    # survey の busy の内訳（改修版の rtw89 の monitor_survey。読めた dwell だけ）。5GHz の誤検出は 1 dwell で
    # 1ms に満たないことが多いので、ms に丸めずに us で持つ
    survey_detail_active_us: int | None
    survey_rx_cck_us: int | None
    survey_rx_ofdm_us: int | None
    survey_fa_cck_us: int | None
    survey_fa_ofdm_us: int | None
    survey_edcca_us: int | None
    # 空き時間（IFS）の長さの分布（改修版の rtw89 の monitor_survey）。survey_ifs_b0〜b3 は区間ごとの回数
    # （IFS_UPPER_US の上端まで）、survey_ifs_total は区間によらない総数（最後の区間より長いものも含む）。
    # survey_ifs_active_us は測れた時間。総数を返す版の driver で、区間が IFS_UPPER_US のときだけ値を入れる
    survey_ifs_active_us: int | None
    survey_ifs_b0: int | None
    survey_ifs_b1: int | None
    survey_ifs_b2: int | None
    survey_ifs_b3: int | None
    survey_ifs_total: int | None
    # 空き時間の電波の強さの分布（改修版の rtw89 の monitor_survey）。NHM_COLUMNS の順で、最初は測れた時間（us）、
    # 残りは NHM_EDGES_DBM で区切った区間ごとの数（1 つが NHM_COUNT_US）。分布がなければ、すべて None
    survey_nhm: tuple[int | None, ...]
    # そのうち −62 dBm 以上だった数と、それを測れた時間（us）。2.4GHz だけ
    survey_nhm_62_active_us: int | None
    survey_nhm_62_count: int | None
    noise_sum: int
    noise_count: int
    availability: dict[str, GroupAvailability] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["channels"] = list(self.channels)
        data["rssi_hist"] = list(self.rssi_hist)
        data["rssi_bad_hist"] = list(self.rssi_bad_hist)
        data["snr_hist"] = list(self.snr_hist)
        data["snr_bad_hist"] = list(self.snr_bad_hist)
        data["survey_nhm"] = list(self.survey_nhm)
        data["availability"] = {
            group: {"state": value.state.value, "reason": value.reason} for group, value in self.availability.items()
        }
        return data


# 空き時間（IFS）の区間の上端（us）。改修版の rtw89 の今の区間（drivers/README.md）。区間が変わったら、
# 回数の意味が変わるので残さない
IFS_UPPER_US = (8, 32, 128, 512)
IFS_COLUMNS = ("survey_ifs_active_us", "survey_ifs_b0", "survey_ifs_b1", "survey_ifs_b2", "survey_ifs_b3",
               "survey_ifs_total")


def _ifs_columns(detail: SurveyDetail | None) -> dict[str, int | None]:
    """空き時間の列。総数を返さない版の driver（8852C の回数が常に 0 だった版）や区間の違うときは、すべて None。"""
    if detail is None or detail.ifs_total is None or detail.ifs_upper_us != IFS_UPPER_US:
        return dict.fromkeys(IFS_COLUMNS)
    return dict(zip(IFS_COLUMNS, (detail.active_us, *detail.ifs_count, detail.ifs_total), strict=True))


# 空き時間の電波の強さ（NHM）の区切り（dBm）。改修版の rtw89 の rtw89_mon_nhm_th（drivers/README.md）と同じで、最初の
# 区間は −106 dBm 未満、最後の区間は −75 dBm 以上。driver は 2.4GHz では別の表（−62 dBm でも区切る）で測るが、この
# 区間に直して出力する。driver は区切りを出力しないので、表を変えるときは、版の違う driver の数が混ざらない
# よう、見分ける方法もあわせて決める
NHM_EDGES_DBM = (-106, -103, -100, -97, -94, -91, -88, -85, -81, -75)
NHM_COUNT_US = 4  # 1 つの数が表す時間。driver の 100ms の窓では、いつも 4us の単位になる
NHM_BIN_COLUMNS = tuple(f"survey_nhm_b{index:02d}" for index in range(len(NHM_EDGES_DBM) + 1))
NHM_COLUMNS = ("survey_nhm_active_us", *NHM_BIN_COLUMNS)
NHM_62_COLUMNS = ("survey_nhm_62_active_us", "survey_nhm_62_count")


def _nhm_values(detail: SurveyDetail | None) -> tuple[int | None, ...]:
    """NHM_COLUMNS の値。driver の最後の区間（−1 dBm 以上。回避策の区間で、雑音ではない）は除く。"""
    if detail is None or detail.nhm_count is None:
        return (None,) * len(NHM_COLUMNS)
    return (detail.active_us, *detail.nhm_count[:len(NHM_BIN_COLUMNS)])


class DwellAggregator:
    def __init__(self, table: BssTable | None = None) -> None:
        self.table = table if table is not None else BssTable()

    def observe(self, dwell: Dwell) -> Observation:
        step = dwell.step
        band = step.unit.band
        channels = step.channels
        ended_ms = dwell.started_ms + round(dwell.dwell_ms)
        self.table.expire(ended_ms)

        # 先に beacon で BSS の表を更新し、そのあとでデータフレームの帰属に使う
        primary = step.channel.channel
        seen: set[bytes] = set()
        loads: dict[bytes, tuple[int, int]] = {}
        for frame in dwell.frames:
            self._learn(frame, band, primary, ended_ms, seen, loads)

        counts = _Counts()
        for frame in dwell.frames:
            counts.add(frame, self.table, band, channels, ended_ms)

        bss = (self._channel_bss(band, primary, ended_ms, seen, loads),)
        airtime = estimate_airtime(dwell.frames, band)
        survey = dwell.survey
        detail = survey.detail if survey else None
        return Observation(
            started_ms=dwell.started_ms,
            cycle=dwell.cycle,
            band=band,
            channel=primary,
            frequency_mhz=step.channel.frequency_mhz,
            width_mhz=step.width_mhz,
            center_frequency_mhz=step.center_mhz,
            channels=channels,
            dwell_ms=round(dwell.dwell_ms),
            guard_ms=dwell.guard_ms,
            switch_ms=round(dwell.switch_ms),
            drops=dwell.drops,
            frames_mgmt=counts.mgmt,
            frames_ctrl=counts.ctrl,
            frames_data=counts.data,
            frames_other_primary=counts.other_primary,
            bytes_total=counts.bytes_total,
            undecodable=counts.undecodable,
            retry_count=counts.retry,
            retry_eligible=counts.retry_eligible,
            fcs_good=counts.fcs[FcsStatus.GOOD],
            fcs_bad=counts.fcs[FcsStatus.BAD],
            fcs_unverified=counts.fcs[FcsStatus.UNVERIFIED],
            header_invalid=counts.header_invalid,
            rssi_hist=tuple(counts.rssi_hist),
            rssi_count=counts.rssi_count,
            rssi_sum=counts.rssi_sum,
            rssi_min=counts.rssi_min,
            rssi_max=counts.rssi_max,
            rssi_bad_hist=tuple(counts.rssi_bad_hist),
            rssi_bad_count=counts.rssi_bad_count,
            rssi_bad_sum=counts.rssi_bad_sum,
            snr_hist=tuple(counts.snr_hist),
            snr_count=counts.snr_count,
            snr_sum=counts.snr_sum,
            snr_bad_hist=tuple(counts.snr_bad_hist),
            snr_bad_count=counts.snr_bad_count,
            snr_bad_sum=counts.snr_bad_sum,
            evm_count=counts.evm_count,
            evm_sum=counts.evm_sum,
            airtime_est_us=airtime.airtime_us,
            airtime_rated_frames=airtime.rated_frames,
            nav_us=airtime.nav_us,
            bss=bss,
            survey_active_ms=survey.active_ms if survey else None,
            survey_busy_ms=survey.busy_ms if survey else None,
            survey_rx_ms=survey.rx_ms if survey else None,
            survey_tx_ms=survey.tx_ms if survey else None,
            survey_detail_active_us=detail.active_us if detail else None,
            survey_rx_cck_us=detail.rx_cck_us if detail else None,
            survey_rx_ofdm_us=detail.rx_ofdm_us if detail else None,
            survey_fa_cck_us=detail.fa_cck_us if detail else None,
            survey_fa_ofdm_us=detail.fa_ofdm_us if detail else None,
            survey_edcca_us=detail.edcca_us if detail else None,
            **_ifs_columns(detail),
            survey_nhm=_nhm_values(detail),
            survey_nhm_62_active_us=detail.active_us if detail and detail.nhm_over_62 is not None else None,
            survey_nhm_62_count=detail.nhm_over_62 if detail else None,
            noise_sum=survey.noise_dbm if survey and survey.noise_dbm is not None else 0,
            noise_count=1 if survey and survey.noise_dbm is not None else 0,
            availability=_availability(dwell, counts, bss, airtime.rated_frames),
        )

    def _learn(
        self,
        frame: DecodedFrame,
        band: str,
        primary: int,
        now_ms: int,
        seen: set[bytes],
        loads: dict[bytes, tuple[int, int]],
    ) -> None:
        beacon = frame.beacon
        if (
            beacon is None or frame.bssid is None or not frame.header_valid or frame.fcs is FcsStatus.BAD
            or frame.frame_type != TYPE_MANAGEMENT or frame.subtype not in (SUBTYPE_BEACON, SUBTYPE_PROBE_RESPONSE)
        ):
            return
        span = beacon.channel_span()
        if span is None or (band == "2ghz" and span.primary_channel not in PRIMARY_CHANNELS_2G):
            return
        self.table.update(frame.bssid, band, span, beacon.ssid, beacon.hidden, now_ms)
        if span.primary_channel == primary and frame.subtype == SUBTYPE_BEACON:
            seen.add(frame.bssid)
            if beacon.bss_load is not None:
                # BSS Load は AP が自分の主チャンネルについて測った値。1 dwell では BSS ごとに最後の値を使う
                loads[frame.bssid] = (beacon.bss_load.channel_utilization, beacon.bss_load.station_count)

    def _channel_bss(
        self, band: str, channel: int, now_ms: int, seen: set[bytes], loads: dict[bytes, tuple[int, int]],
    ) -> ChannelBss:
        summary = self.table.summary(band, channel, now_ms)
        utilizations = [value[0] for value in loads.values()]
        stations = [value[1] for value in loads.values()]
        return ChannelBss(
            channel=channel,
            visited=True,
            bss_primary=summary.primary,
            bss_overlap=summary.overlap,
            ssid_count=summary.ssid_count,
            hidden_count=summary.hidden_count,
            bss_seen=len(seen),
            bssload_reports=len(loads),
            cu_sum=sum(utilizations),
            cu_max=max(utilizations) if utilizations else None,
            sta_sum=sum(stations),
            sta_max=max(stations) if stations else None,
        )


class _Counts:
    def __init__(self) -> None:
        self.mgmt = self.ctrl = self.data = self.other_primary = 0
        self.bytes_total = self.undecodable = self.header_invalid = 0
        self.retry = self.retry_eligible = 0
        self.fcs = {status: 0 for status in FcsStatus}
        self.rssi_hist = [0] * RSSI_BIN_COUNT
        self.rssi_count = self.rssi_sum = 0
        self.rssi_min: int | None = None
        self.rssi_max: int | None = None
        self.rssi_bad_hist = [0] * RSSI_BIN_COUNT
        self.rssi_bad_count = self.rssi_bad_sum = 0
        self.snr_hist = [0] * SNR_BIN_COUNT
        self.snr_count = self.snr_sum = 0
        self.snr_bad_hist = [0] * SNR_BIN_COUNT
        self.snr_bad_count = self.snr_bad_sum = 0
        self.evm_count = self.evm_sum = 0
        self.decodable = 0

    def add(self, frame: DecodedFrame, table: BssTable, band: str, channels: tuple[int, ...], now_ms: int) -> None:
        if frame.radiotap is None:
            self.undecodable += 1
            return
        self.decodable += 1
        self.bytes_total += frame.mpdu_length or 0
        self.fcs[frame.fcs] += 1
        signal = frame.signal_dbm
        if signal is not None:
            self.rssi_hist[rssi_bin(signal)] += 1
            self.rssi_count += 1
            self.rssi_sum += signal
            self.rssi_min = signal if self.rssi_min is None else min(self.rssi_min, signal)
            self.rssi_max = signal if self.rssi_max is None else max(self.rssi_max, signal)
            if frame.fcs is FcsStatus.BAD:
                self.rssi_bad_hist[rssi_bin(signal)] += 1
                self.rssi_bad_count += 1
                self.rssi_bad_sum += signal
        snr = frame.snr_db
        if snr is not None:
            self.snr_hist[snr_bin(snr)] += 1
            self.snr_count += 1
            self.snr_sum += snr
            if frame.fcs is FcsStatus.BAD:
                self.snr_bad_hist[snr_bin(snr)] += 1
                self.snr_bad_count += 1
                self.snr_bad_sum += snr
        evm = frame.evm_min_qdb
        if evm is not None:
            self.evm_count += 1
            self.evm_sum += evm
        if not frame.header_valid:
            self.header_invalid += 1
            return
        if frame.fcs is FcsStatus.BAD:
            return  # 中身が壊れているかもしれないので、MAC 系の集計には使わない
        if frame.frame_type == TYPE_MANAGEMENT:
            self.mgmt += 1
        elif frame.frame_type == TYPE_CONTROL:
            self.ctrl += 1
        elif frame.frame_type == TYPE_DATA:
            self.data += 1
        if frame.frame_type in (TYPE_MANAGEMENT, TYPE_DATA):
            self.retry_eligible += 1
            if frame.retry:
                self.retry += 1
        if frame.bssid is not None:
            primary = table.primary_of(frame.bssid, band, now_ms)
            if primary is not None and primary not in channels:
                self.other_primary += 1


def _availability(
    dwell: Dwell, counts: _Counts, bss: tuple[ChannelBss, ...], rated_frames: int,
) -> dict[str, GroupAvailability]:
    supported = Availability.SUPPORTED
    unavailable = Availability.UNAVAILABLE
    drops_reason = "capture_drops" if dwell.drops else None  # 値は下限になる
    frames_total = counts.decodable + counts.undecodable
    result = {
        "coverage": GroupAvailability(supported),
        "frames": GroupAvailability(supported, drops_reason),
        "fcs": GroupAvailability(supported, drops_reason),
    }
    if counts.retry_eligible:
        result["retry"] = GroupAvailability(supported, drops_reason)
    else:
        result["retry"] = GroupAvailability(unavailable, "no_frames")
    if counts.rssi_count:
        result["rssi"] = GroupAvailability(supported, drops_reason)
    elif counts.decodable:
        # 標準のドライバの TXE は、FCS 不良のフレームに信号強度を付けないので、
        # それだけなら NIC が提供しないとはみなさない
        only_bad = counts.fcs[FcsStatus.BAD] == counts.decodable
        result["rssi"] = (GroupAvailability(unavailable, "bad_fcs_only") if only_bad
                          else GroupAvailability(Availability.UNSUPPORTED, "no_signal_field"))
    else:
        result["rssi"] = GroupAvailability(unavailable, "no_frames" if not frames_total else "undecodable")
    if rated_frames:
        result["airtime"] = GroupAvailability(supported, drops_reason)
    elif counts.decodable:
        result["airtime"] = GroupAvailability(Availability.UNSUPPORTED, "no_rate_info")
    else:
        result["airtime"] = GroupAvailability(unavailable, "no_frames" if not frames_total else "undecodable")
    result["bss"] = GroupAvailability(supported)
    if bss[0].bssload_reports:
        result["bss_load"] = GroupAvailability(supported)
    else:
        result["bss_load"] = GroupAvailability(unavailable, "no_reports")
    if dwell.survey is not None:
        result["survey"] = GroupAvailability(supported)
    else:
        result["survey"] = GroupAvailability(Availability.UNSUPPORTED, "driver_no_survey")
    return result
