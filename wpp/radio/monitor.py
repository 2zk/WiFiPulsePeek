"""専用モニタ IF の作成と削除。

device generation ごとに1回作り、巡回中は維持する。削除するのは、このプロセスが作り、
名前・phy・ifindex がすべて一致することを確かめた IF だけ。
"""

import json
import re
import signal
import threading
from types import FrameType
from typing import Self

from wpp.commands import CommandError, CommandRunner
from wpp.radio.devices import parse_iw_dev
from wpp.radio.models import Device, MonitorIdentity, RouteSnapshot
from wpp.radio.routes import RouteChangedError, RouteGuard, RouteGuardError

DEFAULT_MONITOR_NAME = "wppmon0"  # ほかのツールの IF と重なりにくい名前
_VALID_NAME = re.compile(r"[a-z][a-z0-9]{0,14}")


class MonitorError(RuntimeError):
    pass


class MonitorInterrupted(MonitorError):
    """SIGINT / SIGTERM を受けた。cleanup の後も中断として終える。"""

    def __init__(self, signum: int) -> None:
        super().__init__("シグナルを受けたため中断した")
        self.signum = signum

    @property
    def exit_code(self) -> int:
        return 128 + self.signum


class MonitorCleanupError(MonitorError):
    """モニタ IF の削除、または cleanup 後の route 確認に失敗した（停止の対象）。"""


class MonitorInterface:
    def __init__(
        self,
        runner: CommandRunner,
        route_guard: RouteGuard,
        device: Device,
        name: str = DEFAULT_MONITOR_NAME,
    ) -> None:
        if not _VALID_NAME.fullmatch(name):
            raise ValueError("モニタ IF の名前が不正")
        self._runner = runner
        self._route_guard = route_guard
        self._device = device
        self._name = name
        self._identity: MonitorIdentity | None = None
        self._route_before: RouteSnapshot | None = None
        self._previous_handlers: dict[int, object] = {}

    @property
    def name(self) -> str:
        if self._identity is None:
            raise MonitorError("モニタ IF はまだ作られていない")
        return self._identity.name

    def __enter__(self) -> Self:
        self._route_before = self._route_guard.snapshot()
        try:
            wireless = parse_iw_dev(self._runner.run(("iw", "dev")).stdout)
        except CommandError as error:
            raise MonitorError("管理用の phy を判定できない") from error
        management_phys = {entry.phy for entry in wireless if entry.name in self._route_before.interfaces}
        if self._device.interface in self._route_before.interfaces or self._device.phy in management_phys:
            raise MonitorError("管理用の IF または phy はモニタモードにできない")
        if self._read_identity(self._name) is not None:
            raise MonitorError("同じ名前の IF がすでにある")
        try:
            self._runner.run((
                "iw", "phy", self._device.phy, "interface", "add", self._name,
                "type", "monitor", "flags", "fcsfail",
            ))
            identity = self._read_identity(self._name)
            if identity is None or identity.phy != self._device.phy or identity.ifindex <= 0:
                # 確かめられない IF は自分のものと断定できないので、削除もしない
                raise MonitorError("作成したモニタ IF を確認できない")
            self._identity = identity
            self._install_signal_handlers()
            self._runner.run(("ip", "link", "set", self._name, "up"))
            self._route_guard.assert_unchanged(self._route_before)
            return self
        except (CommandError, MonitorError, RouteGuardError) as error:
            try:
                self.cleanup()
            except RouteChangedError:
                self._restore_signal_handlers()
                raise
            except (MonitorError, RouteGuardError) as cleanup_error:
                self._restore_signal_handlers()
                raise MonitorCleanupError("モニタ IF の cleanup に失敗した") from cleanup_error
            self._restore_signal_handlers()
            if isinstance(error, (MonitorError, RouteGuardError)):
                raise
            raise MonitorError("モニタ IF を作成できない") from error

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        try:
            self.cleanup()
        except RouteChangedError:
            raise
        except (MonitorError, RouteGuardError):
            if isinstance(exc, MonitorInterrupted):
                return  # 中断の終了状態を優先する
            raise
        finally:
            self._restore_signal_handlers()

    def check_route(self) -> None:
        """作成時から default route が変わっていないか確かめる（巡回のサイクルごとに呼ぶ）。"""
        if self._route_before is None:
            raise MonitorError("モニタ IF はまだ作られていない")
        self._route_guard.assert_unchanged(self._route_before)

    def is_present(self) -> bool:
        """作成したモニタ IF が、名前・phy・ifindex とも同じまま残っているか（NIC の抜去の判定に使う）。"""
        identity = self._identity
        return identity is not None and self._read_identity(identity.name) == identity

    def cleanup(self) -> None:
        identity, self._identity = self._identity, None
        cleanup_error: MonitorError | None = None
        if identity is not None and self._read_identity(identity.name) == identity:
            try:
                self._runner.run(("ip", "link", "set", identity.name, "down"))
                self._runner.run(("iw", "dev", identity.name, "del"))
            except CommandError as error:
                cleanup_error = MonitorError("作成したモニタ IF を削除できない")
                cleanup_error.__cause__ = error
        route_error: RouteGuardError | None = None
        if self._route_before is not None:
            try:
                self._route_guard.assert_unchanged(self._route_before)
            except RouteChangedError:
                raise
            except RouteGuardError as error:
                route_error = error
        if cleanup_error is not None or route_error is not None:
            raise MonitorCleanupError("モニタ IF の cleanup に失敗した") from (cleanup_error or route_error)

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for signum in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, self._signal_handler)

    def _restore_signal_handlers(self) -> None:
        for signum, handler in self._previous_handlers.items():
            signal.signal(signum, handler)
        self._previous_handlers.clear()

    @staticmethod
    def _signal_handler(signum: int, _frame: FrameType | None) -> None:
        raise MonitorInterrupted(signum)

    def _read_identity(self, name: str) -> MonitorIdentity | None:
        try:
            details = self._runner.run(("iw", "dev", name, "info")).stdout
        except CommandError:
            return None
        phy = ""
        for line in details.splitlines():
            fields = line.strip().split()
            if len(fields) == 2 and fields[0] == "wiphy":
                phy = "phy" + fields[1]
        try:
            links = json.loads(self._runner.run(("ip", "-j", "link", "show", "dev", name)).stdout)
            ifindex = int(links[0]["ifindex"])
        except (CommandError, ValueError, KeyError, IndexError, TypeError):
            return None
        return MonitorIdentity(name, phy, ifindex)
