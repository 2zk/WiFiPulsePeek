"""wpp sensor: 常駐受信とチャンネル巡回を行い、集計した observation を DB（storage.path）に書く。

--jsonl を付けると、同じ内容を JSONL で標準出力にも出す（type は observation、cycle、event）。
出力に識別子（MAC、SSID、BSSID、IF 名）は含めない。
"""

import argparse
import sqlite3
import sys
from pathlib import Path

from wpp.capture.sensor import Sensor
from wpp.clock import SystemClock
from wpp.commands import SubprocessRunner
from wpp.config import DEFAULT_PATH, ConfigError, load_config
from wpp.output import JsonLinesWriter, SensorOutput, StoreWriter, Writer
from wpp.radio.channels import ChannelError
from wpp.radio.monitor import DEFAULT_MONITOR_NAME, MonitorError, MonitorInterrupted
from wpp.radio.regulatory import RegulatoryDomainError
from wpp.radio.routes import RouteGuardError
from wpp.store.db import Store, StoreError


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH, help=f"設定ファイル（既定: {DEFAULT_PATH}）")
    parser.add_argument("--cycles", type=_positive, default=None, help="この巡数で終える（既定: 止めるまで続ける）")
    parser.add_argument("--jsonl", action="store_true", help="observation などを JSONL で標準出力にも出す")
    parser.add_argument("--monitor-name", default=DEFAULT_MONITOR_NAME, help=f"モニタ IF の名前（既定: {DEFAULT_MONITOR_NAME}）")


def handle(args: argparse.Namespace) -> int:
    clock = SystemClock()
    store: Store | None = None
    output: SensorOutput | None = None
    try:
        config = load_config(args.config)
        store = Store.open(config.storage)
        writers: list[Writer] = [StoreWriter(store, clock.now_ms())]
        if args.jsonl:
            writers.append(JsonLinesWriter(sys.stdout))
        output = SensorOutput(writers)
        sensor = Sensor(config, runner=SubprocessRunner(), clock=clock, monitor_name=args.monitor_name)
        sensor.run(output, max_cycles=args.cycles)
    except MonitorInterrupted as error:
        print(f"wpp sensor: {error}", file=sys.stderr)
        return error.exit_code
    except (ConfigError, StoreError, sqlite3.Error, RegulatoryDomainError, MonitorError, RouteGuardError,
            ChannelError, OSError, ValueError) as error:
        print(f"wpp sensor: {error}", file=sys.stderr)
        return 1
    finally:
        if output is not None and store is not None:
            try:
                output.flush()  # 途中で止まった巡の分も書いておく
            except sqlite3.Error:
                pass
        if store is not None:
            store.close()
    return 0


def _positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("1 以上の整数で指定する")
    return number
