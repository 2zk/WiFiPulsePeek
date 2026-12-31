"""受信の結果の記録（docs/design.md「構成」）。「受信と解析」から「集計と保存」へは、この記録だけを渡す。

受信の実装（sensor.py）と分けておき、集計、保存、serve、replay が受信の実装を読み込まずに済むようにする。
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from wpp.capture.plan import Step
from wpp.decode import DecodedFrame
from wpp.radio.models import Channel
from wpp.radio.survey import SurveySample


@dataclass(frozen=True)
class Dwell:
    """1回の受信（1 dwell）の結果。frames は窓に入った解析済みのフレーム。"""

    step: Step
    cycle: int
    started_ms: int  # 窓の始まり（切替完了、UTC の epoch ミリ秒）
    dwell_ms: float  # 実観測時間（切替完了から次の切替を始めるまで、monotonic で測る）
    switch_ms: float  # 切替と読み戻しにかかった時間
    guard_ms: int  # 周波数のないフレームに使った guard（使わなければ 0）
    drops: int
    frames: tuple[DecodedFrame, ...]
    discarded: dict[str, int] = field(default_factory=dict)  # before_window / other_frequency / guard
    survey: SurveySample | None = None


@dataclass(frozen=True)
class CycleReport:
    cycle: int
    started_ms: int
    planned_dwell_ms: int  # この巡で受信した単位の dwell の合計
    actual_ms: float  # 巡の実長（monotonic）
    dwells: int
    failed: int
    skipped: int  # バックオフ中か unsupported で飛ばした単位

    @property
    def overhead_ratio(self) -> float | None:
        """実長 / dwell 合計。目標は 1.30 以下。"""
        return self.actual_ms / self.planned_dwell_ms if self.planned_dwell_ms else None


@dataclass(frozen=True)
class SensorEvent:
    """状態の変化。detail には識別子（MAC、SSID、IF 名など）を入れない。"""

    code: str
    at_ms: int
    detail: dict[str, object] = field(default_factory=dict)


class SensorSink(Protocol):
    def dwell(self, dwell: Dwell) -> None: ...

    def cycle(self, report: CycleReport) -> None: ...

    def event(self, event: SensorEvent) -> None: ...

    def catalog(self, channels: Sequence[Channel], at_ms: int) -> None: ...
