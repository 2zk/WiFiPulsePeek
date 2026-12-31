"""DB の状態を読み取り専用で表示する（運用の確認用。docs/operations.md）。

使い方: python3 -m wpp.store.inspect [DB のパス（既定: /var/lib/wifipulsepeek/wpp.db）] [--events 20]
"""

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from wpp.config import StorageConfig
from wpp.store.db import open_readonly


def _time(ms: int | None) -> str:
    return "-" if ms is None else datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M:%S")


def report(connection: sqlite3.Connection, *, events: int, now_ms: int) -> list[str]:
    lines = []
    status = connection.execute(
        "SELECT state, driver, started_ms, heartbeat_ms, cycle, cycle_planned_ms, cycle_actual_ms, last_event_code "
        "FROM sensor_status WHERE id = 1").fetchone()
    if status is None:
        lines.append("sensor_status: まだない")
    else:
        state, driver, started, heartbeat, cycle, planned, actual, last_event = status
        ratio = f"{actual / planned:.3f}" if planned and actual else "-"
        lines.append(f"状態: {state}（driver {driver}、起動 {_time(started)}、最終更新 {_time(heartbeat)}、"
                     f"{(now_ms - heartbeat) / 1000:.0f} 秒前）")
        lines.append(f"巡: {cycle}、実長 {actual} ms / dwell 合計 {planned} ms = {ratio}、最後の状態の変化 {last_event}")
    hour = connection.execute(
        "SELECT count(*), coalesce(sum(drops), 0), coalesce(sum(survey_active_ms IS NOT NULL), 0) "
        "FROM observation WHERE started_ms > ?", (now_ms - 3_600_000,)).fetchone()
    lines.append(f"直近1時間: observation {hour[0]} 件、drops {hour[1]}、survey あり {hour[2]} 件")
    total = connection.execute("SELECT count(*), min(started_ms) FROM observation").fetchone()
    rollup = connection.execute("SELECT count(*) FROM rollup_15m").fetchone()[0]
    lines.append(f"全体: observation {total[0]} 件（最古 {_time(total[1])}）、rollup_15m {rollup} 行")
    lines.append(f"直近の状態の変化（{events} 件まで）:")
    for at_ms, code, detail in connection.execute(
            "SELECT at_ms, code, detail FROM event ORDER BY id DESC LIMIT ?", (events,)):
        lines.append(f"  {_time(at_ms)} {code} {detail}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m wpp.store.inspect", description="DB の状態を表示する（読み取り専用）")
    parser.add_argument("path", type=Path, nargs="?", default=StorageConfig().path, help="DB のパス")
    parser.add_argument("--events", type=int, default=20, help="表示する状態の変化の数（既定: 20）")
    args = parser.parse_args(argv)
    try:
        connection = open_readonly(args.path)
        try:
            lines = report(connection, events=args.events, now_ms=time.time_ns() // 1_000_000)
        finally:
            connection.close()
    except sqlite3.Error as error:
        print(f"inspect: DB を読めない: {error}", file=sys.stderr)
        return 1
    size = sum(p.stat().st_size for p in args.path.parent.glob(args.path.name + "*"))
    print("\n".join(lines + [f"DB の大きさ: {size / 1048576:.1f} MB（-wal、-shm を含む）"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
