"""コマンドの入口（python3 -m wpp <command>）。"""

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from wpp import __version__, probe, replay, sensor, serve

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2  # argparse が引数の誤りで使う終了コード

Handler = Callable[[argparse.Namespace], int]


@dataclass(frozen=True)
class Subcommand:
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    handler: Handler


# サブコマンドの一覧
SUBCOMMANDS: dict[str, Subcommand] = {
    "probe": Subcommand("観測 NIC の能力を実機で確認する", probe.configure_parser, probe.handle),
    "sensor": Subcommand("チャンネルを巡回して観測し、結果を記録する", sensor.configure_parser, sensor.handle),
    "serve": Subcommand("読み取り専用の API と UI を提供する", serve.configure_parser, serve.handle),
    "replay": Subcommand("pcap ファイルを読んで観測結果を集計する", replay.configure_parser, replay.handle),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wpp",
        description="Wi-Fi チャンネルの混み具合を受動観測して記録する",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    for name, subcommand in SUBCOMMANDS.items():
        subparser = subparsers.add_parser(name, help=subcommand.help, description=subcommand.help)
        subcommand.configure(subparser)
        subparser.set_defaults(handler=subcommand.handler)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)
