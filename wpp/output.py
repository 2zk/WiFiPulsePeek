"""sensor と replay の出力先（DB と JSONL）。

dwell を集計して observation にし、1巡分をまとめて各出力先に渡す（DB は1巡を1トランザクションで書く）。
"""

import json
from collections.abc import Sequence
from typing import Protocol, TextIO

from wpp.aggregate.observation import DwellAggregator, Observation
from wpp.capture.dwell import CycleReport, Dwell, SensorEvent
from wpp.radio.models import Channel
from wpp.store.db import Store


class Writer(Protocol):
    def observations(self, items: Sequence[Observation]) -> None: ...

    def cycle(self, report: CycleReport) -> None: ...

    def event(self, event: SensorEvent) -> None: ...

    def catalog(self, channels: Sequence[Channel], at_ms: int) -> None: ...


class SensorOutput:
    """SensorSink の実装。dwell を集計し、巡の終わり（replay では最後）に出力先へ渡す。"""

    def __init__(self, writers: Sequence[Writer], aggregator: DwellAggregator | None = None) -> None:
        self._writers = tuple(writers)
        self._aggregator = aggregator if aggregator is not None else DwellAggregator()
        self._pending: list[Observation] = []

    def dwell(self, dwell: Dwell) -> None:
        self._pending.append(self._aggregator.observe(dwell))

    def cycle(self, report: CycleReport) -> None:
        self.flush()
        for writer in self._writers:
            writer.cycle(report)

    def event(self, event: SensorEvent) -> None:
        for writer in self._writers:
            writer.event(event)

    def catalog(self, channels: Sequence[Channel], at_ms: int) -> None:
        for writer in self._writers:
            writer.catalog(channels, at_ms)

    def flush(self) -> None:
        items, self._pending = self._pending, []
        if items:
            for writer in self._writers:
                writer.observations(items)


class JsonLinesWriter:
    """1行1件の JSON で書く。type は observation、cycle、event。"""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def observations(self, items: Sequence[Observation]) -> None:
        for item in items:
            self._write({"type": "observation", **item.to_dict()})

    def cycle(self, report: CycleReport) -> None:
        ratio = report.overhead_ratio
        self._write({
            "type": "cycle",
            "cycle": report.cycle,
            "started_ms": report.started_ms,
            "planned_dwell_ms": report.planned_dwell_ms,
            "actual_ms": round(report.actual_ms, 2),
            "overhead_ratio": None if ratio is None else round(ratio, 4),
            "dwells": report.dwells,
            "failed": report.failed,
            "skipped": report.skipped,
        })

    def event(self, event: SensorEvent) -> None:
        self._write({"type": "event", "code": event.code, "at_ms": event.at_ms, **event.detail})

    def catalog(self, channels: Sequence[Channel], at_ms: int) -> None:
        pass  # チャンネルの一覧は DB にだけ書く

    def _write(self, record: dict[str, object]) -> None:
        self._stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._stream.flush()


class StoreWriter:
    """DB に書く。巡ごとに保持期間の削除も進める。"""

    def __init__(self, store: Store, started_ms: int) -> None:
        self._store = store
        self._started_ms = started_ms
        self._driver: str | None = None

    def observations(self, items: Sequence[Observation]) -> None:
        self._store.write_cycle(items)

    def cycle(self, report: CycleReport) -> None:
        now_ms = report.started_ms + round(report.actual_ms)
        self._store.write_status(at_ms=now_ms, state="running", cycle=report.cycle,
                                 planned_ms=report.planned_dwell_ms, actual_ms=report.actual_ms)
        self._store.purge(now_ms)

    def event(self, event: SensorEvent) -> None:
        if event.code == "generation_started":
            driver = event.detail.get("driver")
            self._driver = driver if isinstance(driver, str) else None
            self._store.write_status(at_ms=event.at_ms, state="running", driver=self._driver, started_ms=self._started_ms)
        self._store.write_event(event.code, event.at_ms, event.detail)

    def catalog(self, channels: Sequence[Channel], at_ms: int) -> None:
        self._store.write_catalog(channels, at_ms)
