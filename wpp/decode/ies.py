"""beacon / probe response の情報要素（IE）の解析。"""

import struct
from dataclasses import dataclass, field

_U16 = struct.Struct("<H")

IE_SSID = 0
IE_DS_PARAMETER = 3
IE_BSS_LOAD = 11
IE_HT_OPERATION = 61
IE_VHT_OPERATION = 192
IE_EXTENSION = 255
EXT_HE_OPERATION = 36
_FIXED_FIELDS = 12  # timestamp(8) + beacon interval(2) + capability(2)
# HE Operation（IEEE 802.11ax 9.4.2.249）。Element ID Extension の後ろに
# HE Operation Parameters(3) + BSS Color(1) + Basic HE-MCS and NSS Set(2) が続く
_HE_FIXED = 1 + 3 + 1 + 2
_HE_VHT_INFO_PRESENT = 1 << 14
_HE_CO_HOSTED_BSS = 1 << 15
_HE_6GHZ_INFO_PRESENT = 1 << 17


@dataclass(frozen=True, slots=True)
class BssLoad:
    station_count: int
    channel_utilization: int  # 0〜255（255 が 100%）


@dataclass(frozen=True, slots=True)
class HtOperation:
    primary_channel: int
    secondary_offset: int  # 0: なし、1: 上（SCA）、3: 下（SCB）
    any_width: bool  # STA Channel Width（40MHz を使ってよいか）


@dataclass(frozen=True, slots=True)
class VhtOperation:
    channel_width: int  # 0: 20/40、1: 80/160/80+80、2: 160（旧）、3: 80+80（旧）
    ccfs0: int
    ccfs1: int


@dataclass(frozen=True, slots=True)
class SixGhzOperation:
    """HE Operation の 6 GHz Operation Information。チャンネル番号は 6GHz の番号。"""

    primary_channel: int
    channel_width: int  # 0: 20、1: 40、2: 80、3: 160 / 80+80
    ccfs0: int
    ccfs1: int
    duplicate_beacon: bool


@dataclass(frozen=True, slots=True)
class HeOperation:
    six_ghz: SixGhzOperation | None = None


@dataclass(frozen=True, slots=True)
class ChannelSpan:
    primary_channel: int
    width_mhz: int
    segments: tuple[tuple[int, int], ...]  # (中心チャンネル, 幅 MHz) の並び。80+80 なら2つ

    def covers(self, channel: int) -> bool:
        """20MHz のチャンネル（同じ帯域の番号）が、占有する範囲に入るか。"""
        return any(abs(channel - center) <= (width // 20 - 1) * 2 for center, width in self.segments)


@dataclass(frozen=True, slots=True)
class BeaconInfo:
    """beacon から得た BSS の運用情報。ssid はメモリ内の集計にだけ使い、repr やログに出さない。"""

    ssid: bytes | None = field(default=None, repr=False)  # hidden の場合は None
    ssid_length: int | None = None
    hidden: bool = False
    ds_channel: int | None = None
    bss_load: BssLoad | None = None
    ht_operation: HtOperation | None = None
    vht_operation: VhtOperation | None = None
    he_operation: HeOperation | None = None
    truncated: bool = False

    def channel_span(self) -> ChannelSpan | None:
        """主チャンネルと、帯域幅で占有するチャンネルの範囲を返す。

        6GHz の BSS は HT/VHT Operation を送らないので、HE Operation の 6GHz の情報だけで求める。
        """
        six = self.he_operation.six_ghz if self.he_operation is not None else None
        if six is not None:
            return _six_ghz_span(six)
        ht = self.ht_operation
        primary = ht.primary_channel if ht is not None else self.ds_channel
        if primary is None or primary <= 0:
            return None
        width, segments = 20, ((primary, 20),)
        if ht is not None and ht.any_width and ht.secondary_offset in (1, 3):
            center = primary + 2 if ht.secondary_offset == 1 else primary - 2
            width, segments = 40, ((center, 40),)
        vht = self.vht_operation
        if vht is not None and vht.ccfs0 > 0:
            if vht.channel_width == 1:
                if vht.ccfs1 == 0:
                    width, segments = 80, ((vht.ccfs0, 80),)
                elif abs(vht.ccfs1 - vht.ccfs0) == 8:
                    width, segments = 160, ((vht.ccfs1, 160),)
                else:
                    width, segments = 160, ((vht.ccfs0, 80), (vht.ccfs1, 80))
            elif vht.channel_width == 2:
                width, segments = 160, ((vht.ccfs0, 160),)
            elif vht.channel_width == 3 and vht.ccfs1 > 0:
                width, segments = 160, ((vht.ccfs0, 80), (vht.ccfs1, 80))
        return ChannelSpan(primary, width, segments)


def _six_ghz_span(six: SixGhzOperation) -> ChannelSpan | None:
    if six.primary_channel <= 0:
        return None
    center0 = six.ccfs0 or six.primary_channel
    if six.channel_width == 0:
        return ChannelSpan(six.primary_channel, 20, ((six.primary_channel, 20),))
    if six.channel_width in (1, 2):
        width = 40 if six.channel_width == 1 else 80
        return ChannelSpan(six.primary_channel, width, ((center0, width),))
    if six.ccfs1 == 0:
        return ChannelSpan(six.primary_channel, 160, ((center0, 160),))
    if abs(six.ccfs1 - center0) == 8:
        return ChannelSpan(six.primary_channel, 160, ((six.ccfs1, 160),))
    return ChannelSpan(six.primary_channel, 160, ((center0, 80), (six.ccfs1, 80)))


def _parse_he_operation(data: bytes) -> HeOperation:
    """data は Element ID Extension（36）から始まる。6GHz の情報がないか途切れていたら、six_ghz を None にする。"""
    if len(data) < _HE_FIXED:
        return HeOperation()
    parameters = data[1] | (data[2] << 8) | (data[3] << 16)
    if not parameters & _HE_6GHZ_INFO_PRESENT:
        return HeOperation()
    pos = _HE_FIXED
    if parameters & _HE_VHT_INFO_PRESENT:
        pos += 3
    if parameters & _HE_CO_HOSTED_BSS:
        pos += 1
    if pos + 5 > len(data):
        return HeOperation()
    primary, control, ccfs0, ccfs1 = data[pos], data[pos + 1], data[pos + 2], data[pos + 3]
    return HeOperation(SixGhzOperation(primary, control & 0x03, ccfs0, ccfs1, bool(control & 0x04)))


def parse_beacon_body(body: bytes) -> BeaconInfo:
    """固定フィールドの後ろの IE を読む。途切れていたら、そこまでの値を返す。"""
    if len(body) < _FIXED_FIELDS:
        return BeaconInfo(truncated=True)
    values: dict[str, object] = {}
    truncated = False
    pos = _FIXED_FIELDS
    end = len(body)
    while pos < end:
        if pos + 2 > end:
            truncated = True
            break
        element_id, length = body[pos], body[pos + 1]
        pos += 2
        if pos + length > end:
            truncated = True
            break
        data = body[pos:pos + length]
        pos += length
        if element_id == IE_SSID and "ssid_length" not in values:
            hidden = length == 0 or not any(data)
            values.update(ssid_length=length, hidden=hidden, ssid=None if hidden else bytes(data))
        elif element_id == IE_DS_PARAMETER and length >= 1:
            values.setdefault("ds_channel", data[0])
        elif element_id == IE_BSS_LOAD and length == 5:
            values.setdefault("bss_load", BssLoad(_U16.unpack_from(data, 0)[0], data[2]))
        elif element_id == IE_HT_OPERATION and length >= 2:
            values.setdefault("ht_operation", HtOperation(data[0], data[1] & 0x03, bool(data[1] & 0x04)))
        elif element_id == IE_VHT_OPERATION and length >= 3:
            values.setdefault("vht_operation", VhtOperation(data[0], data[1], data[2]))
        elif element_id == IE_EXTENSION and length >= 1 and data[0] == EXT_HE_OPERATION:
            values.setdefault("he_operation", _parse_he_operation(data))
    return BeaconInfo(truncated=truncated, **values)  # type: ignore[arg-type]
