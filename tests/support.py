"""テスト用の差し替え部品（外部コマンド、時計、route の偽物）。"""

from collections.abc import Sequence
from pathlib import Path

from wpp.commands import CommandResult
from wpp.radio.models import RouteSnapshot
from wpp.radio.routes import RouteChangedError

Response = CommandResult | Exception

# 文書用に予約された MAC アドレス（RFC 7042）。実在の機器の値はテストに使わない。
DOC_MAC = "00:00:5e:00:53:01"
MANAGEMENT_ROUTE = RouteSnapshot(("enp1s0",))


def iw_dev_output(*entries: tuple[str, str, str]) -> str:
    """(phy, IF 名, 種類) の組から `iw dev` と同じ形の出力を作る。"""
    lines: list[str] = []
    current_phy = None
    for index, (phy, name, kind) in enumerate(entries, start=3):
        if phy != current_phy:
            lines.append(f"phy#{phy.removeprefix('phy')}")
            current_phy = phy
        lines += [
            f"\tInterface {name}",
            f"\t\tifindex {index}",
            "\t\twdev 0x1",
            f"\t\taddr {DOC_MAC}",
            f"\t\ttype {kind}",
            "\t\ttxpower 20.00 dBm",
        ]
    return "\n".join(lines) + "\n"


class StaticRouteGuard:
    """決めた順に snapshot を返す偽の RouteGuard。最後の値を返し続ける。

    値に例外を入れると、その回の snapshot でその例外を送出する。
    """

    def __init__(self, *snapshots: RouteSnapshot | Exception) -> None:
        self._snapshots = list(snapshots) or [MANAGEMENT_ROUTE]
        self.snapshot_calls = 0

    def snapshot(self) -> RouteSnapshot:
        value = self._snapshots[min(self.snapshot_calls, len(self._snapshots) - 1)]
        self.snapshot_calls += 1
        if isinstance(value, Exception):
            raise value
        return value

    def assert_unchanged(self, before: RouteSnapshot) -> None:
        if self.snapshot() != before:
            raise RouteChangedError("管理用の default route が変わったため中止する")

# 2026-01-01T00:00:00Z
DEFAULT_NOW_MS = 1_767_225_600_000


class ScriptedRunner:
    """argv ごとに決めた応答を返す CommandRunner。

    応答をリストで渡すと、呼ばれるたびに先頭から順に返す。
    想定していないコマンドが呼ばれたら AssertionError でテストを失敗させる。
    """

    def __init__(self, responses: dict[tuple[str, ...], Response | list[Response]] | None = None) -> None:
        self._responses: dict[tuple[str, ...], Response | list[Response]] = {
            key: list(value) if isinstance(value, list) else value
            for key, value in (responses or {}).items()
        }
        self.calls: list[tuple[str, ...]] = []

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> CommandResult:
        key = tuple(argv)
        self.calls.append(key)
        if key not in self._responses:
            raise AssertionError(f"想定外のコマンド: {key!r}")
        response = self._responses[key]
        if isinstance(response, list):
            if not response:
                raise AssertionError(f"応答が残っていない: {key!r}")
            response = response.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeClock:
    """手動で進める時計。sleep は待たずに時刻だけを進める。"""

    def __init__(self, *, monotonic: float = 1000.0, now_ms: int = DEFAULT_NOW_MS) -> None:
        self._monotonic = monotonic
        self._now_ms = now_ms
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self._monotonic

    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("時計は戻せない")
        self._monotonic += seconds
        self._now_ms += round(seconds * 1000)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if seconds > 0:
            self.advance(seconds)


def make_sysfs(root: Path, interfaces: dict[str, tuple[str | None, str | None, str | None]]) -> None:
    """IF 名 → (USB path, VID:PID, driver) から sysfs と同じ形のリンク構造を作る。"""
    for name, (usb_path, usb_id, driver) in interfaces.items():
        if usb_path is not None and usb_id is not None:
            usb_dir = root / "devices" / "pci0000:00" / "usb1" / usb_path
            device_dir = usb_dir / f"{usb_path}:1.0"
            device_dir.mkdir(parents=True)
            vendor, product = usb_id.split(":")
            (usb_dir / "idVendor").write_text(vendor + "\n")
            (usb_dir / "idProduct").write_text(product + "\n")
        else:
            device_dir = root / "devices" / "pci0000:00" / name
            device_dir.mkdir(parents=True)
        if driver is not None:
            driver_dir = root / "bus" / "usb" / "drivers" / driver
            driver_dir.mkdir(parents=True, exist_ok=True)
            (device_dir / "driver").symlink_to(driver_dir)
        net_dir = root / "class" / "net" / name
        net_dir.mkdir(parents=True)
        (net_dir / "device").symlink_to(device_dir)
