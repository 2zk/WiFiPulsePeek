"""BSS の一時表（docs/design.md「帯域幅の重なり」「識別子とプライバシー」）。

beacon から得た BSS の主チャンネルと占有範囲を、メモリ内に TTL と最大件数付きで持つ。
BSSID と SSID はこの表の中だけで使い、表の外（ログ、出力、DB）には件数しか出さない。
"""

from collections import OrderedDict
from dataclasses import dataclass, field

from wpp.decode.ies import ChannelSpan
from wpp.radio.channels import center_frequency_mhz

DEFAULT_TTL_MS = 10 * 60 * 1000  # 5/6GHz の各 20MHz の beacon は 4巡（約3〜4分）に1回なので、それより長くする
DEFAULT_MAX_ENTRIES = 4096


@dataclass(frozen=True)
class ChannelBssSummary:
    primary: int  # この 20MHz を主チャンネルとする BSS の数
    overlap: int  # 主チャンネルは別だが、帯域幅がこの 20MHz にかぶる BSS の数
    ssid_count: int  # 主チャンネルの BSS の SSID の種類の数（hidden を除く）
    hidden_count: int  # 主チャンネルの BSS のうち hidden のものの数


@dataclass
class _Entry:
    band: str
    span: ChannelSpan
    ssid: bytes | None = field(repr=False)
    hidden: bool
    seen_ms: int
    ranges: tuple[tuple[int, int], ...]  # 占有する周波数の範囲（MHz）


def channel_range_mhz(band: str, channel: int, width_mhz: int = 20) -> tuple[int, int]:
    center = center_frequency_mhz(band, channel)
    return center - width_mhz // 2, center + width_mhz // 2


def span_ranges_mhz(band: str, span: ChannelSpan) -> tuple[tuple[int, int], ...]:
    return tuple(channel_range_mhz(band, center, width) for center, width in span.segments)


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


class BssTable:
    def __init__(self, ttl_ms: int = DEFAULT_TTL_MS, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        self._ttl_ms = ttl_ms
        self._max_entries = max_entries
        self._entries: OrderedDict[bytes, _Entry] = OrderedDict()  # 古い順

    def __len__(self) -> int:
        return len(self._entries)

    def update(self, bssid: bytes, band: str, span: ChannelSpan, ssid: bytes | None, hidden: bool, seen_ms: int) -> None:
        try:
            ranges = span_ranges_mhz(band, span)
        except ValueError:
            return  # その帯域にないチャンネル番号（壊れた IE など）は使わない
        self._entries.pop(bssid, None)
        self._entries[bssid] = _Entry(band, span, ssid, hidden, seen_ms, ranges)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def primary_of(self, bssid: bytes, band: str, now_ms: int) -> int | None:
        entry = self._entries.get(bssid)
        if entry is None or entry.band != band or now_ms - entry.seen_ms > self._ttl_ms:
            return None
        return entry.span.primary_channel

    def expire(self, now_ms: int) -> None:
        while self._entries:
            bssid, entry = next(iter(self._entries.items()))
            if now_ms - entry.seen_ms <= self._ttl_ms:
                break
            del self._entries[bssid]

    def summary(self, band: str, channel: int, now_ms: int) -> ChannelBssSummary:
        own = channel_range_mhz(band, channel)
        primary = overlap = hidden = 0
        ssids: set[bytes] = set()
        for entry in self._entries.values():
            if entry.band != band or now_ms - entry.seen_ms > self._ttl_ms:
                continue
            if entry.span.primary_channel == channel:
                primary += 1
                if entry.hidden:
                    hidden += 1
                elif entry.ssid is not None:
                    ssids.add(entry.ssid)
            elif any(_overlaps(own, segment) for segment in entry.ranges):
                overlap += 1
        return ChannelBssSummary(primary, overlap, len(ssids), hidden)
