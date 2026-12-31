"""pcap ファイル（libpcap の古い形式）の読み書き。replay とテストに使う。

対象は radiotap 付きの 802.11（LINKTYPE_IEEE802_11_RADIOTAP、127）だけ。pcapng は扱わない。
"""

import struct
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

LINKTYPE_IEEE802_11_RADIOTAP = 127
_MAGIC_US = 0xA1B2C3D4
_MAGIC_NS = 0xA1B23C4D
_GLOBAL = struct.Struct("IHHiIII")
_RECORD = struct.Struct("IIII")
_MAX_CAPTURE = 262_144


class PcapError(ValueError):
    pass


def read_pcap(path: Path) -> Iterator[tuple[int, bytes]]:
    """(受信時刻 ns（UTC）, radiotap 付きのフレーム) を順に返す。"""
    with path.open("rb") as stream:
        yield from _read(stream)


def _read(stream: BinaryIO) -> Iterator[tuple[int, bytes]]:
    header = stream.read(_GLOBAL.size)
    if len(header) < _GLOBAL.size:
        raise PcapError("pcap のヘッダが短い")
    for order in ("<", ">"):
        magic = struct.unpack(order + "I", header[:4])[0]
        if magic in (_MAGIC_US, _MAGIC_NS):
            break
    else:
        raise PcapError("pcap（libpcap の形式）ではない。pcapng は扱わない")
    scale = 1 if magic == _MAGIC_NS else 1000
    _, _, _, _, _, _, linktype = struct.unpack(order + _GLOBAL.format, header)
    if linktype & 0x0FFFFFFF != LINKTYPE_IEEE802_11_RADIOTAP:
        raise PcapError(f"radiotap 付きの 802.11（linktype 127）ではない: {linktype & 0x0FFFFFFF}")
    record = struct.Struct(order + _RECORD.format)
    while True:
        raw = stream.read(record.size)
        if not raw:
            return
        if len(raw) < record.size:
            raise PcapError("pcap のレコードが途中で終わっている")
        seconds, fraction, captured, _original = record.unpack(raw)
        if captured > _MAX_CAPTURE:
            raise PcapError("pcap のレコードが大きすぎる")
        data = stream.read(captured)
        if len(data) < captured:
            raise PcapError("pcap のレコードが途中で終わっている")
        yield seconds * 1_000_000_000 + fraction * scale, data


def write_pcap(path: Path, packets: Iterable[tuple[int, bytes]]) -> None:
    """(受信時刻 ns, フレーム) の並びを、ナノ秒精度の pcap に書く。"""
    with path.open("wb") as stream:
        stream.write(struct.pack("<" + _GLOBAL.format, _MAGIC_NS, 2, 4, 0, 0, _MAX_CAPTURE, LINKTYPE_IEEE802_11_RADIOTAP))
        for stamp_ns, data in packets:
            seconds, nanoseconds = divmod(stamp_ns, 1_000_000_000)
            stream.write(struct.pack("<" + _RECORD.format, seconds, nanoseconds, len(data), len(data)))
            stream.write(data)
