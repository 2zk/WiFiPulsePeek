"""指標やチャンネルが取得できるかどうかの状態（docs/design.md「識別子とプライバシー」）。"""

from enum import StrEnum


class Availability(StrEnum):
    SUPPORTED = "supported"  # 実測値を取得できる
    UNSUPPORTED = "unsupported"  # ハードウェア・driver・規制が提供しない
    UNAVAILABLE = "unavailable"  # 一時的な失敗、または対象期間に値がない
    NOT_TESTED = "not_tested"  # まだ確かめていない
