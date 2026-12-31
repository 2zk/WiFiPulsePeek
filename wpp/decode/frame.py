"""1フレームの解析。解析済みフレーム記録（DecodedFrame）が「受信と解析」と「集計と保存」の境界になる。"""

import struct
import zlib
from dataclasses import dataclass, field
from enum import StrEnum

from wpp.decode.ies import BeaconInfo, parse_beacon_body
from wpp.decode.phy import UNKNOWN_PHY, PhyInfo, phy_info
from wpp.decode.radiotap import Radiotap, parse_radiotap

TYPE_MANAGEMENT = 0
TYPE_CONTROL = 1
TYPE_DATA = 2
SUBTYPE_PROBE_RESPONSE = 5
SUBTYPE_BEACON = 8
_CONTROL_CTS = 12
_CONTROL_ACK = 13

_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")


class FcsStatus(StrEnum):
    GOOD = "good"
    BAD = "bad"
    UNVERIFIED = "unverified"  # FCS が付いておらず、radiotap にも Bad FCS の印がない


@dataclass(frozen=True, slots=True)
class DecodedFrame:
    """解析済みフレーム記録。

    - radiotap が None なら、フレーム全体を解析できなかった（解析不能として数える）。
    - header_valid が False でも、radiotap の値（信号強度など）は使える。
    - fcs が BAD のフレームは中身が壊れている可能性がある。BSS や IE の集計には使わないこと。
    - bssid と beacon.ssid はメモリ内の集計にだけ使い、repr やログに出さない。
    """

    captured_length: int  # 受信したバイト数（radiotap を含む）
    radiotap: Radiotap | None
    phy: PhyInfo
    fcs: FcsStatus
    header_valid: bool
    mpdu_length: int | None = None  # radiotap を除く 802.11 フレームの長さ（FCS が付いていれば含む）
    frame_type: int | None = None
    subtype: int | None = None
    retry: bool | None = None
    protected: bool | None = None
    duration_us: int | None = None  # Duration/ID が時間（NAV）のときだけ
    bssid: bytes | None = field(default=None, repr=False)
    beacon: BeaconInfo | None = None

    @property
    def signal_dbm(self) -> int | None:
        return self.radiotap.signal_dbm if self.radiotap is not None else None

    @property
    def snr_db(self) -> int | None:
        """改修版の rtw89 が radiotap で渡す SNR。なければ None。"""
        return self.radiotap.snr_db if self.radiotap is not None else None

    @property
    def evm_min_qdb(self) -> int | None:
        return self.radiotap.evm_min_qdb if self.radiotap is not None else None

    @property
    def frequency_mhz(self) -> int | None:
        return self.radiotap.channel_mhz if self.radiotap is not None else None

    @property
    def psdu_length(self) -> int | None:
        """空中で送られた長さ（FCS を含む）。airtime の推定に使う。"""
        if self.mpdu_length is None or self.radiotap is None:
            return None
        return self.mpdu_length if self.radiotap.has_fcs else self.mpdu_length + 4


def decode_frame(data: bytes) -> DecodedFrame:
    """radiotap 付きの 802.11 フレームを解析する。壊れていても例外は送出しない。"""
    radiotap = parse_radiotap(data)
    if radiotap is None:
        return DecodedFrame(len(data), None, UNKNOWN_PHY, FcsStatus.UNVERIFIED, header_valid=False)
    mpdu = data[radiotap.length:]
    if radiotap.has_fcs and len(mpdu) >= 4:
        body = mpdu[:-4]
        good = zlib.crc32(body) == _U32.unpack_from(mpdu, len(mpdu) - 4)[0]
        fcs = FcsStatus.GOOD if good else FcsStatus.BAD
    else:
        body = mpdu
        fcs = FcsStatus.BAD if radiotap.bad_fcs_flag else FcsStatus.UNVERIFIED
    phy = phy_info(radiotap)
    if len(body) < 10:
        return DecodedFrame(len(data), radiotap, phy, fcs, False, len(mpdu))
    fc0, fc1 = body[0], body[1]
    frame_type, subtype = (fc0 >> 2) & 0x03, fc0 >> 4
    if fc0 & 0x03 != 0 or frame_type == 3:
        # protocol version 0 以外や拡張フレームは、壊れたヘッダとして扱う
        return DecodedFrame(len(data), radiotap, phy, fcs, False, len(mpdu))
    to_ds, from_ds, order = bool(fc1 & 0x01), bool(fc1 & 0x02), bool(fc1 & 0x80)
    duration = _U16.unpack_from(body, 2)[0]
    bssid = None
    beacon = None
    if frame_type == TYPE_CONTROL:
        valid = len(body) >= (10 if subtype in (_CONTROL_CTS, _CONTROL_ACK) else 16)
    elif frame_type == TYPE_MANAGEMENT:
        length = 24 + (4 if order else 0)
        valid = len(body) >= length
        if valid:
            bssid = bytes(body[16:22])
            if subtype in (SUBTYPE_BEACON, SUBTYPE_PROBE_RESPONSE):
                beacon = parse_beacon_body(body[length:])
    else:
        qos = bool(subtype & 0x08)
        length = 24 + (6 if to_ds and from_ds else 0) + (2 if qos else 0) + (4 if qos and order else 0)
        valid = len(body) >= length
        if valid:
            if not to_ds and not from_ds:
                bssid = bytes(body[16:22])
            elif to_ds and not from_ds:
                bssid = bytes(body[4:10])
            elif from_ds and not to_ds:
                bssid = bytes(body[10:16])
    return DecodedFrame(
        captured_length=len(data), radiotap=radiotap, phy=phy, fcs=fcs, header_valid=valid, mpdu_length=len(mpdu),
        frame_type=frame_type, subtype=subtype, retry=bool(fc1 & 0x08), protected=bool(fc1 & 0x40),
        duration_us=duration if not duration & 0x8000 else None, bssid=bssid, beacon=beacon,
    )
