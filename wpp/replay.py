"""wpp replay: pcap を読み、sensor と同じ集計をして observation を JSONL で出す。

pcap には巡回の記録がないので、radiotap の周波数と受信時刻から dwell を再現する。

- 同じ周波数が続く間を1つの dwell とする。周波数のないフレームは、その時の dwell に入れる。
- 切替の直後（STRAGGLER_MS の間）に届いた前の dwell の周波数のフレームは、前のチャンネルの残りとして捨てる
  （sensor の窓と同じ考え方。docs/design.md「受信とフレームの帰属」）。
- dwell の長さは、最初のフレームから次の dwell の最初のフレームまで（最後の dwell は最後のフレームまで）。
  切替の時間や drops は pcap からはわからないので 0 にする。
- 受信した幅は pcap からわからないので --width で与える。80 なら、5/6GHz はまとまりの観測として集計する。
"""

import argparse
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from wpp.capture.pcap import PcapError, read_pcap
from wpp.capture.plan import WIDE_BANDS, Step, Unit
from wpp.capture.dwell import Dwell
from wpp.config import SamplingConfig
from wpp.decode import DecodedFrame, decode_frame
from wpp.radio.channels import band_of, bonded_center_channel, bonded_channels, center_frequency_mhz, channel_of
from wpp.radio.models import Channel
from wpp.output import JsonLinesWriter, SensorOutput

STRAGGLER_MS = 500


def step_for(frequency_mhz: int, width_mhz: int, sampling: SamplingConfig) -> Step | None:
    band = band_of(frequency_mhz)
    channel = channel_of(band, frequency_mhz) if band is not None else None
    if band is None or channel is None:
        return None
    primary = Channel(band, channel, frequency_mhz)
    dwell_ms = sampling.dwell_ms(band)
    center = bonded_center_channel(band, channel, width_mhz) if band in WIDE_BANDS and width_mhz != 20 else None
    if center is None:
        return Step(Unit(band, 20, channel, (primary,)), primary, dwell_ms)
    members = tuple(
        primary if number == channel else Channel(band, number, center_frequency_mhz(band, number))
        for number in bonded_channels(center, width_mhz)
    )
    return Step(Unit(band, width_mhz, center, members), primary, dwell_ms)


@dataclass
class _Building:
    frequency_mhz: int
    started_ns: int
    last_ns: int
    frames: list[DecodedFrame] = field(default_factory=list)
    discarded: Counter = field(default_factory=Counter)


def reconstruct_dwells(
    packets: Iterable[tuple[int, bytes]], width_mhz: int = 20, sampling: SamplingConfig | None = None,
) -> Iterator[Dwell]:
    sampling = sampling or SamplingConfig()
    current: _Building | None = None
    previous_mhz: int | None = None
    first_mhz: int | None = None
    cycle = 0

    def finish(building: _Building, ended_ns: int) -> Dwell | None:
        step = step_for(building.frequency_mhz, width_mhz, sampling)
        if step is None:
            return None  # 対象の帯域でない周波数
        return Dwell(
            step=step, cycle=cycle, started_ms=building.started_ns // 1_000_000,
            dwell_ms=(ended_ns - building.started_ns) / 1_000_000, switch_ms=0.0, guard_ms=0, drops=0,
            frames=tuple(building.frames), discarded=dict(building.discarded), survey=None,
        )

    for stamp_ns, data in packets:
        frame = decode_frame(data)
        frequency = frame.frequency_mhz
        if current is None:
            if frequency is None:
                continue  # 最初の dwell が始まる前の、周波数のないフレーム
            current = _Building(frequency, stamp_ns, stamp_ns)
            first_mhz = frequency
        elif frequency is not None and frequency != current.frequency_mhz:
            if frequency == previous_mhz and (stamp_ns - current.started_ns) / 1_000_000 < STRAGGLER_MS:
                current.discarded["other_frequency"] += 1
                current.last_ns = stamp_ns
                continue
            dwell = finish(current, stamp_ns)
            if dwell is not None:
                yield dwell
            previous_mhz = current.frequency_mhz
            if frequency == first_mhz:
                cycle += 1
            current = _Building(frequency, stamp_ns, stamp_ns)
        current.frames.append(frame)
        current.last_ns = stamp_ns
    if current is not None:
        dwell = finish(current, current.last_ns)
        if dwell is not None:
            yield dwell


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("pcap", type=Path, help="radiotap 付きの 802.11 の pcap（libpcap の形式）")
    parser.add_argument("--width", type=int, choices=(20, 80), default=20,
                        help="5/6GHz を受信したときの幅（既定: 20）。80 なら 80MHz のまとまりとして集計する")


def handle(args: argparse.Namespace) -> int:
    output = SensorOutput([JsonLinesWriter(sys.stdout)])
    try:
        for dwell in reconstruct_dwells(read_pcap(args.pcap), args.width):
            output.dwell(dwell)
            output.flush()
    except (PcapError, OSError) as error:
        print(f"wpp replay: {error}", file=sys.stderr)
        return 1
    return 0
