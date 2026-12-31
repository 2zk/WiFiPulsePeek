"""設定ファイル（TOML）の読み込みと検証。sensor と serve が同じファイルを使う（docs/design.md「構成」）。

不明なキー、型の誤り、範囲外の値はすべてエラーにする。省略できる項目には既定値がある。
"""

import ipaddress
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from wpp.radio.devices import DeviceSelector
from wpp.radio.regulatory import expected_country

DEFAULT_PATH = Path("/etc/wifipulsepeek/config.toml")
DWELL_RANGE_MS = (100, 60_000)
RETENTION_RANGE_DAYS = (1, 3650)
WIDTHS_MHZ = (20, 80)  # 5/6GHz の受信幅。80 は TXE70UH/A 向け（振り分けられない NIC もある）

_USB_PATH = re.compile(r"\d+-\d+(?:\.\d+)*")
_LISTEN = re.compile(r"(?:\[(?P<v6>[^\]]+)\]|(?P<v4>[^:\[\]]+)):(?P<port>\d{1,5})")


class ConfigError(ValueError):
    """設定が読めない、または正しくない。メッセージにはキーの場所を含める。"""


@dataclass(frozen=True)
class RadioConfig:
    selector: DeviceSelector
    expected_country: str = "JP"


@dataclass(frozen=True)
class SamplingConfig:
    dwell_ms_2g: int = 1000
    dwell_ms_5g: int = 500  # 主チャンネル（20MHz）ごと。毎巡すべての 20MHz を受信する
    dwell_ms_6g: int = 500
    width_mhz: int = 20  # 5/6GHz の受信幅。2.4GHz は常に 20MHz

    def dwell_ms(self, band: str) -> int:
        return {"2ghz": self.dwell_ms_2g, "5ghz": self.dwell_ms_5g, "6ghz": self.dwell_ms_6g}[band]


@dataclass(frozen=True)
class StorageConfig:
    path: Path = Path("/var/lib/wifipulsepeek/wpp.db")
    observation_retention_days: int = 30
    rollup_retention_days: int = 730


@dataclass(frozen=True)
class ServeConfig:
    host: str = "127.0.0.1"
    port: int = 8081


@dataclass(frozen=True)
class Config:
    radio: RadioConfig
    sampling: SamplingConfig = field(default_factory=SamplingConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    serve: ServeConfig = field(default_factory=ServeConfig)


def load_config(path: Path = DEFAULT_PATH) -> Config:
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"設定ファイルを読めない: {path}") from error
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"設定ファイルの書式が正しくない: {error}") from error
    return parse_config(data)


def parse_config(data: Mapping[str, object]) -> Config:
    _reject_unknown(data, ("radio", "sampling", "storage", "serve"), "")
    if "radio" not in data:
        raise ConfigError("radio: 必須の表がない")
    return Config(
        radio=_radio(_table(data, "radio")),
        sampling=_sampling(_table(data, "sampling")),
        storage=_storage(_table(data, "storage")),
        serve=_serve(_table(data, "serve")),
    )


def _radio(table: Mapping[str, object]) -> RadioConfig:
    _reject_unknown(table, ("driver", "usb_path", "expected_country"), "radio")
    driver = _optional_str(table, "driver", "radio")
    usb_path = _optional_str(table, "usb_path", "radio")
    if (driver is None) == (usb_path is None):
        raise ConfigError("radio: driver と usb_path のどちらか1つだけを指定する")
    if usb_path is not None and not _USB_PATH.fullmatch(usb_path):
        raise ConfigError("radio.usb_path: USB path の形（例: 1-2、2-1.4）で指定する")
    country = _optional_str(table, "expected_country", "radio") or "JP"
    try:
        country = expected_country(country)
    except ValueError as error:
        raise ConfigError(f"radio.expected_country: {error}") from error
    return RadioConfig(DeviceSelector(driver=driver, usb_path=usb_path), country)


def _sampling(table: Mapping[str, object]) -> SamplingConfig:
    keys = ("dwell_ms_2g", "dwell_ms_5g", "dwell_ms_6g", "width_mhz")
    _reject_unknown(table, keys, "sampling")
    default = SamplingConfig()
    values = {key: _int(table, key, "sampling", getattr(default, key), DWELL_RANGE_MS) for key in keys[:3]}
    width = _int(table, "width_mhz", "sampling", default.width_mhz, (min(WIDTHS_MHZ), max(WIDTHS_MHZ)))
    if width not in WIDTHS_MHZ:
        raise ConfigError("sampling.width_mhz: 20 か 80 で指定する")
    return SamplingConfig(width_mhz=width, **values)


def _storage(table: Mapping[str, object]) -> StorageConfig:
    _reject_unknown(table, ("path", "observation_retention_days", "rollup_retention_days"), "storage")
    default = StorageConfig()
    raw_path = _optional_str(table, "path", "storage")
    if raw_path is None:
        path = default.path
    elif not PurePosixPath(raw_path).is_absolute() or raw_path.endswith("/"):
        raise ConfigError("storage.path: DB ファイルの絶対パスで指定する")
    else:
        path = Path(raw_path)
    observation = _int(table, "observation_retention_days", "storage", default.observation_retention_days, RETENTION_RANGE_DAYS)
    rollup = _int(table, "rollup_retention_days", "storage", default.rollup_retention_days, RETENTION_RANGE_DAYS)
    if rollup < observation:
        raise ConfigError("storage.rollup_retention_days: observation_retention_days 以上にする")
    return StorageConfig(path, observation, rollup)


def _serve(table: Mapping[str, object]) -> ServeConfig:
    _reject_unknown(table, ("listen",), "serve")
    listen = _optional_str(table, "listen", "serve")
    if listen is None:
        return ServeConfig()
    match = _LISTEN.fullmatch(listen)
    if match is None:
        raise ConfigError("serve.listen: 「アドレス:ポート」の形で指定する（例: 127.0.0.1:8081、[::1]:8081）")
    host = match["v6"] or match["v4"]
    try:
        address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ConfigError("serve.listen: アドレスは IP アドレスで指定する") from error
    # Web は loopback だけで待ち受け、ほかの端末に見せる方法は docs/operations.md
    if not address.is_loopback:
        raise ConfigError("serve.listen: loopback のアドレス（127.0.0.1 や ::1）だけを使える")
    port = int(match["port"])
    if not 1 <= port <= 65535:
        raise ConfigError("serve.listen: ポートは 1〜65535 で指定する")
    return ServeConfig(str(address), port)


# --- 共通の検証 ---

def _reject_unknown(table: Mapping[str, object], allowed: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(table) - set(allowed))
    if unknown:
        prefix = f"{where}: " if where else ""
        raise ConfigError(f"{prefix}不明なキー: {', '.join(unknown)}")


def _table(data: Mapping[str, object], name: str) -> Mapping[str, object]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name}: 表（[{name}]）で指定する")
    return value


def _optional_str(table: Mapping[str, object], key: str, where: str) -> str | None:
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}.{key}: 空でない文字列で指定する")
    return value


def _int(table: Mapping[str, object], key: str, where: str, default: int, bounds: tuple[int, int]) -> int:
    if key not in table:
        return default
    value = table[key]
    low, high = bounds
    # TOML の true/false は Python では int の一種なので、明示的に除く
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{where}.{key}: {low}〜{high} の整数で指定する")
    return value
