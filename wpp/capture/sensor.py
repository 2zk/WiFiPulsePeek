"""常駐受信とチャンネル巡回（docs/design.md「NIC の選択とモニタ IF」「安全装置」）。

構成は1スレッド。チャンネルの切替（iw）の間に届いたフレームはソケットの受信バッファに溜まり、
切替の完了の後に読む。dwell の窓は「切替完了から」で、カーネルの受信時刻がそれより前のフレームと、
radiotap の周波数が主チャンネルと違うフレームは捨てる。周波数のないフレームには
切替完了から GUARD_MS の guard を使う。

集計には、解析済みのフレーム記録をまとめた Dwell（dwell.py）だけを渡す。
"""

from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from wpp.capture.dwell import CycleReport, Dwell, SensorEvent, SensorSink
from wpp.capture.plan import BANDS, CyclePlanner, Step
from wpp.capture.source import PacketSocket, PacketSource
from wpp.clock import Clock
from wpp.commands import CommandRunner
from wpp.config import Config
from wpp.decode import DecodedFrame, decode_frame
from wpp.radio.channels import ChannelDiscoverer, ChannelError, ChannelSetter
from wpp.radio.devices import SYSFS_ROOT, DeviceDiscoverer, DeviceDiscoveryError, read_module_build
from wpp.radio.monitor import DEFAULT_MONITOR_NAME, MonitorInterface
from wpp.radio.regulatory import RegulatoryDomainVerifier
from wpp.radio.routes import RouteGuard
from wpp.radio.survey import SurveyReader

GUARD_MS = 50  # 周波数フィールドのない NIC で、切替完了から捨てる時間
CHANNEL_BACKOFF_SECONDS = (5.0, 300.0)  # 失敗したチャンネルの再試行の間隔（最初、最大）
DEVICE_BACKOFF_SECONDS = (1.0, 60.0)  # NIC を見失ったときの再検出の間隔（最初、最大）
IDLE_SLEEP_MAX_SECONDS = 5.0  # 1巡で1回も受信できなかったときに待つ上限


class DeviceLost(RuntimeError):
    """NIC かモニタ IF が消えた（抜去など）。cleanup して再検出する。"""


class Backoff:
    """指数バックオフ。キーごとに、失敗するたびに間隔を倍にする（上限あり）。"""

    def __init__(self, clock: Clock, initial: float, maximum: float) -> None:
        self._clock = clock
        self._initial = initial
        self._maximum = maximum
        self._state: dict[object, tuple[float, float]] = {}  # キー → (次に試してよい時刻, 間隔)

    def blocked(self, key: object) -> bool:
        state = self._state.get(key)
        return state is not None and self._clock.monotonic() < state[0]

    def fail(self, key: object) -> float:
        previous = self._state.get(key)
        delay = self._initial if previous is None else min(previous[1] * 2, self._maximum)
        self._state[key] = (self._clock.monotonic() + delay, delay)
        return delay

    def succeed(self, key: object) -> None:
        self._state.pop(key, None)

    def next_retry_in(self) -> float | None:
        if not self._state:
            return None
        return max(min(until for until, _ in self._state.values()) - self._clock.monotonic(), 0.0)


class Sensor:
    def __init__(
        self,
        config: Config,
        *,
        runner: CommandRunner,
        clock: Clock,
        open_source: Callable[[str], PacketSource] = PacketSocket,
        sysfs_root: Path = SYSFS_ROOT,
        monitor_name: str = DEFAULT_MONITOR_NAME,
        bands: Sequence[str] = BANDS,
    ) -> None:
        self._config = config
        self._runner = runner
        self._clock = clock
        self._open_source = open_source
        self._sysfs_root = sysfs_root
        self._monitor_name = monitor_name
        self._bands = tuple(bands)
        self._cycle = 0  # generation をまたいで数える
        self._completed = 0  # この run で終えた巡の数

    def run(self, sink: SensorSink, *, max_cycles: int | None = None) -> None:
        """巡回を続ける。max_cycles 巡で終える（None なら止まるまで）。

        route の変化、規制ドメインの不一致、モニタ IF の作成や cleanup の失敗は、例外のまま止まる。
        NIC の検出の失敗と抜去は、指数バックオフで再検出する。
        """
        route_guard = RouteGuard(self._runner)
        retry = Backoff(self._clock, *DEVICE_BACKOFF_SECONDS)
        self._completed = 0
        while max_cycles is None or self._completed < max_cycles:
            try:
                device = DeviceDiscoverer(self._runner, route_guard, self._sysfs_root).discover(self._config.radio.selector)
                RegulatoryDomainVerifier(self._runner).verify(device.phy, self._config.radio.expected_country)
                catalog = ChannelDiscoverer(self._runner).discover(device.phy)
            except (DeviceDiscoveryError, ChannelError) as error:
                self._wait_retry(sink, retry, "device_unavailable", error)
                continue
            planner = CyclePlanner(catalog, self._config.sampling, self._bands)
            if not planner.units:
                raise ChannelError("巡回できるチャンネルがない")
            sink.catalog(catalog, self._clock.now_ms())
            try:
                with MonitorInterface(self._runner, route_guard, device, self._monitor_name) as monitor:
                    source = self._open_source(monitor.name)
                    try:
                        retry.succeed("device")
                        module = read_module_build(device.driver, self._sysfs_root) if device.driver else {}
                        # 計測の条件を残し、変わったところを画面で見分けられるようにする
                        sampling = self._config.sampling
                        sink.event(SensorEvent("generation_started", self._clock.now_ms(), {
                            "driver": device.driver, "units": len(planner.units), "steps": len(planner.steps()),
                            "module_srcversion": module.get("srcversion"), "module_taint": module.get("taint"),
                            "dwell_ms": {band: sampling.dwell_ms(band) for band in self._bands},
                            "width_mhz": sampling.width_mhz,
                        }))
                        self._run_generation(sink, monitor, source, planner, max_cycles)
                    finally:
                        source.close()
            except DeviceLost as error:
                self._wait_retry(sink, retry, "device_lost", error)

    def _wait_retry(self, sink: SensorSink, retry: Backoff, code: str, error: Exception) -> None:
        delay = retry.fail("device")
        sink.event(SensorEvent(code, self._clock.now_ms(), {"retry_in_s": delay, "reason": type(error).__name__}))
        self._clock.sleep(delay)

    def _run_generation(
        self,
        sink: SensorSink,
        monitor: MonitorInterface,
        source: PacketSource,
        planner: CyclePlanner,
        max_cycles: int | None,
    ) -> None:
        backoff = Backoff(self._clock, *CHANNEL_BACKOFF_SECONDS)
        unsupported: set[object] = set()
        survey = SurveyReader(self._runner, monitor.name, self._sysfs_root)
        setter = ChannelSetter(self._runner)
        try:
            source.drops()
        except OSError as error:
            raise DeviceLost("受信ソケットを使えない") from error
        while max_cycles is None or self._completed < max_cycles:
            started = self._clock.monotonic()
            started_ms = self._clock.now_ms()
            planned = dwells = failed = skipped = 0
            for step in planner.steps():
                key = step.unit.key
                if key in unsupported or backoff.blocked(key):
                    skipped += 1
                    continue
                dwell = self._dwell(sink, monitor, source, setter, survey, step, backoff, unsupported)
                if dwell is None:
                    failed += 1
                    continue
                dwells += 1
                planned += step.dwell_ms
                sink.dwell(dwell)
            monitor.check_route()
            sink.cycle(CycleReport(
                self._cycle, started_ms, planned, (self._clock.monotonic() - started) * 1000, dwells, failed, skipped,
            ))
            self._cycle += 1
            self._completed += 1
            if dwells == 0:
                # すべてがバックオフ中なら、次に試せる時刻まで待つ（空回りしない）
                wait = backoff.next_retry_in()
                self._clock.sleep(min(wait if wait is not None else IDLE_SLEEP_MAX_SECONDS, IDLE_SLEEP_MAX_SECONDS))

    def _dwell(
        self,
        sink: SensorSink,
        monitor: MonitorInterface,
        source: PacketSource,
        setter: ChannelSetter,
        survey: SurveyReader,
        step: Step,
        backoff: Backoff,
        unsupported: set[object],
    ) -> Dwell | None:
        key = step.unit.key
        detail = {"band": step.unit.band, "channel": step.channel.channel, "width_mhz": step.width_mhz}
        set_started = self._clock.monotonic()
        try:
            setter.set_and_verify(
                monitor.name, step.channel, step.width_mhz, step.center_mhz if step.width_mhz != 20 else None,
            )
        except ChannelError as error:
            if not monitor.is_present():
                raise DeviceLost("モニタ IF が消えた") from error
            if error.unsupported:
                unsupported.add(key)
                sink.event(SensorEvent("channel_unsupported", self._clock.now_ms(), detail))
            else:
                delay = backoff.fail(key)
                sink.event(SensorEvent("channel_failed", self._clock.now_ms(), {**detail, "retry_in_s": delay}))
            return None
        backoff.succeed(key)
        switched = self._clock.monotonic()  # 窓と実観測時間はここ（切替完了）から
        switch_ms = (switched - set_started) * 1000
        window_ms = self._clock.now_ms()
        before = survey.read()
        try:
            source.drops()  # 切替の間の取りこぼしは、この dwell に数えない
            frames, dwell_ms, discarded, guarded = self._receive(source, step, switched, window_ms)
            drops = source.drops()
        except OSError as error:
            raise DeviceLost("受信ソケットでエラーが起きた") from error
        after = survey.read()
        return Dwell(
            step=step,
            cycle=self._cycle,
            started_ms=window_ms,
            dwell_ms=dwell_ms,
            switch_ms=switch_ms,
            guard_ms=GUARD_MS if guarded else 0,
            drops=drops,
            frames=frames,
            discarded=dict(discarded),
            survey=after.since(before) if after is not None else None,
        )

    def _receive(
        self, source: PacketSource, step: Step, switched: float, window_ms: int,
    ) -> tuple[tuple[DecodedFrame, ...], float, Counter, bool]:
        """切替完了から dwell の間フレームを受け取り、窓に入るものだけを返す。

        (フレーム, 実観測時間 ms, 捨てた数, guard を使ったか) を返す。
        """
        deadline = switched + step.dwell_ms / 1000
        frames: list[DecodedFrame] = []
        discarded: Counter = Counter()
        guarded = False
        current_mhz = step.channel.frequency_mhz
        while (remaining := deadline - self._clock.monotonic()) > 0:
            item = source.receive(remaining)
            if item is None:
                continue
            data, stamp_ns = item
            stamp_ms = stamp_ns / 1_000_000 if stamp_ns is not None else None
            if stamp_ms is not None and stamp_ms < window_ms:
                discarded["before_window"] += 1
                continue
            frame = decode_frame(data)
            frequency = frame.frequency_mhz
            if frequency is None:
                guarded = True
                if stamp_ms is None or stamp_ms < window_ms + GUARD_MS:
                    discarded["guard"] += 1
                    continue
            elif frequency != current_mhz:
                discarded["other_frequency"] += 1
                continue
            frames.append(frame)
        return tuple(frames), (self._clock.monotonic() - switched) * 1000, discarded, guarded
