"""管理用 default route の監視。"""

import json

from wpp.commands import CommandError, CommandRunner
from wpp.radio.models import RouteSnapshot


class RouteGuardError(RuntimeError):
    pass


class RouteSnapshotError(RouteGuardError):
    """default route を読み取れない（再試行の対象）。"""


class RouteChangedError(RouteGuardError):
    """default route が変わった（停止の対象）。"""


class RouteGuard:
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def snapshot(self) -> RouteSnapshot:
        try:
            routes = json.loads(self._runner.run(("ip", "-j", "route", "show", "default")).stdout)
        except (CommandError, ValueError) as error:
            raise RouteSnapshotError("管理用の default route を判定できない") from error
        if not isinstance(routes, list):
            raise RouteSnapshotError("管理用の default route を判定できない")
        interfaces = tuple(sorted({
            route["dev"] for route in routes if isinstance(route, dict) and route.get("dev")
        }))
        if not interfaces:
            raise RouteSnapshotError("管理用の default route を判定できない")
        # 順序だけの違いは同じとみなし、gateway・metric・table の変化は検出する
        entries = tuple(sorted(
            json.dumps(route, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            for route in routes if isinstance(route, dict)
        ))
        return RouteSnapshot(interfaces, entries)

    def assert_unchanged(self, before: RouteSnapshot) -> None:
        if self.snapshot() != before:
            raise RouteChangedError("管理用の default route が変わったため中止する")
