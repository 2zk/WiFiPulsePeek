"""観測 NIC の検出。driver 名か USB path のどちらか1つで明示的に選ぶ（自動選択はしない）。"""

from dataclasses import dataclass
from pathlib import Path

from wpp.commands import CommandError, CommandRunner
from wpp.radio.models import Device
from wpp.radio.routes import RouteGuard, RouteGuardError

SYSFS_ROOT = Path("/sys")


class DeviceDiscoveryError(RuntimeError):
    """観測 NIC を安全に選べない（再試行の対象）。"""


@dataclass(frozen=True)
class DeviceSelector:
    driver: str | None = None
    usb_path: str | None = None

    def __post_init__(self) -> None:
        if (self.driver is None) == (self.usb_path is None):
            raise ValueError("driver と usb_path のどちらか1つだけを指定する")

    def matches(self, device: Device) -> bool:
        if self.driver is not None:
            return device.driver == self.driver
        return device.usb_path == self.usb_path


@dataclass(frozen=True)
class WirelessInterface:
    name: str
    phy: str
    kind: str


def parse_iw_dev(output: str) -> list[WirelessInterface]:
    """`iw dev` の出力から IF 名、phy、種類を取り出す。アドレスなどは読まない。"""
    interfaces: list[WirelessInterface] = []
    phy = name = kind = ""

    def append_current() -> None:
        if name and phy:
            interfaces.append(WirelessInterface(name, phy, kind))

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith("phy#"):
            append_current()
            phy = "phy" + line.removeprefix("phy#")
            name = kind = ""
        elif line.startswith("Interface "):
            append_current()
            name, kind = line.split(maxsplit=1)[1], ""
        elif line.startswith("type "):
            kind = line.split(maxsplit=1)[1]
    append_current()
    return interfaces


def read_driver(interface: str, sysfs_root: Path = SYSFS_ROOT) -> str | None:
    """/sys/class/net/<if>/device/driver のリンク先の名前（ethtool -i の driver と同じ）。"""
    link = sysfs_root / "class" / "net" / interface / "device" / "driver"
    try:
        if not link.exists():
            return None
        return link.resolve().name
    except OSError:
        return None


def read_module_build(module: str, sysfs_root: Path = SYSFS_ROOT) -> dict[str, str | None]:
    """読み込まれているカーネルモジュールの srcversion と taint（/sys/module/<名前>/）。

    taint は、標準のモジュールなら空、ビルドして読み込んだもの（改修版の rtw89 など）なら O（out-of-tree）を含む。
    読めなければ None。
    """
    base = sysfs_root / "module" / module
    build: dict[str, str | None] = {}
    for name in ("srcversion", "taint"):
        try:
            build[name] = (base / name).read_text().strip()
        except OSError:
            build[name] = None
    return build


def read_usb_attributes(interface: str, sysfs_root: Path = SYSFS_ROOT) -> tuple[str | None, str | None]:
    """USB の path（例: 1-2）と VID:PID を返す。USB 機器でなければ (None, None)。"""
    device_path = sysfs_root / "class" / "net" / interface / "device"
    try:
        resolved = device_path.resolve(strict=True)
    except OSError:
        return None, None
    for parent in (resolved, *resolved.parents):
        vendor, product = parent / "idVendor", parent / "idProduct"
        if vendor.exists() and product.exists():
            try:
                usb_id = f"{vendor.read_text().strip().lower()}:{product.read_text().strip().lower()}"
            except OSError:
                return None, None
            return parent.name, usb_id
    return None, None


class DeviceDiscoverer:
    def __init__(self, runner: CommandRunner, route_guard: RouteGuard, sysfs_root: Path = SYSFS_ROOT) -> None:
        self._runner = runner
        self._route_guard = route_guard
        self._sysfs_root = sysfs_root

    def discover(self, selector: DeviceSelector) -> Device:
        """条件に合う NIC がちょうど1つのときだけ返す。

        候補にするのは managed で未接続の IF だけ。default route を持つ IF とその phy は除外する。
        選んだ NIC の phy に別のモニタ IF がある場合（他のツールが使用中など）は使わない。
        """
        try:
            management = self._route_guard.snapshot().interfaces
            wireless = parse_iw_dev(self._runner.run(("iw", "dev")).stdout)
        except (CommandError, RouteGuardError) as error:
            raise DeviceDiscoveryError("観測 NIC の状態を取得できない") from error
        management_phys = {entry.phy for entry in wireless if entry.name in management}
        monitor_phys = {entry.phy for entry in wireless if entry.kind == "monitor"}
        candidates: list[Device] = []
        for entry in wireless:
            if entry.kind != "managed" or entry.name in management or entry.phy in management_phys:
                continue
            usb_path, usb_id = read_usb_attributes(entry.name, self._sysfs_root)
            device = Device(entry.name, entry.phy, read_driver(entry.name, self._sysfs_root), usb_path, usb_id)
            if not selector.matches(device) or self._is_connected(entry.name):
                continue
            candidates.append(device)
        if not candidates:
            raise DeviceDiscoveryError("条件に合う観測 NIC が見つからない")
        if len(candidates) > 1:
            raise DeviceDiscoveryError("条件に合う観測 NIC が複数ある")
        device = candidates[0]
        if device.phy in monitor_phys:
            raise DeviceDiscoveryError("観測 NIC の phy に別のモニタ IF がある")
        return device

    def _is_connected(self, interface: str) -> bool:
        try:
            output = self._runner.run(("iw", "dev", interface, "link")).stdout
        except CommandError:
            return True  # 確認できなければ接続中とみなして使わない
        return "Not connected" not in output
