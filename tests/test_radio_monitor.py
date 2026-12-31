import signal
import unittest
from unittest.mock import Mock, call, patch

from tests.support import DOC_MAC, MANAGEMENT_ROUTE, ScriptedRunner, StaticRouteGuard, iw_dev_output
from wpp.commands import CommandError, CommandResult
from wpp.radio.models import Device, RouteSnapshot
from wpp.radio.monitor import (
    DEFAULT_MONITOR_NAME,
    MonitorCleanupError,
    MonitorError,
    MonitorInterface,
    MonitorInterrupted,
)
from wpp.radio.routes import RouteChangedError, RouteSnapshotError

NAME = DEFAULT_MONITOR_NAME
DEVICE = Device("wlan1", "phy1", "rtw88_8821au", "1-2", "2357:0120")
ADD = ("iw", "phy", "phy1", "interface", "add", NAME, "type", "monitor", "flags", "fcsfail")
INFO = ("iw", "dev", NAME, "info")
LINK = ("ip", "-j", "link", "show", "dev", NAME)
UP = ("ip", "link", "set", NAME, "up")
DOWN = ("ip", "link", "set", NAME, "down")
DELETE = ("iw", "dev", NAME, "del")
OK = CommandResult("")
MISSING = CommandError(INFO, "失敗", returncode=237, stderr="command failed: No such device (-19)")


def info(phy_number: int = 1) -> CommandResult:
    return CommandResult(f"Interface {NAME}\n\tifindex 41\n\twdev 0x100000002\n\taddr {DOC_MAC}\n\ttype monitor\n\twiphy {phy_number}\n")


def link(ifindex: int = 41) -> CommandResult:
    return CommandResult(f'[{{"ifindex":{ifindex},"ifname":"{NAME}"}}]')


def runner_for(
    *,
    up: CommandResult | Exception = OK,
    delete: CommandResult | Exception = OK,
    infos: list | None = None,
    links: list | None = None,
    wireless: str | None = None,
) -> ScriptedRunner:
    return ScriptedRunner({
        ("iw", "dev"): CommandResult(wireless or iw_dev_output(("phy1", "wlan1", "managed"))),
        INFO: infos if infos is not None else [MISSING, info(), info()],
        LINK: links if links is not None else [link(), link()],
        ADD: OK,
        UP: up,
        DOWN: OK,
        DELETE: delete,
    })


class MonitorLifecycleTest(unittest.TestCase):
    def test_creates_keeps_and_deletes_owned_interface(self) -> None:
        runner = runner_for()
        guard = StaticRouteGuard()
        with MonitorInterface(runner, guard, DEVICE) as monitor:
            self.assertEqual(monitor.name, NAME)
            self.assertIn(ADD, runner.calls)
            self.assertIn(UP, runner.calls)
            self.assertNotIn(DELETE, runner.calls)
            monitor.check_route()
        self.assertEqual(runner.calls[-2:], [DOWN, DELETE])
        # 作成前、作成後、check_route、cleanup 後の4回
        self.assertEqual(guard.snapshot_calls, 4)

    def test_name_and_route_check_require_creation(self) -> None:
        monitor = MonitorInterface(ScriptedRunner(), StaticRouteGuard(), DEVICE)
        with self.assertRaises(MonitorError):
            monitor.name
        with self.assertRaises(MonitorError):
            monitor.check_route()

    def test_check_route_detects_change(self) -> None:
        guard = StaticRouteGuard(MANAGEMENT_ROUTE, MANAGEMENT_ROUTE, RouteSnapshot(("wlan1",)))
        runner = runner_for()
        with self.assertRaises(RouteChangedError):
            with MonitorInterface(runner, guard, DEVICE) as monitor:
                monitor.check_route()
        self.assertIn(DELETE, runner.calls)

    def test_invalid_names_are_rejected(self) -> None:
        for name in ("", "wpp mon", "x" * 16, "../x", "Wpp0", "0wpp"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                MonitorInterface(ScriptedRunner(), StaticRouteGuard(), DEVICE, name=name)


class MonitorCreationSafetyTest(unittest.TestCase):
    def test_existing_interface_with_same_name_is_neither_used_nor_deleted(self) -> None:
        runner = runner_for(infos=[info()], links=[link(99)])
        with self.assertRaisesRegex(MonitorError, "すでにある"):
            MonitorInterface(runner, StaticRouteGuard(), DEVICE).__enter__()
        self.assertNotIn(ADD, runner.calls)
        self.assertNotIn(DELETE, runner.calls)

    def test_management_interface_and_phy_are_refused(self) -> None:
        scenarios = {
            "same interface": (Device("wlan1", "phy1"), RouteSnapshot(("wlan1",)), iw_dev_output(("phy1", "wlan1", "managed"))),
            "same phy": (
                Device("wlan9", "phy1"),
                RouteSnapshot(("wlan1",)),
                iw_dev_output(("phy1", "wlan1", "managed"), ("phy1", "wlan9", "managed")),
            ),
        }
        for label, (device, route, wireless) in scenarios.items():
            with self.subTest(case=label):
                runner = runner_for(wireless=wireless)
                with self.assertRaisesRegex(MonitorError, "管理用"):
                    MonitorInterface(runner, StaticRouteGuard(route), device).__enter__()
                self.assertNotIn(ADD, runner.calls)

    def test_inventory_failure_is_sanitized(self) -> None:
        runner = ScriptedRunner({("iw", "dev"): CommandError(("iw", "dev"), "失敗", returncode=1, stderr="SSID private 192.0.2.1")})
        with self.assertRaises(MonitorError) as caught:
            MonitorInterface(runner, StaticRouteGuard(), DEVICE).__enter__()
        self.assertEqual(str(caught.exception), "管理用の phy を判定できない")

    def test_route_snapshot_failure_before_creation_propagates(self) -> None:
        runner = ScriptedRunner()
        guard = StaticRouteGuard(RouteSnapshotError("管理用の default route を判定できない"))
        with self.assertRaises(RouteSnapshotError):
            MonitorInterface(runner, guard, DEVICE).__enter__()
        self.assertEqual(runner.calls, [])

    def test_up_failure_deletes_verified_interface(self) -> None:
        runner = runner_for(up=CommandError(UP, "失敗", returncode=2, stderr="RTNETLINK answers 192.0.2.10"))
        with self.assertRaisesRegex(MonitorError, "作成できない") as caught:
            MonitorInterface(runner, StaticRouteGuard(), DEVICE).__enter__()
        self.assertNotIn("192.0.2.10", str(caught.exception))
        self.assertIn(DOWN, runner.calls)
        self.assertIn(DELETE, runner.calls)

    def test_unverified_interface_is_not_deleted(self) -> None:
        scenarios = {
            "ifindex unreadable": dict(links=[CommandResult("not-json")]),
            "phy mismatch": dict(infos=[MISSING, info(phy_number=5)]),
        }
        for label, overrides in scenarios.items():
            with self.subTest(case=label):
                runner = runner_for(**overrides)
                with self.assertRaisesRegex(MonitorError, "確認できない"):
                    MonitorInterface(runner, StaticRouteGuard(), DEVICE).__enter__()
                self.assertNotIn(DOWN, runner.calls)
                self.assertNotIn(DELETE, runner.calls)

    def test_route_change_after_creation_cleans_up_and_is_fatal(self) -> None:
        runner = runner_for()
        guard = StaticRouteGuard(MANAGEMENT_ROUTE, RouteSnapshot(("wlan1",)))
        with self.assertRaises(RouteChangedError):
            MonitorInterface(runner, guard, DEVICE).__enter__()
        self.assertIn(DELETE, runner.calls)

    def test_route_change_wins_over_cleanup_failure(self) -> None:
        runner = runner_for(
            up=CommandError(UP, "失敗", returncode=2),
            delete=CommandError(DELETE, "失敗", returncode=2),
        )
        guard = StaticRouteGuard(MANAGEMENT_ROUTE, RouteSnapshot(("wlan1",)))
        with self.assertRaises(RouteChangedError):
            MonitorInterface(runner, guard, DEVICE).__enter__()
        self.assertEqual(runner.calls.count(DELETE), 1)

    def test_cleanup_failure_is_wrapped_and_not_retried(self) -> None:
        runner = runner_for(
            up=CommandError(UP, "失敗", returncode=2),
            delete=CommandError(DELETE, "失敗", returncode=2, stderr="private details"),
        )
        monitor = MonitorInterface(runner, StaticRouteGuard(), DEVICE)
        with self.assertRaises(MonitorCleanupError) as caught:
            monitor.__enter__()
        self.assertNotIn("private details", str(caught.exception))
        monitor.cleanup()
        self.assertEqual(runner.calls.count(DELETE), 1)


class MonitorCleanupTest(unittest.TestCase):
    def test_reused_name_with_other_identity_is_not_deleted(self) -> None:
        scenarios = {
            "other ifindex": dict(links=[link(41), link(42)]),
            "other phy": dict(infos=[MISSING, info(), info(phy_number=9)]),
        }
        for label, overrides in scenarios.items():
            with self.subTest(case=label):
                runner = runner_for(**overrides)
                with MonitorInterface(runner, StaticRouteGuard(), DEVICE):
                    pass
                self.assertNotIn(DOWN, runner.calls)
                self.assertNotIn(DELETE, runner.calls)

    def test_removed_nic_needs_no_deletion(self) -> None:
        runner = runner_for(infos=[MISSING, info(), MISSING])
        with MonitorInterface(runner, StaticRouteGuard(), DEVICE):
            pass
        self.assertNotIn(DELETE, runner.calls)

    def test_route_snapshot_failure_during_cleanup_is_fatal(self) -> None:
        runner = runner_for()
        guard = StaticRouteGuard(MANAGEMENT_ROUTE, MANAGEMENT_ROUTE, RouteSnapshotError("管理用の default route を判定できない"))
        with self.assertRaises(MonitorCleanupError):
            with MonitorInterface(runner, guard, DEVICE):
                pass
        self.assertIn(DELETE, runner.calls)


class MonitorSignalTest(unittest.TestCase):
    def test_signal_cleans_up_restores_handlers_and_keeps_exit_code(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum):
                runner = runner_for()
                previous = {signal.SIGINT: object(), signal.SIGTERM: object()}
                signal_mock = Mock()
                with patch("wpp.radio.monitor.signal.getsignal", side_effect=previous.__getitem__), \
                        patch("wpp.radio.monitor.signal.signal", signal_mock):
                    with self.assertRaises(MonitorInterrupted) as caught:
                        with MonitorInterface(runner, StaticRouteGuard(), DEVICE):
                            MonitorInterface._signal_handler(signum, None)
                self.assertEqual(caught.exception.exit_code, 128 + signum)
                self.assertIn(DELETE, runner.calls)
                signal_mock.assert_has_calls([
                    call(signal.SIGINT, previous[signal.SIGINT]),
                    call(signal.SIGTERM, previous[signal.SIGTERM]),
                ])

    def test_interrupt_is_kept_even_if_cleanup_fails(self) -> None:
        runner = runner_for(delete=CommandError(DELETE, "失敗", returncode=2))
        with patch("wpp.radio.monitor.signal.getsignal", return_value=None), \
                patch("wpp.radio.monitor.signal.signal"):
            with self.assertRaises(MonitorInterrupted):
                with MonitorInterface(runner, StaticRouteGuard(), DEVICE):
                    MonitorInterface._signal_handler(signal.SIGTERM, None)

    def test_handlers_are_restored_after_normal_exit(self) -> None:
        before = signal.getsignal(signal.SIGINT)
        with MonitorInterface(runner_for(), StaticRouteGuard(), DEVICE):
            self.assertIsNot(signal.getsignal(signal.SIGINT), before)
        self.assertIs(signal.getsignal(signal.SIGINT), before)


if __name__ == "__main__":
    unittest.main()
