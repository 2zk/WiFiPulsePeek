"""受信したフレームの airtime（PPDU の所要時間）の推定と、NAV の合計（docs/design.md「指標と根拠の段階」の段階 C）。

IEEE 802.11-2020 の TXTIME の式で、PHY ごとに PPDU の所要時間を求める。受信できたフレームだけの値なので、
媒体を占有していた時間の下限になる。わからない値は短くなる側に置く（PE は 0、N_ES は 1、GI が不明なら 0.8µs、
HE-LTF の大きさが不明なら 2x）。
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from wpp.decode import DecodedFrame, FcsStatus
from wpp.decode.frame import TYPE_CONTROL
from wpp.decode.phy import PhyInfo

SERVICE_BITS = 16
TAIL_BITS = 6
SIGNAL_EXTENSION_US = 6  # 2.4GHz の ERP-OFDM と HT
_DSSS_RATES_MBPS = {2: 1.0, 4: 2.0, 11: 5.5, 22: 11.0}  # radiotap の rate（500kbps 単位）→ Mbps
_OFDM_DBPS = {12: 24, 18: 36, 24: 48, 36: 72, 48: 96, 72: 144, 96: 192, 108: 216}  # rate → N_DBPS（20MHz）
_HT_DBPS = {
    20: (26, 52, 78, 104, 156, 208, 234, 260),
    40: (54, 108, 162, 216, 324, 432, 486, 540),
}
_HT_LTF = {1: 1, 2: 2, 3: 4, 4: 4}
_VHT_SD = {20: 52, 40: 108, 80: 234, 160: 468}
_HE_SD = {20: 234, 40: 468, 80: 980, 160: 1960}
# MCS → (N_BPSCS, 符号化率)。VHT は 0〜9、HE は 0〜11
_MODULATION = (
    (1, 1 / 2), (2, 1 / 2), (2, 3 / 4), (4, 1 / 2), (4, 3 / 4), (6, 2 / 3),
    (6, 3 / 4), (6, 5 / 6), (8, 3 / 4), (8, 5 / 6), (10, 3 / 4), (10, 5 / 6),
)
_HE_LTF_US = {1: 3.2, 2: 6.4, 3: 12.8}  # HE-LTF の大きさ（1x / 2x / 4x）→ GI を除いた時間


def _vht_ltf(nss: int) -> int:
    return nss if nss in (1, 2) else 2 * math.ceil(nss / 2)  # 1, 2, 4, 4, 6, 6, 8, 8


def ppdu_airtime_us(phy: PhyInfo, psdu_bytes: int, band: str) -> float | None:
    """PSDU（MPDU、または A-MPDU 全体）の長さから PPDU の所要時間（µs）を求める。求められなければ None。"""
    if psdu_bytes <= 0:
        return None
    bits = 8 * psdu_bytes
    extension = SIGNAL_EXTENSION_US if band == "2ghz" else 0
    if phy.kind == "legacy":
        rate = phy.rate_500kbps
        if rate in _DSSS_RATES_MBPS:
            # 短いプリアンブルは 1Mbps では使えない
            preamble = 96 if phy.short_preamble and rate != 2 else 192
            return preamble + math.ceil(bits / _DSSS_RATES_MBPS[rate])
        if rate in _OFDM_DBPS:
            symbols = math.ceil((SERVICE_BITS + bits + TAIL_BITS) / _OFDM_DBPS[rate])
            return 20 + 4 * symbols + extension
        return None
    if phy.kind == "ht":
        if phy.mcs is None or phy.mcs > 31 or phy.bandwidth_mhz not in _HT_DBPS or phy.nss is None:
            return None
        dbps = _HT_DBPS[phy.bandwidth_mhz][phy.mcs % 8] * phy.nss
        preamble = 16 + 4 + 8 + 4 + 4 * _HT_LTF[phy.nss]  # L-STF/L-LTF、L-SIG、HT-SIG、HT-STF、HT-LTF
        return preamble + _data_us(bits, dbps, phy.guard_interval_ns) + extension
    if phy.kind == "vht":
        if phy.mcs is None or phy.mcs > 9 or phy.bandwidth_mhz not in _VHT_SD or not phy.nss:
            return None
        bpscs, rate = _MODULATION[phy.mcs]
        dbps = _VHT_SD[phy.bandwidth_mhz] * bpscs * rate * phy.nss
        preamble = 16 + 4 + 8 + 4 + 4 * _vht_ltf(phy.nss) + 4  # …VHT-SIG-A、VHT-STF、VHT-LTF、VHT-SIG-B
        return preamble + _data_us(bits, dbps, phy.guard_interval_ns)
    if phy.kind == "he":
        if (
            phy.he_format not in (0, 1) or phy.mcs is None or phy.mcs > 11
            or phy.bandwidth_mhz not in _HE_SD or not phy.nss
        ):
            return None  # MU と TB は RU ごとに長さが違うので推定しない
        bpscs, rate = _MODULATION[phy.mcs]
        dbps = _HE_SD[phy.bandwidth_mhz] * bpscs * rate * phy.nss
        gi = (phy.guard_interval_ns or 800) / 1000
        ltf = _HE_LTF_US.get(phy.he_ltf_size or 2, 6.4) + gi
        ltf_count = phy.he_ltf_count or _vht_ltf(phy.nss)
        sig_a = 16 if phy.he_format == 1 else 8  # EXT SU は HE-SIG-A を繰り返す
        preamble = 16 + 4 + 4 + sig_a + 4 + ltf_count * ltf  # L-STF/L-LTF、L-SIG、RL-SIG、HE-SIG-A、HE-STF、HE-LTF
        symbols = math.ceil((SERVICE_BITS + bits + TAIL_BITS) / dbps)
        return preamble + symbols * (12.8 + gi)
    return None


def _data_us(bits: int, dbps: float, guard_interval_ns: int | None) -> float:
    """HT / VHT のデータ部分。短い GI では 3.6µs のシンボルを 4µs 単位に切り上げる。"""
    symbols = math.ceil((SERVICE_BITS + bits + TAIL_BITS) / dbps)
    if guard_interval_ns == 400:
        return 4 * math.ceil(symbols * 3.6 / 4)
    return 4 * symbols


@dataclass(frozen=True)
class AirtimeEstimate:
    airtime_us: int  # 推定できたフレームの PPDU の所要時間の合計
    rated_frames: int  # 推定に使えたフレームの数（A-MPDU は中の MPDU をそれぞれ数える）
    nav_us: int  # 制御フレームの Duration（NAV）の合計


def estimate_airtime(frames: Sequence[DecodedFrame], band: str) -> AirtimeEstimate:
    """dwell の窓に入ったフレームから airtime と NAV を求める。FCS 不良のフレームも媒体を占有したので含める。

    A-MPDU（radiotap の A-MPDU の参照番号が同じもの）は1つの PPDU として、プリアンブルを1回だけ数える。
    """
    total = 0.0
    rated = 0
    for phy, psdu, count in _ppdus(frames):
        airtime = ppdu_airtime_us(phy, psdu, band)
        if airtime is not None:
            total += airtime
            rated += count
    return AirtimeEstimate(round(total), rated, nav_sum_us(frames))


def _ppdus(frames: Iterable[DecodedFrame]) -> list[tuple[PhyInfo, int, int]]:
    """(PHY, PSDU の長さ, MPDU の数) の並び。A-MPDU は参照番号ごとにまとめる。"""
    ppdus: list[tuple[PhyInfo, int, int]] = []
    groups: dict[int, int] = {}  # 参照番号 → ppdus の位置
    for frame in frames:
        length = frame.psdu_length  # FCS を含む MPDU の長さ
        if length is None:
            continue
        reference = frame.radiotap.ampdu_reference if frame.radiotap is not None else None
        if reference is None or frame.phy.kind not in ("ht", "vht", "he"):
            ppdus.append((frame.phy, length, 1))
            continue
        if reference in groups:
            # 前の subframe を 4 バイト境界まで埋め、MPDU delimiter（4 バイト）と MPDU を足す。最後の subframe は埋めない
            phy, psdu, count = ppdus[groups[reference]]
            ppdus[groups[reference]] = (phy, 4 * math.ceil(psdu / 4) + 4 + length, count + 1)
        else:
            groups[reference] = len(ppdus)
            ppdus.append((frame.phy, 4 + length, 1))
    return ppdus


def nav_sum_us(frames: Iterable[DecodedFrame]) -> int:
    """FCS が不良でなく、ヘッダを解析できた制御フレームの Duration の合計。

    RTS と、それに応える CTS は同じやり取りを重ねて予約するので、合計は占有時間より大きく出ることがある。
    """
    return sum(
        frame.duration_us or 0
        for frame in frames
        if frame.header_valid and frame.fcs is not FcsStatus.BAD and frame.frame_type == TYPE_CONTROL
    )
