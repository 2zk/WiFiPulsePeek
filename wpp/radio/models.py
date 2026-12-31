from dataclasses import dataclass


@dataclass(frozen=True)
class RouteSnapshot:
    """default route の指紋。interfaces は default route を持つ IF の名前。"""

    interfaces: tuple[str, ...]
    entries: tuple[str, ...] = ()


@dataclass(frozen=True)
class Device:
    """観測に使う NIC。phy 番号は抜き差しで変わるため、毎回検出し直す。"""

    interface: str
    phy: str
    driver: str | None = None
    usb_path: str | None = None
    usb_id: str | None = None


@dataclass(frozen=True)
class Channel:
    band: str  # "2ghz"、"5ghz"、"6ghz"
    channel: int
    frequency_mhz: int
    disabled: bool = False
    no_ir: bool = False
    radar: bool = False
    dfs: bool = False


@dataclass(frozen=True)
class MonitorIdentity:
    """作成したモニタ IF の同一性。名前が再利用されても別物を削除しないために使う。"""

    name: str
    phy: str
    ifindex: int
