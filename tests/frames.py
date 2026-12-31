"""テスト用に radiotap 付きの 802.11 フレームを合成する。

MAC アドレスは文書用に予約された範囲（00:00:5e:00:53:xx、RFC 7042）だけを使う。
"""

import struct
import zlib

from wpp.decode.radiotap import FIELD_LAYOUT

Field = tuple[int, bytes]


# --- radiotap のフィールド値 ---

def tsft(value: int) -> Field:
    return 0, struct.pack("<Q", value)


def flags(value: int) -> Field:
    return 1, bytes([value])


def rate(mbps: float) -> Field:
    return 2, bytes([round(mbps * 2)])


def channel(frequency_mhz: int, channel_flags: int = 0) -> Field:
    return 3, struct.pack("<HH", frequency_mhz, channel_flags)


def signal(dbm: int) -> Field:
    return 5, struct.pack("<b", dbm)


def antenna(index: int) -> Field:
    return 11, bytes([index])


def rx_flags(value: int = 0) -> Field:
    return 14, struct.pack("<H", value)


def mcs(index: int, *, known: int = 0x07, bandwidth: int = 0, short_gi: bool = False) -> Field:
    return 19, bytes([known, bandwidth | (0x04 if short_gi else 0), index])


def ampdu(reference: int) -> Field:
    return 20, struct.pack("<IHBB", reference, 0, 0, 0)


def vht(users: tuple[tuple[int, int], ...], *, bandwidth: int = 0, short_gi: bool = False, known: int = 0x0044) -> Field:
    mcs_nss = [(m << 4) | n for m, n in users] + [0] * (4 - len(users))
    return 21, struct.pack("<HBB4BBBH", known, 0x04 if short_gi else 0, bandwidth, *mcs_nss, 0, 0, 0)


def he(data1: int = 0, data2: int = 0, data3: int = 0, data4: int = 0, data5: int = 0, data6: int = 0) -> Field:
    return 23, struct.pack("<6H", data1, data2, data3, data4, data5, data6)


def tlv(kind: int, value: bytes) -> bytes:
    """radiotap の TLV（種類、長さ、値。値は 4 バイト境界まで 0 で埋める）。"""
    return struct.pack("<HH", kind, len(value)) + value + b"\x00" * ((-len(value)) % 4)


def rx_quality_tlv(snr_db: int, evm_min_qdb: int = 100, evm_max_qdb: int = 190, *,
                   oui: bytes = b"\x02\x57\x50", vendor_type: int = 1) -> bytes:
    """改修版の rtw89 が付ける受信の品質の vendor namespace の TLV（drivers/README.md）。"""
    content = oui + b"\x00" + struct.pack("<HH", vendor_type, 0)
    return tlv(30, content + bytes([snr_db, evm_min_qdb, evm_max_qdb, 0]))


def build_radiotap(*words: list[Field], tlvs: bytes = b"") -> bytes:
    """フィールドの並びから radiotap ヘッダを作る。

    2つ目以降の語は、radiotap 名前空間を再開する拡張ビットマップ（複数アンテナの表現）になる。
    tlvs があれば、最後の語に TLV のビット（28）を立て、フィールドの後ろの 4 バイト境界に置く（mac80211 と同じ）。
    """
    words = words or ([],)
    bitmaps = []
    for index, word_fields in enumerate(words):
        word = 0
        for field_index, _ in word_fields:
            word |= 1 << field_index
        if index < len(words) - 1:
            word |= (1 << 29) | (1 << 31)
        elif tlvs:
            word |= 1 << 28
        bitmaps.append(word)
    pos = 4 + 4 * len(bitmaps)
    data = bytearray()
    for word_fields in words:
        for field_index, value in sorted(word_fields):
            align, size = FIELD_LAYOUT[field_index]
            assert len(value) == size, field_index
            padding = (-pos) % align
            data += b"\x00" * padding
            data += value
            pos += padding + size
    if tlvs:
        padding = (-pos) % 4
        data += b"\x00" * padding + tlvs
        pos += padding + len(tlvs)
    return struct.pack("<BBH", 0, 0, pos) + b"".join(struct.pack("<I", w) for w in bitmaps) + bytes(data)


# --- 802.11 ---

BROADCAST = b"\xff" * 6


def mac(number: int) -> bytes:
    return bytes.fromhex("00005e0053") + bytes([number])


def frame_control(
    frame_type: int,
    subtype: int,
    *,
    to_ds: bool = False,
    from_ds: bool = False,
    retry: bool = False,
    protected: bool = False,
    order: bool = False,
    version: int = 0,
) -> bytes:
    fc0 = version | (frame_type << 2) | (subtype << 4)
    fc1 = (0x01 if to_ds else 0) | (0x02 if from_ds else 0) | (0x08 if retry else 0) \
        | (0x40 if protected else 0) | (0x80 if order else 0)
    return bytes([fc0, fc1])


def ie(element_id: int, payload: bytes) -> bytes:
    return bytes([element_id, len(payload)]) + payload


def ssid_ie(ssid: bytes) -> bytes:
    return ie(0, ssid)


def ds_ie(primary: int) -> bytes:
    return ie(3, bytes([primary]))


def bss_load_ie(stations: int, utilization: int) -> bytes:
    return ie(11, struct.pack("<HBH", stations, utilization, 0))


def ht_operation_ie(primary: int, secondary_offset: int = 0, any_width: bool = False) -> bytes:
    return ie(61, bytes([primary, secondary_offset | (0x04 if any_width else 0)]) + b"\x00" * 20)


def vht_operation_ie(width: int, ccfs0: int, ccfs1: int = 0) -> bytes:
    return ie(192, bytes([width, ccfs0, ccfs1]) + b"\x00\x00")


def he_operation_ie(
    six_ghz: tuple[int, int, int, int] | None = None,
    *,
    duplicate_beacon: bool = False,
    vht_info: bool = False,
    co_hosted: bool = False,
    six_ghz_length: int = 5,
) -> bytes:
    """six_ghz は (主チャンネル, Channel Width, CCFS0, CCFS1)。"""
    parameters = (1 << 14 if vht_info else 0) | (1 << 15 if co_hosted else 0) | (1 << 17 if six_ghz else 0)
    payload = bytes([36]) + parameters.to_bytes(3, "little") + b"\x00" * 3
    payload += b"\x00\x00\x00" if vht_info else b""
    payload += b"\x00" if co_hosted else b""
    if six_ghz is not None:
        primary, width, ccfs0, ccfs1 = six_ghz
        payload += bytes([primary, width | (0x04 if duplicate_beacon else 0), ccfs0, ccfs1, 6])[:six_ghz_length]
    return ie(255, payload)


def management(subtype: int, bssid: bytes, body: bytes = b"", *, order: bool = False, retry: bool = False) -> bytes:
    header = frame_control(0, subtype, order=order, retry=retry) + struct.pack("<H", 0) \
        + BROADCAST + bssid + bssid + struct.pack("<H", 0)
    return header + (b"\x00" * 4 if order else b"") + body


def beacon(bssid: bytes, ies: bytes = b"", *, subtype: int = 8, order: bool = False) -> bytes:
    fixed = struct.pack("<QHH", 0, 100, 0x0401)
    return management(subtype, bssid, fixed + ies, order=order)


def data_frame(
    addr1: bytes,
    addr2: bytes,
    addr3: bytes,
    *,
    to_ds: bool = False,
    from_ds: bool = False,
    qos: bool = False,
    retry: bool = False,
    protected: bool = False,
    duration: int = 44,
    payload: bytes = b"\xaa\xaa\x03\x00\x00\x00\x08\x00",
) -> bytes:
    subtype = 8 if qos else 0
    header = frame_control(2, subtype, to_ds=to_ds, from_ds=from_ds, retry=retry, protected=protected) \
        + struct.pack("<H", duration) + addr1 + addr2 + addr3 + struct.pack("<H", 0)
    if to_ds and from_ds:
        header += mac(99)
    if qos:
        header += b"\x00\x00"
    return header + payload


def ack(receiver: bytes, duration: int = 0) -> bytes:
    return frame_control(1, 13) + struct.pack("<H", duration) + receiver


def cts(receiver: bytes, duration: int = 100) -> bytes:
    return frame_control(1, 12) + struct.pack("<H", duration) + receiver


def rts(receiver: bytes, transmitter: bytes, duration: int = 200) -> bytes:
    return frame_control(1, 11) + struct.pack("<H", duration) + receiver + transmitter


def capture(radiotap_fields: list[Field], mpdu: bytes, *, fcs: bool = True, corrupt: bool = False,
            bad_fcs_flag: bool = False, extra_words: tuple[list[Field], ...] = (), tlvs: bytes = b"") -> bytes:
    """radiotap と 802.11 フレームを組み立てる。fcs=True なら FCS を付け、radiotap の flags で示す。"""
    flag_value = (0x10 if fcs else 0) | (0x40 if bad_fcs_flag else 0)
    fields = [f for f in radiotap_fields if f[0] != 1] + [flags(flag_value)]
    frame = mpdu
    if fcs:
        crc = zlib.crc32(mpdu)
        if corrupt:
            crc ^= 0xFFFFFFFF
        frame += struct.pack("<I", crc)
    return build_radiotap(fields, *extra_words, tlvs=tlvs) + frame
