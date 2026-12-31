import tempfile
import unittest
from pathlib import Path

from tests.support import ScriptedRunner, StaticRouteGuard, iw_dev_output, make_sysfs
from wpp.commands import CommandError, CommandResult
from wpp.radio.devices import (
    DeviceDiscoverer,
    DeviceDiscoveryError,
    DeviceSelector,
    parse_iw_dev,
    read_driver,
    read_usb_attributes,
)
from wpp.radio.models import RouteSnapshot
from wpp.radio.routes import RouteSnapshotError

T2U = ("1-2", "2357:0120", "rtw88_8821au")
TXE = ("1-3", "35bc:0102", "rtw89_8852cu")
NOT_CONNECTED = CommandResult("Not connected.\n")


class DeviceDiscovererTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sysfs = Path(self._tmp.name)

    def discover(
        self,
        selector: DeviceSelector,
        entries: list[tuple[str, str, str]],
        links: dict[str, CommandResult | Exception],
        route_guard: StaticRouteGuard | None = None,
    ):
        responses: dict = {("iw", "dev"): CommandResult(iw_dev_output(*entries))}
        responses.update({("iw", "dev", name, "link"): value for name, value in links.items()})
        runner = ScriptedRunner(responses)
        discoverer = DeviceDiscoverer(runner, route_guard or StaticRouteGuard(), self.sysfs)
        return discoverer.discover(selector), runner

    def test_selects_by_driver(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U, "wlan1": TXE})
        device, _ = self.discover(
            DeviceSelector(driver="rtw89_8852cu"),
            [("phy0", "wlan0", "managed"), ("phy1", "wlan1", "managed")],
            {"wlan1": NOT_CONNECTED},
        )
        self.assertEqual((device.interface, device.phy, device.driver), ("wlan1", "phy1", "rtw89_8852cu"))
        self.assertEqual((device.usb_path, device.usb_id), ("1-3", "35bc:0102"))

    def test_selects_by_usb_path(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U, "wlan1": TXE})
        device, _ = self.discover(
            DeviceSelector(usb_path="1-2"),
            [("phy0", "wlan0", "managed"), ("phy1", "wlan1", "managed")],
            {"wlan0": NOT_CONNECTED},
        )
        self.assertEqual(device.interface, "wlan0")

    def test_excludes_unsafe_interfaces(self) -> None:
        same_driver = ("1-9", "2357:0120", "rtw88_8821au")
        make_sysfs(self.sysfs, {
            "wlan0": ("1-4", "2357:0120", "rtw88_8821au"),  # default route を持つ
            "wlan1": ("1-5", "2357:0120", "rtw88_8821au"),  # wlan0 と同じ phy
            "wlan2": ("1-6", "2357:0120", "rtw88_8821au"),  # SSID に接続中
            "wlan3": same_driver,  # 安全に使える
            "wlan4": ("1-7", "2357:0120", "rtw88_8821au"),  # AP モード
        })
        device, runner = self.discover(
            DeviceSelector(driver="rtw88_8821au"),
            [("phy0", "wlan0", "managed"), ("phy0", "wlan1", "managed"), ("phy2", "wlan2", "managed"),
             ("phy3", "wlan3", "managed"), ("phy4", "wlan4", "AP")],
            {"wlan2": CommandResult(f"Connected to 00:00:5e:00:53:02 (on wlan2)\n"), "wlan3": NOT_CONNECTED},
            StaticRouteGuard(RouteSnapshot(("enp1s0", "wlan0"))),
        )
        self.assertEqual(device.interface, "wlan3")
        for name in ("wlan0", "wlan1", "wlan4"):
            self.assertNotIn(("iw", "dev", name, "link"), runner.calls)

    def test_link_check_failure_is_treated_as_connected(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U})
        link = ("iw", "dev", "wlan0", "link")
        with self.assertRaisesRegex(DeviceDiscoveryError, "見つからない"):
            self.discover(
                DeviceSelector(driver="rtw88_8821au"),
                [("phy0", "wlan0", "managed")],
                {"wlan0": CommandError(link, "失敗", returncode=1)},
            )

    def test_multiple_matches_fail_closed(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U, "wlan1": ("1-8", "2357:0120", "rtw88_8821au")})
        with self.assertRaisesRegex(DeviceDiscoveryError, "複数"):
            self.discover(
                DeviceSelector(driver="rtw88_8821au"),
                [("phy0", "wlan0", "managed"), ("phy1", "wlan1", "managed")],
                {"wlan0": NOT_CONNECTED, "wlan1": NOT_CONNECTED},
            )

    def test_no_match(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U})
        with self.assertRaisesRegex(DeviceDiscoveryError, "見つからない"):
            self.discover(DeviceSelector(driver="rtw89_8852cu"), [("phy0", "wlan0", "managed")], {})

    def test_refuses_phy_with_another_monitor_interface(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U, "wifimon0": (None, None, None)})
        with self.assertRaisesRegex(DeviceDiscoveryError, "別のモニタ IF"):
            self.discover(
                DeviceSelector(driver="rtw88_8821au"),
                [("phy0", "wlan0", "managed"), ("phy0", "wifimon0", "monitor")],
                {"wlan0": NOT_CONNECTED},
            )

    def test_monitor_on_other_phy_does_not_block(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U, "wlan1": TXE, "wifimon0": (None, None, None)})
        device, _ = self.discover(
            DeviceSelector(driver="rtw89_8852cu"),
            [("phy0", "wlan0", "managed"), ("phy0", "wifimon0", "monitor"), ("phy1", "wlan1", "managed")],
            {"wlan1": NOT_CONNECTED},
        )
        self.assertEqual(device.interface, "wlan1")

    def test_rediscovery_follows_new_name_and_phy(self) -> None:
        make_sysfs(self.sysfs, {"wlan0": T2U})
        before, _ = self.discover(DeviceSelector(usb_path="1-2"), [("phy0", "wlan0", "managed")], {"wlan0": NOT_CONNECTED})
        other = Path(self._tmp.name) / "after"
        make_sysfs(other, {"wlx0": T2U})
        self.sysfs = other
        after, _ = self.discover(DeviceSelector(usb_path="1-2"), [("phy4", "wlx0", "managed")], {"wlx0": NOT_CONNECTED})
        self.assertEqual((before.interface, before.phy), ("wlan0", "phy0"))
        self.assertEqual((after.interface, after.phy), ("wlx0", "phy4"))

    def test_iw_failure_is_sanitized(self) -> None:
        runner = ScriptedRunner({("iw", "dev"): CommandError(("iw", "dev"), "失敗", returncode=1, stderr="addr 00:00:5e:00:53:01")})
        with self.assertRaises(DeviceDiscoveryError) as caught:
            DeviceDiscoverer(runner, StaticRouteGuard(), self.sysfs).discover(DeviceSelector(driver="x"))
        self.assertEqual(str(caught.exception), "観測 NIC の状態を取得できない")

    def test_route_failure_becomes_discovery_error(self) -> None:
        guard = StaticRouteGuard(RouteSnapshotError("管理用の default route を判定できない"))
        with self.assertRaises(DeviceDiscoveryError):
            DeviceDiscoverer(ScriptedRunner(), guard, self.sysfs).discover(DeviceSelector(driver="x"))


class DeviceSelectorTest(unittest.TestCase):
    def test_exactly_one_criterion_is_required(self) -> None:
        with self.assertRaises(ValueError):
            DeviceSelector()
        with self.assertRaises(ValueError):
            DeviceSelector(driver="rtw88_8821au", usb_path="1-2")


class ParseIwDevTest(unittest.TestCase):
    def test_keeps_interfaces_on_their_phy(self) -> None:
        output = iw_dev_output(("phy0", "wlan0", "managed"), ("phy0", "wifimon0", "monitor"), ("phy1", "wlan1", "managed"))
        self.assertEqual(
            [(entry.name, entry.phy, entry.kind) for entry in parse_iw_dev(output)],
            [("wlan0", "phy0", "managed"), ("wifimon0", "phy0", "monitor"), ("wlan1", "phy1", "managed")],
        )

    def test_ignores_non_netdev_entries(self) -> None:
        output = "phy#0\n\tUnnamed/non-netdev interface\n\t\twdev 0x2\n\t\ttype P2P-device\n\tInterface wlan0\n\t\ttype managed\n"
        self.assertEqual([entry.name for entry in parse_iw_dev(output)], ["wlan0"])


class SysfsReaderTest(unittest.TestCase):
    def test_non_usb_and_missing_interfaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_sysfs(root, {"wlp2s0": (None, None, "iwlwifi")})
            self.assertEqual(read_driver("wlp2s0", root), "iwlwifi")
            self.assertEqual(read_usb_attributes("wlp2s0", root), (None, None))
            self.assertIsNone(read_driver("missing0", root))
            self.assertEqual(read_usb_attributes("missing0", root), (None, None))


if __name__ == "__main__":
    unittest.main()
