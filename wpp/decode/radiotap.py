"""radiotap ヘッダの解析（https://www.radiotap.org/）。

各フィールドは radiotap ヘッダの先頭から数えた自然な境界に揃えて並ぶ。複数アンテナの値は、
radiotap 名前空間を再開する拡張ビットマップ（bit 29 + bit 31）で続く。vendor 名前空間は読み飛ばす。
大きさを知らないフィールドが現れたら、そこで解析を打ち切る（それまでの値は使う）。
TLV（bit 28）があれば、その後ろの TLV の並びから、改修版の rtw89 の受信の品質（SNR、EVM）の vendor の TLV
だけを読む（drivers/README.md）。ほかの TLV（EHT など）は読み飛ばす。
"""

import struct
from dataclasses import dataclass

TSFT = 0
FLAGS = 1
RATE = 2
CHANNEL = 3
DBM_ANTSIGNAL = 5
ANTENNA = 11
MCS = 19
AMPDU_STATUS = 20
VHT = 21
HE = 23
TLV = 28
_NS_RADIOTAP = 29
_NS_VENDOR = 30
_EXT = 31

# フィールド番号 → (境界, バイト数)
FIELD_LAYOUT: dict[int, tuple[int, int]] = {
    0: (8, 8), 1: (1, 1), 2: (1, 1), 3: (2, 4), 4: (1, 2), 5: (1, 1), 6: (1, 1), 7: (2, 2),
    8: (2, 2), 9: (2, 2), 10: (1, 1), 11: (1, 1), 12: (1, 1), 13: (1, 1), 14: (2, 2), 15: (2, 2),
    16: (1, 1), 17: (1, 1), 18: (4, 8), 19: (1, 3), 20: (4, 8), 21: (2, 12), 22: (8, 12),
    23: (2, 12), 24: (2, 12), 25: (2, 6), 26: (1, 1), 27: (2, 4),
}

FLAG_SHORT_PREAMBLE = 0x02
FLAG_FCS_AT_END = 0x10
FLAG_BAD_FCS = 0x40

_HEADER = struct.Struct("<BBH")
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_U64 = struct.Struct("<Q")
_CHANNEL = struct.Struct("<HH")
_HE = struct.Struct("<6H")
_HEADER_TLV = struct.Struct("<HH")
_MAX_BITMAPS = 64

# 改修版の rtw89 が受信の品質を入れる vendor namespace の TLV。OUI は U/L ビットを立てたもの
_TLV_VENDOR_NAMESPACE = 30
_RX_QUALITY_OUI = b"\x02\x57\x50"
_RX_QUALITY_SUBNS = 0
_RX_QUALITY_TYPE = 1
_RX_QUALITY_LEN = 4


@dataclass(frozen=True, slots=True)
class Radiotap:
    length: int  # radiotap ヘッダ全体のバイト数（この後ろが 802.11 フレーム）
    present: frozenset[int]  # radiotap 名前空間で値が現れたフィールド番号
    complete: bool  # 最後まで解析できたか（未知のフィールドや途切れで打ち切ったら False）
    tsft: int | None = None
    flags: int | None = None
    rate_500kbps: int | None = None
    channel_mhz: int | None = None
    channel_flags: int | None = None
    signal_dbm: int | None = None  # dBm antenna signal のうち最大の値
    ampdu_reference: int | None = None
    mcs: tuple[int, int, int] | None = None  # (known, flags, index)
    vht: bytes | None = None  # VHT フィールドの 12 バイト
    he: tuple[int, int, int, int, int, int] | None = None  # HE フィールドの data1〜data6
    snr_db: int | None = None  # 受信の品質の TLV の SNR（dB、0〜63）
    evm_min_qdb: int | None = None  # 同じく EVM の最小（0.25dB 単位。大きいほど良い）

    @property
    def has_fcs(self) -> bool:
        return self.flags is not None and bool(self.flags & FLAG_FCS_AT_END)

    @property
    def bad_fcs_flag(self) -> bool:
        return self.flags is not None and bool(self.flags & FLAG_BAD_FCS)


def parse_radiotap(data: bytes) -> Radiotap | None:
    """radiotap ヘッダを解析する。ヘッダとして成り立たなければ None を返す。"""
    if len(data) < 8:
        return None
    version, _, length = _HEADER.unpack_from(data, 0)
    if version != 0 or length < 8 or length > len(data):
        return None
    words: list[int] = []
    pos = 4
    while True:
        if pos + 4 > length or len(words) >= _MAX_BITMAPS:
            return None
        word = _U32.unpack_from(data, pos)[0]
        words.append(word)
        pos += 4
        if not word & (1 << _EXT):
            break

    values: dict[str, object] = {}
    signals: list[int] = []
    present: set[int] = set()
    complete = True
    in_vendor = False
    vendor_skip = 0
    index_base = 0
    tlv_start: int | None = None

    for word in words:
        if in_vendor:
            pos += vendor_skip
            vendor_skip = 0
            if pos > length:
                complete = False
                break
        else:
            bits = word & 0x1FFFFFFF
            stop = False
            while bits:
                low = bits & -bits
                bits ^= low
                field = index_base + low.bit_length() - 1
                if field == TLV:
                    # 以降は TLV 形式（EHT、受信の品質など）。4 バイト境界から始まる。TLV のビットは最後の語にしか
                    # 立たない（mac80211 も同じ）。後ろに語が続くと TLV の位置が決まらないので、解析できないとする
                    present.add(TLV)
                    if word & (1 << 31):
                        complete = False
                    else:
                        tlv_start = (pos + 3) & -4
                    stop = True
                    break
                layout = FIELD_LAYOUT.get(field)
                if layout is None:
                    complete = False
                    stop = True
                    break
                align, size = layout
                pos = (pos + align - 1) & -align
                if pos + size > length:
                    complete = False
                    stop = True
                    break
                present.add(field)
                _read_field(data, pos, field, values, signals)
                pos += size
            if stop:
                break
        vendor_next = bool(word & (1 << _NS_VENDOR))
        radiotap_next = bool(word & (1 << _NS_RADIOTAP))
        if vendor_next and radiotap_next:
            complete = False
            break
        if vendor_next:
            pos = (pos + 1) & -2
            if pos + 6 > length:
                complete = False
                break
            vendor_skip = _U16.unpack_from(data, pos + 4)[0]
            pos += 6
            in_vendor = True
        elif radiotap_next:
            in_vendor = False
            index_base = 0
        elif not in_vendor:
            index_base += 32

    if tlv_start is not None:
        _read_tlvs(data, tlv_start, length, values)

    return Radiotap(
        length=length,
        present=frozenset(present),
        complete=complete,
        signal_dbm=max(signals) if signals else None,
        **values,  # type: ignore[arg-type]
    )


def _read_tlvs(data: bytes, pos: int, length: int, values: dict[str, object]) -> None:
    """TLV の並びから受信の品質の TLV を探す。並びが途切れていたら、そこまでで止める。"""
    while pos + 4 <= length:
        kind, size = _HEADER_TLV.unpack_from(data, pos)
        body = pos + 4
        if body + size > length:
            return
        if (kind == _TLV_VENDOR_NAMESPACE and size >= 8 + _RX_QUALITY_LEN
                and data[body:body + 3] == _RX_QUALITY_OUI and data[body + 3] == _RX_QUALITY_SUBNS
                and _U16.unpack_from(data, body + 4)[0] == _RX_QUALITY_TYPE):
            values["snr_db"] = data[body + 8]
            values["evm_min_qdb"] = data[body + 9]
            return
        pos = body + ((size + 3) & -4)


def _read_field(data: bytes, pos: int, field: int, values: dict[str, object], signals: list[int]) -> None:
    # 同じフィールドが複数回現れたら（拡張ビットマップ）、信号強度以外は最初の値を使う
    if field == DBM_ANTSIGNAL:
        value = data[pos]
        signals.append(value - 256 if value > 127 else value)
    elif field == TSFT:
        values.setdefault("tsft", _U64.unpack_from(data, pos)[0])
    elif field == FLAGS:
        values.setdefault("flags", data[pos])
    elif field == RATE:
        values.setdefault("rate_500kbps", data[pos])
    elif field == CHANNEL:
        if "channel_mhz" not in values:
            values["channel_mhz"], values["channel_flags"] = _CHANNEL.unpack_from(data, pos)
    elif field == MCS:
        values.setdefault("mcs", (data[pos], data[pos + 1], data[pos + 2]))
    elif field == AMPDU_STATUS:
        values.setdefault("ampdu_reference", _U32.unpack_from(data, pos)[0])
    elif field == VHT:
        values.setdefault("vht", bytes(data[pos:pos + 12]))
    elif field == HE:
        values.setdefault("he", _HE.unpack_from(data, pos))
