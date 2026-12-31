"""radiotap から PHY の情報（変調方式、MCS、帯域幅、GI など）を取り出す。airtime の推定に使う。"""

import struct
from dataclasses import dataclass

from wpp.decode.radiotap import FLAG_SHORT_PREAMBLE, Radiotap

_U16 = struct.Struct("<H")

# radiotap VHT の bandwidth 値 → 実際の PPDU 帯域幅（MHz）
_VHT_BANDWIDTH = {
    0: 20, 1: 40, 2: 20, 3: 20, 4: 80, 5: 40, 6: 40, 7: 20, 8: 20, 9: 20, 10: 20, 11: 160,
    12: 80, 13: 80, 14: 40, 15: 40, 16: 40, 17: 40,
    **{value: 20 for value in range(18, 26)},
}
_HE_BANDWIDTH = {0: 20, 1: 40, 2: 80, 3: 160}
_HE_GI_NS = {0: 800, 1: 1600, 2: 3200}
_HE_LTF_COUNT = {0: 1, 1: 2, 2: 4, 3: 6, 4: 8}


@dataclass(frozen=True, slots=True)
class PhyInfo:
    kind: str  # "legacy" / "ht" / "vht" / "he" / "unknown"
    rate_500kbps: int | None = None  # legacy のレート（500kbps 単位）
    mcs: int | None = None
    nss: int | None = None  # 空間ストリーム数（HE は NSTS）
    bandwidth_mhz: int | None = None
    guard_interval_ns: int | None = None
    short_preamble: bool | None = None  # legacy の DSSS/CCK でのみ意味がある
    he_format: int | None = None  # 0: SU、1: EXT SU、2: MU、3: TB
    he_ru_code: int | None = None  # HE data5 の BW/RU 値（4 以上は RU の大きさ）
    he_ltf_size: int | None = None  # 1: 1x、2: 2x、3: 4x
    he_ltf_count: int | None = None


UNKNOWN_PHY = PhyInfo("unknown")


def phy_info(radiotap: Radiotap | None) -> PhyInfo:
    if radiotap is None:
        return UNKNOWN_PHY
    if radiotap.he is not None:
        return _he(radiotap.he)
    if radiotap.vht is not None:
        return _vht(radiotap.vht)
    if radiotap.mcs is not None:
        return _ht(radiotap.mcs)
    if radiotap.rate_500kbps is not None:
        short = None if radiotap.flags is None else bool(radiotap.flags & FLAG_SHORT_PREAMBLE)
        return PhyInfo("legacy", rate_500kbps=radiotap.rate_500kbps, short_preamble=short)
    return UNKNOWN_PHY


def _ht(mcs: tuple[int, int, int]) -> PhyInfo:
    known, flags, index = mcs
    mcs_index = index if known & 0x02 else None
    bandwidth = None
    if known & 0x01:
        bandwidth = 40 if flags & 0x03 == 1 else 20  # 20L / 20U は 40MHz 内の 20MHz 送信
    gi = (400 if flags & 0x04 else 800) if known & 0x04 else None
    nss = mcs_index // 8 + 1 if mcs_index is not None and mcs_index < 32 else None
    return PhyInfo("ht", mcs=mcs_index, nss=nss, bandwidth_mhz=bandwidth, guard_interval_ns=gi)


def _vht(raw: bytes) -> PhyInfo:
    known = _U16.unpack_from(raw, 0)[0]
    flags, bandwidth_code = raw[2], raw[3]
    mcs = nss = None
    for mcs_nss in raw[4:8]:
        if mcs_nss & 0x0F:
            mcs, nss = mcs_nss >> 4, mcs_nss & 0x0F
            break
    bandwidth = _VHT_BANDWIDTH.get(bandwidth_code) if known & 0x0040 else None
    gi = (400 if flags & 0x04 else 800) if known & 0x0004 else None
    return PhyInfo("vht", mcs=mcs, nss=nss, bandwidth_mhz=bandwidth, guard_interval_ns=gi)


def _he(data: tuple[int, int, int, int, int, int]) -> PhyInfo:
    data1, data2, data3, _data4, data5, data6 = data
    mcs = (data3 >> 8) & 0x0F if data1 & 0x0020 else None
    ru_code = data5 & 0x0F if data1 & 0x4000 else None
    gi = _HE_GI_NS.get((data5 >> 4) & 0x03) if data2 & 0x0002 else None
    ltf_size = (data5 >> 6) & 0x03 or None
    ltf_count = _HE_LTF_COUNT.get((data5 >> 8) & 0x07) if data2 & 0x0004 else None
    nsts = data6 & 0x0F or None
    return PhyInfo(
        "he",
        mcs=mcs,
        nss=nsts,
        bandwidth_mhz=_HE_BANDWIDTH.get(ru_code) if ru_code is not None else None,
        guard_interval_ns=gi,
        he_format=data1 & 0x03,
        he_ru_code=ru_code,
        he_ltf_size=ltf_size,
        he_ltf_count=ltf_count,
    )
