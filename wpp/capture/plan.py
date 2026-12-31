"""巡回の計画。1巡で受信する単位と順序を決める（docs/design.md「チャンネル巡回」）。

- 2.4GHz: 20MHz のチャンネルを1つずつ（ch14 を除く）。
- 5/6GHz: 受信幅が 80MHz なら、80MHz のまとまりの 20MHz を1つずつ主チャンネルにして、毎巡すべて受信する。
  同じまとまりは続けて受信する（中心周波数が変わらないので、切替が軽くて済む）。まとまりの 20MHz が
  すべて使えるときだけまとまりにし、disabled を含むまとまりは、使えるチャンネルを 20MHz で1つずつ受信する。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from wpp.config import SamplingConfig
from wpp.radio.channels import bonded_center_channel, bonded_channels, center_frequency_mhz
from wpp.radio.models import Channel

BANDS = ("2ghz", "5ghz", "6ghz")
WIDE_BANDS = ("5ghz", "6ghz")
# 巡回も表示もしないチャンネル。ch14 は使われておらず、誤検出のフレームしか受からない（docs/hardware.md）
EXCLUDED_CHANNELS = frozenset({("2ghz", 14)})


@dataclass(frozen=True)
class Unit:
    """同じ中心周波数で受信する単位。20MHz なら members は1つ。"""

    band: str
    width_mhz: int
    center_channel: int
    members: tuple[Channel, ...]  # 主チャンネルの候補（周波数の順）

    @property
    def key(self) -> tuple[str, int, int]:
        """バックオフや unsupported の判定に使う識別子。"""
        return (self.band, self.center_channel, self.width_mhz)

    @property
    def center_mhz(self) -> int:
        return center_frequency_mhz(self.band, self.center_channel)


@dataclass(frozen=True)
class Step:
    """1回の受信。channel は主チャンネル。"""

    unit: Unit
    channel: Channel
    dwell_ms: int

    @property
    def width_mhz(self) -> int:
        return self.unit.width_mhz

    @property
    def center_mhz(self) -> int:
        return self.unit.center_mhz

    @property
    def channels(self) -> tuple[int, ...]:
        """受信する範囲に含まれる 20MHz のチャンネル番号。"""
        return tuple(member.channel for member in self.unit.members)


class CyclePlanner:
    def __init__(self, catalog: Sequence[Channel], sampling: SamplingConfig, bands: Sequence[str] = BANDS) -> None:
        self._sampling = sampling
        self.units: tuple[Unit, ...] = tuple(self._build_units(catalog, sampling.width_mhz, bands))

    def steps(self) -> list[Step]:
        """1巡の受信の並び。どの 20MHz も、1巡に1回ずつ主チャンネルになる。"""
        return [Step(unit, member, self._sampling.dwell_ms(unit.band)) for unit in self.units for member in unit.members]

    @staticmethod
    def _build_units(catalog: Sequence[Channel], width_mhz: int, bands: Sequence[str]) -> list[Unit]:
        units: list[Unit] = []
        for band in BANDS:
            if band not in bands:
                continue
            usable = sorted(
                (item for item in catalog
                 if item.band == band and not item.disabled and (band, item.channel) not in EXCLUDED_CHANNELS),
                key=lambda item: item.frequency_mhz,
            )
            if band not in WIDE_BANDS or width_mhz == 20:
                units += [Unit(band, 20, item.channel, (item,)) for item in usable]
                continue
            by_number = {item.channel: item for item in usable}
            done: set[int] = set()
            for item in usable:
                if item.channel in done:
                    continue
                center = bonded_center_channel(band, item.channel, width_mhz)
                numbers = bonded_channels(center, width_mhz) if center is not None else []
                if numbers and all(number in by_number for number in numbers):
                    units.append(Unit(band, width_mhz, center, tuple(by_number[number] for number in numbers)))
                    done.update(numbers)
                else:
                    units.append(Unit(band, 20, item.channel, (item,)))
                    done.add(item.channel)
        return units
