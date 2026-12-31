"""時計の境界。

テストでは時間を自由に進められる偽物に差し替え、待ち時間なしで巡回やバックオフを確かめる。
"""

import time
from typing import Protocol


class Clock(Protocol):
    def monotonic(self) -> float:
        """経過時間の計測に使う単調増加の時刻（秒）。"""
        ...

    def now_ms(self) -> int:
        """記録に使う UTC の epoch ミリ秒。"""
        ...

    def sleep(self, seconds: float) -> None:
        """指定した秒数だけ待つ。0 以下なら待たない。"""
        ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)
