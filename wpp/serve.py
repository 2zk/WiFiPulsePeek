"""wpp serve: DB を読み取り専用で開き、API と UI を serve.listen（loopback だけ）で提供する。"""

import argparse
import sys
from pathlib import Path

from wpp.clock import SystemClock
from wpp.config import DEFAULT_PATH, ConfigError, load_config
from wpp.web.api import Api
from wpp.web.server import ApiServer


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH, help=f"設定ファイル（既定: {DEFAULT_PATH}）")


def build_server(config_path: Path) -> ApiServer:
    config = load_config(config_path)
    clock = SystemClock()
    api = Api(config.storage.path, now_ms=clock.now_ms, width_mhz=config.sampling.width_mhz,
              observation_retention_days=config.storage.observation_retention_days)
    return ApiServer((config.serve.host, config.serve.port), api)


def handle(args: argparse.Namespace) -> int:
    try:
        server = build_server(args.config)
    except (ConfigError, OSError) as error:
        print(f"wpp serve: {error}", file=sys.stderr)
        return 1
    host, port = server.server_address[:2]
    print(f"wpp serve: {host}:{port} で待ち受ける", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
