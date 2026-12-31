"""実機の能力確認（wpp probe）。

観測 NIC にモニタ IF を作り、各チャンネルを一定時間ずつ受信して次を測る。結果は識別子を含まない JSON。

- radiotap の各フィールド（signal、rate、MCS、VHT、HE など）の出現率 → 推定 airtime を使えるか
- beacon の BSS Load と HT/VHT/HE Operation の出現数、beacon の信号強度の分布 → 受信感度の比較
- FCS が正しいフレームの種類別の数 → Bad FCS の割合が変わったとき、正しいフレームが減ったのか、壊れたフレームが増えたのかを分ける
- 受信したフレームの PPDU 帯域幅の内訳 → モニタ IF を広い幅で動かしたときに広帯域のフレームを受信できるか
- チャンネルごとのフレーム数/秒、1フレームあたりの解析時間、取りこぼし → Python で処理が足りるか
- 切り替え後に前のチャンネルのフレームがいつまで届くか → guard の長さ
- survey の出力の有無

pcap は保存しない。送信もしない。
"""

import argparse
import json
import platform
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from wpp.capture.source import PacketSocket, PacketSource
from wpp.clock import Clock, SystemClock
from wpp.commands import CommandError, CommandRunner, SubprocessRunner
from wpp.decode import DecodedFrame, FcsStatus, decode_frame
from wpp.decode import radiotap as rt
from wpp.decode.frame import SUBTYPE_BEACON
from wpp.radio.channels import (
    WIDTHS_MHZ,
    ChannelDiscoverer,
    ChannelError,
    ChannelSetter,
    bonded_center_channel,
    bonded_channels,
    center_frequency_mhz,
)
from wpp.radio.devices import SYSFS_ROOT, DeviceDiscoverer, DeviceDiscoveryError, DeviceSelector
from wpp.radio.models import Channel
from wpp.radio.monitor import DEFAULT_MONITOR_NAME, MonitorError, MonitorInterface, MonitorInterrupted
from wpp.radio.regulatory import RegulatoryDomainError, RegulatoryDomainVerifier, expected_country
from wpp.radio.routes import RouteGuard, RouteGuardError

PROBE_VERSION = 1
BANDS = {"2.4": "2ghz", "5": "5ghz", "6": "6ghz"}
RADIOTAP_FIELDS = {
    "tsft": rt.TSFT, "rate": rt.RATE, "channel": rt.CHANNEL, "signal": rt.DBM_ANTSIGNAL,
    "mcs": rt.MCS, "ampdu": rt.AMPDU_STATUS, "vht": rt.VHT, "he": rt.HE,
}
_FRAME_TYPES = {0: "management", 1: "control", 2: "data"}
_BANDWIDTHS = ("20", "40", "80", "160", "unknown")


class ProbeError(RuntimeError):
    pass


# --- 集計 ---

@dataclass
class ChannelStats:
    channel: Channel
    width_mhz: int = 20
    center_mhz: int | None = None
    error: str | None = None
    switch_ms: float | None = None
    dwell_ms: float = 0.0
    frames: int = 0
    decodable: int = 0
    header_valid: int = 0
    drops: int = 0
    fcs: Counter = field(default_factory=Counter)
    types: Counter = field(default_factory=Counter)
    good_types: Counter = field(default_factory=Counter)  # FCS が正しいフレームの種類
    fields: Counter = field(default_factory=Counter)
    phy: Counter = field(default_factory=Counter)
    bandwidth: Counter = field(default_factory=Counter)
    frequency: Counter = field(default_factory=Counter)
    beacons: Counter = field(default_factory=Counter)
    first_current_ms: float | None = None
    last_previous_ms: float | None = None
    last_ds_mismatch_ms: float | None = None
    decode_ns: int = 0
    decode_max_ns: int = 0
    beacon_signals: list[int] = field(default_factory=list)
    _bssids: set[bytes] = field(default_factory=set, repr=False)

    def add(self, frame: DecodedFrame, decode_ns: int, relative_ms: float | None, previous_mhz: int | None) -> None:
        """1フレームを数える。relative_ms は切替完了からの受信時刻。"""
        self.frames += 1
        self.decode_ns += decode_ns
        self.decode_max_ns = max(self.decode_max_ns, decode_ns)
        if frame.radiotap is None:
            return
        self.decodable += 1
        present = frame.radiotap.present
        for name, index in RADIOTAP_FIELDS.items():
            if index in present:
                self.fields[name] += 1
        self.phy[frame.phy.kind] += 1
        bandwidth = frame.phy.bandwidth_mhz
        self.bandwidth[str(bandwidth) if bandwidth is not None else "unknown"] += 1
        self.fcs[frame.fcs.value] += 1
        frequency = frame.frequency_mhz
        current = self.channel.frequency_mhz
        if frequency is None:
            self.frequency["missing"] += 1
        elif frequency == current:
            self.frequency["current"] += 1
            self.first_current_ms = _min(self.first_current_ms, relative_ms)
        elif frequency == previous_mhz:
            self.frequency["previous"] += 1
            self.last_previous_ms = _max(self.last_previous_ms, relative_ms)
        else:
            self.frequency["other"] += 1
        if not frame.header_valid or frame.frame_type is None:
            return
        self.header_valid += 1
        self.types[_FRAME_TYPES[frame.frame_type]] += 1
        if frame.fcs is FcsStatus.GOOD:
            self.good_types[_FRAME_TYPES[frame.frame_type]] += 1
        beacon = frame.beacon
        if (
            beacon is None or frame.subtype != SUBTYPE_BEACON or frame.fcs is FcsStatus.BAD
            or frequency not in (None, current)
        ):
            return
        self.beacons["total"] += 1
        if frame.signal_dbm is not None:
            self.beacon_signals.append(frame.signal_dbm)
        for name in ("bss_load", "ht_operation", "vht_operation"):
            if getattr(beacon, name) is not None:
                self.beacons[name] += 1
        if beacon.he_operation is not None:
            self.beacons["he_operation"] += 1
        if frame.bssid is not None:
            self._bssids.add(frame.bssid)
        span = beacon.channel_span()
        # 5/6GHz は隣のチャンネルと重ならないので、食い違いは前のチャンネルの残りを疑う。
        # 6GHz の AP は beacon を帯域幅のすべての 20MHz で複製して送ることがある（duplicate beacon）ので、
        # 主チャンネルではなく、占有する範囲に入るかで判断する。
        if span is not None and (
            (self.channel.band == "5ghz" and span.primary_channel != self.channel.channel)
            or (self.channel.band == "6ghz" and not span.covers(self.channel.channel))
        ):
            self.beacons["ds_mismatch"] += 1
            self.last_ds_mismatch_ms = _max(self.last_ds_mismatch_ms, relative_ms)

    def to_dict(self) -> dict[str, object]:
        seconds = self.dwell_ms / 1000
        return {
            "band": self.channel.band,
            "channel": self.channel.channel,
            "frequency_mhz": self.channel.frequency_mhz,
            "dfs": self.channel.dfs,
            "width_mhz": self.width_mhz,
            "center_frequency_mhz": self.center_mhz,
            "error": self.error,
            "switch_ms": _round(self.switch_ms),
            "dwell_ms": _round(self.dwell_ms),
            "frames": self.frames,
            "frames_per_second": _round(self.frames / seconds) if seconds > 0 else None,
            "decodable": self.decodable,
            "header_valid": self.header_valid,
            "fcs": _counts(self.fcs, ("good", "bad", "unverified")),
            "types": _counts(self.types, ("management", "control", "data")),
            "good_fcs_types": _counts(self.good_types, ("management", "control", "data")),
            "radiotap_fields": _counts(self.fields, tuple(RADIOTAP_FIELDS)),
            "phy": _counts(self.phy, ("legacy", "ht", "vht", "he", "unknown")),
            "bandwidth_mhz": _counts(self.bandwidth, _BANDWIDTHS),
            "frequency": _counts(self.frequency, ("current", "previous", "other", "missing")),
            "timing_ms": {
                "first_current_frame": _round(self.first_current_ms),
                "last_previous_frame": _round(self.last_previous_ms),
                "last_ds_mismatch": _round(self.last_ds_mismatch_ms),
            },
            "beacons": _counts(self.beacons, ("total", "bss_load", "ht_operation", "vht_operation", "he_operation", "ds_mismatch")),
            "beacon_signal_dbm": _signal_summary(self.beacon_signals),
            "distinct_bss": len(self._bssids),  # 件数だけを出す
            "decode_us": {
                "mean": _round(self.decode_ns / self.frames / 1000) if self.frames else None,
                "max": _round(self.decode_max_ns / 1000) if self.frames else None,
            },
            "drops": self.drops,
        }


def summarize(results: Sequence[ChannelStats]) -> dict[str, object]:
    probed = [item for item in results if item.error is None]
    totals: dict[str, Counter] = {
        name: Counter() for name in ("fcs", "types", "good_types", "fields", "phy", "bandwidth", "frequency", "beacons")
    }
    for item in probed:
        for name, counter in totals.items():
            counter.update(getattr(item, name))
    frames = sum(item.frames for item in probed)
    decodable = sum(item.decodable for item in probed)
    rates = [item.frames / (item.dwell_ms / 1000) for item in probed if item.dwell_ms > 0]
    switches = [item.switch_ms for item in probed if item.switch_ms is not None]
    previous = [item.last_previous_ms for item in probed if item.last_previous_ms is not None]
    first = [item.first_current_ms for item in probed if item.first_current_ms is not None]
    mismatch = [item.last_ds_mismatch_ms for item in probed if item.last_ds_mismatch_ms is not None]
    beacons = totals["beacons"]
    return {
        "channels_probed": len(probed),
        "channels_failed": len(results) - len(probed),
        "frames": frames,
        "decodable": decodable,
        "header_valid": sum(item.header_valid for item in probed),
        "frames_per_second": {
            "mean": _round(statistics.fmean(rates)) if rates else None,
            "max": _round(max(rates)) if rates else None,
        },
        "radiotap_field_rate": {
            name: _round(totals["fields"][name] / decodable, 3) if decodable else None for name in RADIOTAP_FIELDS
        },
        "phy": _counts(totals["phy"], ("legacy", "ht", "vht", "he", "unknown")),
        "bandwidth_mhz": _counts(totals["bandwidth"], _BANDWIDTHS),
        "fcs": _counts(totals["fcs"], ("good", "bad", "unverified")),
        "types": _counts(totals["types"], ("management", "control", "data")),
        "good_fcs_types": _counts(totals["good_types"], ("management", "control", "data")),
        "frequency": _counts(totals["frequency"], ("current", "previous", "other", "missing")),
        "beacons": _counts(beacons, ("total", "bss_load", "ht_operation", "vht_operation", "he_operation", "ds_mismatch")),
        "beacon_signal_dbm": _signal_summary([value for item in probed for value in item.beacon_signals]),
        "bss_load_rate": _round(beacons["bss_load"] / beacons["total"], 3) if beacons["total"] else None,
        "channels_with_bss_load": sum(1 for item in probed if item.beacons["bss_load"]),
        "decode_us": {
            "mean": _round(sum(item.decode_ns for item in probed) / frames / 1000) if frames else None,
            "max": _round(max(item.decode_max_ns for item in probed) / 1000) if frames else None,
        },
        "drops": sum(item.drops for item in probed),
        "switch_ms": {
            "median": _round(statistics.median(switches)) if switches else None,
            "max": _round(max(switches)) if switches else None,
        },
        "timing_ms": {
            "first_current_frame_median": _round(statistics.median(first)) if first else None,
            "last_previous_frame_max": _round(max(previous)) if previous else None,
            "last_ds_mismatch_max": _round(max(mismatch)) if mismatch else None,
        },
    }


# --- 実行 ---

@dataclass(frozen=True)
class ProbeConfig:
    selector: DeviceSelector
    expected_country: str = "JP"
    dwell_ms: int = 2000
    bands: tuple[str, ...] = ("2ghz", "5ghz")
    channels: tuple[int, ...] | None = None
    width_mhz: int = 20
    monitor_name: str = DEFAULT_MONITOR_NAME


def select_channels(catalog: Sequence[Channel], bands: Sequence[str], numbers: Sequence[int] | None) -> list[Channel]:
    usable = [item for item in catalog if not item.disabled and item.band in bands]
    if numbers is None:
        return usable
    by_number: dict[int, list[Channel]] = {}
    for item in usable:
        by_number.setdefault(item.channel, []).append(item)
    missing = [number for number in numbers if number not in by_number]
    if missing:
        raise ProbeError(f"指定したチャンネルを使えない: {', '.join(map(str, missing))}")
    # 6GHz のチャンネル番号は 2.4/5GHz と重なる
    ambiguous = [number for number in numbers if len(by_number[number]) > 1]
    if ambiguous:
        raise ProbeError(f"複数の帯域にあるチャンネル番号: {', '.join(map(str, ambiguous))}（--bands で帯域を1つに絞る）")
    return [by_number[number][0] for number in numbers]


def bonded_center_mhz(catalog: Sequence[Channel], channel: Channel, width_mhz: int) -> int | None:
    """channel を主チャンネルとするまとまりの中心周波数。まとまりがないか、使えないチャンネルを含むなら None。"""
    center = bonded_center_channel(channel.band, channel.channel, width_mhz)
    if center is None:
        return None
    usable = {item.channel for item in catalog if item.band == channel.band and not item.disabled}
    if any(number not in usable for number in bonded_channels(center, width_mhz)):
        return None
    return center_frequency_mhz(channel.band, center)


def check_survey(runner: CommandRunner, interface: str) -> str:
    try:
        output = runner.run(("iw", "dev", interface, "survey", "dump")).stdout
    except CommandError:
        return "error"
    return "present" if "channel active time" in output else "empty"


def run_probe(
    config: ProbeConfig,
    *,
    runner: CommandRunner,
    clock: Clock,
    open_source: Callable[[str], PacketSource] = PacketSocket,
    sysfs_root: Path = SYSFS_ROOT,
    progress: Callable[[str], None] = lambda message: print(message, file=sys.stderr, flush=True),
) -> dict[str, object]:
    route_guard = RouteGuard(runner)
    device = DeviceDiscoverer(runner, route_guard, sysfs_root).discover(config.selector)
    RegulatoryDomainVerifier(runner).verify(device.phy, config.expected_country)
    catalog = ChannelDiscoverer(runner).discover(device.phy)
    targets = select_channels(catalog, config.bands, config.channels)
    if not targets:
        raise ProbeError("対象のチャンネルがない")
    setter = ChannelSetter(runner)
    started_ms = clock.now_ms()
    results: list[ChannelStats] = []
    with MonitorInterface(runner, route_guard, device, config.monitor_name) as monitor:
        source = open_source(monitor.name)
        try:
            source.drops()
            previous_mhz: int | None = None
            for index, channel in enumerate(targets, start=1):
                stats = ChannelStats(channel, width_mhz=config.width_mhz)
                results.append(stats)
                if config.width_mhz == 20:
                    stats.center_mhz = channel.frequency_mhz
                else:
                    stats.center_mhz = bonded_center_mhz(catalog, channel, config.width_mhz)
                    if stats.center_mhz is None:
                        stats.error = "width_unavailable"
                        progress(f"[{index}/{len(targets)}] {channel.band} ch{channel.channel}: {config.width_mhz}MHz のまとまりがない")
                        continue
                set_started = clock.monotonic()
                try:
                    setter.set_and_verify(monitor.name, channel, config.width_mhz, stats.center_mhz)
                except ChannelError as error:
                    stats.error = "channel_switch_unsupported" if error.unsupported else "channel_switch_failed"
                    progress(f"[{index}/{len(targets)}] {channel.band} ch{channel.channel}: 切替に失敗")
                    monitor.check_route()
                    continue
                stats.switch_ms = (clock.monotonic() - set_started) * 1000
                switched_ms = clock.now_ms()
                source.drops()
                dwell_started = clock.monotonic()
                deadline = dwell_started + config.dwell_ms / 1000
                while (remaining := deadline - clock.monotonic()) > 0:
                    item = source.receive(remaining)
                    if item is None:
                        continue
                    data, stamp_ns = item
                    decode_started = time.perf_counter_ns()
                    frame = decode_frame(data)
                    decode_ns = time.perf_counter_ns() - decode_started
                    relative_ms = stamp_ns / 1_000_000 - switched_ms if stamp_ns is not None else None
                    stats.add(frame, decode_ns, relative_ms, previous_mhz)
                stats.dwell_ms = (clock.monotonic() - dwell_started) * 1000
                stats.drops = source.drops()
                previous_mhz = channel.frequency_mhz
                progress(f"[{index}/{len(targets)}] {channel.band} ch{channel.channel}: {stats.frames} フレーム")
                monitor.check_route()
            survey = check_survey(runner, monitor.name)
        finally:
            source.close()
    return {
        "probe_version": PROBE_VERSION,
        "started_at_ms": started_ms,
        "finished_at_ms": clock.now_ms(),
        "environment": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "kernel": platform.release(),
        },
        "device": {"driver": device.driver},
        "dwell_ms": config.dwell_ms,
        "width_mhz": config.width_mhz,
        "survey": survey,
        "summary": summarize(results),
        "channels": [item.to_dict() for item in results],
    }


# --- コマンド ---

def configure_parser(parser: argparse.ArgumentParser) -> None:
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--driver", help="観測 NIC の driver 名（例: rtw89_8852cu）")
    selector.add_argument("--usb-path", help="観測 NIC の USB path（例: 1-2）")
    parser.add_argument("--expected-country", type=_country, default="JP", help="期待する規制ドメイン（既定: JP）")
    parser.add_argument("--dwell-ms", type=_dwell, default=2000, help="1チャンネルあたりの受信時間（既定: 2000）")
    parser.add_argument("--bands", type=_bands, default=("2ghz", "5ghz"), help="対象の帯域。2.4、5、6 をカンマ区切りで（既定: 2.4,5）")
    parser.add_argument("--channels", type=_channel_numbers, default=None, help="対象のチャンネル番号（例: 1,6,36）")
    parser.add_argument(
        "--width", type=int, choices=WIDTHS_MHZ, default=20,
        help="モニタ IF のチャンネル幅（MHz）。各チャンネルを主チャンネルとする標準のまとまりで受信する（既定: 20）",
    )
    parser.add_argument("--monitor-name", default=DEFAULT_MONITOR_NAME, help=f"モニタ IF の名前（既定: {DEFAULT_MONITOR_NAME}）")


def handle(args: argparse.Namespace) -> int:
    config = ProbeConfig(
        selector=DeviceSelector(driver=args.driver, usb_path=args.usb_path),
        expected_country=args.expected_country,
        dwell_ms=args.dwell_ms,
        bands=args.bands,
        channels=args.channels,
        width_mhz=args.width,
        monitor_name=args.monitor_name,
    )
    try:
        report = run_probe(config, runner=SubprocessRunner(), clock=SystemClock())
    except MonitorInterrupted as error:
        print(f"wpp probe: {error}", file=sys.stderr)
        return error.exit_code
    except (ProbeError, DeviceDiscoveryError, RegulatoryDomainError, MonitorError, RouteGuardError,
            ChannelError, OSError, ValueError) as error:
        print(f"wpp probe: {error}", file=sys.stderr)
        return 1
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


def _country(value: str) -> str:
    try:
        return expected_country(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _dwell(value: str) -> int:
    number = int(value)
    if not 100 <= number <= 60_000:
        raise argparse.ArgumentTypeError("100〜60000 の範囲で指定する")
    return number


def _bands(value: str) -> tuple[str, ...]:
    names = [item.strip() for item in value.split(",") if item.strip()]
    if not names or any(name not in BANDS for name in names):
        raise argparse.ArgumentTypeError("2.4、5、6 のいずれかをカンマ区切りで指定する")
    return tuple(dict.fromkeys(BANDS[name] for name in names))


def _channel_numbers(value: str) -> tuple[int, ...]:
    try:
        numbers = tuple(int(item) for item in value.split(",") if item.strip())
    except ValueError as error:
        raise argparse.ArgumentTypeError("チャンネル番号をカンマ区切りで指定する") from error
    if not numbers or any(number <= 0 for number in numbers):
        raise argparse.ArgumentTypeError("チャンネル番号をカンマ区切りで指定する")
    return numbers


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _min(current: float | None, value: float | None) -> float | None:
    if value is None:
        return current
    return value if current is None else min(current, value)


def _max(current: float | None, value: float | None) -> float | None:
    if value is None:
        return current
    return value if current is None else max(current, value)


def _signal_summary(values: Sequence[int]) -> dict[str, object]:
    """beacon の信号強度（dBm）の件数、中央値、下位 10%（弱い側）。"""
    if not values:
        return {"count": 0, "median": None, "p10": None}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "median": _round(statistics.median(ordered)),
        "p10": ordered[(len(ordered) - 1) // 10],
    }


def _counts(counter: Counter, keys: Sequence[str]) -> dict[str, int]:
    return {key: counter.get(key, 0) for key in keys}
