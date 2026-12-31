"""合成の DB を作る（表示の性能の確認用）。実際の観測ではなく、乱数で作った値を入れる。

使い方: python3 -m wpp.store.synthetic <DB のパス> [--days 30] [--seed 0]

実際と同じ巡回（TXE、JP、5/6GHz は 80MHz で受信し、すべての 20MHz を主チャンネルにする。1巡 57 回、約 45 秒）を
想定し、Store と同じ経路で observation とロールアップを書く。30 日分で observation は約 330 万行になる。
"""

import argparse
import random
import sys
from pathlib import Path

from wpp.aggregate.observation import (
    IFS_COLUMNS, NHM_COUNT_US, RSSI_BIN_COUNT, SNR_BIN_COUNT, ChannelBss, GroupAvailability, Observation,
)
from wpp.availability import Availability
from wpp.capture.plan import CyclePlanner, Step
from wpp.config import SamplingConfig, StorageConfig
from wpp.radio.channels import center_frequency_mhz
from wpp.radio.models import Channel
from wpp.store.db import Store

DAY_MS = 24 * 60 * 60 * 1000
SWITCH_MS = {20: 160, 80: 172}
CYCLES_PER_TRANSACTION = 50


def jp_txe_catalog() -> list[Channel]:
    numbers = {
        "2ghz": range(1, 15),
        "5ghz": [*range(36, 65, 4), *range(100, 145, 4)],
        "6ghz": range(1, 94, 4),
    }
    return [Channel(band, n, center_frequency_mhz(band, n)) for band, values in numbers.items() for n in values]


def synthetic_observation(rng: random.Random, step: Step, cycle: int, started_ms: int) -> Observation:
    busy = {"2ghz": 0.4, "5ghz": 0.08, "6ghz": 0.03}[step.unit.band]
    dwell = step.dwell_ms
    frames = int(rng.expovariate(1 / (busy * 3000))) + rng.randint(0, 20)
    mgmt = frames // 3
    data = frames // 10 * (3 if step.width_mhz == 80 else 1)
    ctrl = max(frames - mgmt - data, 0)
    bad = int(frames * rng.uniform(0.05, 0.5))
    hist = [0] * RSSI_BIN_COUNT
    for _ in range(min(frames, 200)):
        hist[min(max(int(rng.gauss(6, 2)), 0), RSSI_BIN_COUNT - 1)] += 1
    rssi_count = sum(hist)
    # FCS 不良の分（内数）。実測と同じく、弱い側に寄せる
    bad_share = bad / frames if frames else 0.0
    bad_hist = [int(count * min(1.0, bad_share * (1.6 if i < 6 else 0.6))) for i, count in enumerate(hist)]
    while sum(bad_hist) > bad:  # FCS 不良のフレームの数を超えないようにする
        bad_hist[bad_hist.index(max(bad_hist))] -= 1
    rssi_values = [index for index, count in enumerate(hist) if count]
    # 受信の品質。実測と同じく、SNR はおよそ信号強度 + 92 dB で、2.4GHz は CCK が多いので一部だけに付く。
    # FCS 不良のフレームの SNR は 0〜4 dB に寄せる
    ofdm_share = 0.3 if step.unit.band == "2ghz" else 1.0
    snr_hist, snr_bad_hist = [0] * SNR_BIN_COUNT, [0] * SNR_BIN_COUNT
    for index, (count, bad_count) in enumerate(zip(hist, bad_hist, strict=True)):
        good = int((count - bad_count) * ofdm_share)
        snr_hist[min(max(index - 2, 0), SNR_BIN_COUNT - 1)] += good
        snr_bad_hist[0] += int(bad_count * ofdm_share)
    snr_hist[0] += snr_bad_hist[0]
    snr_count = sum(snr_hist)
    snr_sum = sum((5 * i + 2) * c for i, c in enumerate(snr_hist))
    active = dwell - 200
    survey_busy = int(active * min(busy * rng.uniform(0.3, 1.7), 1.0))
    survey_rx = survey_busy * 3 // 4
    # busy の内訳（改修版の rtw89）。実測と同じく、2.4GHz は CCK が多く、5/6GHz に CCK はなく、EDCCA は 0
    cck_share = 0.8 if step.unit.band == "2ghz" else 0.0
    rx_cck, fa_cck = int(survey_rx * cck_share), int((survey_busy - survey_rx) * cck_share)
    bss = tuple(
        ChannelBss(
            channel=member.channel, visited=True, bss_primary=rng.randint(0, 6), bss_overlap=rng.randint(0, 8),
            ssid_count=rng.randint(0, 5), hidden_count=rng.randint(0, 2), bss_seen=rng.randint(0, 3),
            bssload_reports=(reports := rng.randint(0, 2)), cu_sum=reports * rng.randint(0, 200),
            cu_max=rng.randint(0, 255) if reports else None, sta_sum=reports * rng.randint(0, 10),
            sta_max=rng.randint(0, 20) if reports else None,
        )
        for member in (step.channel,)
    )
    supported = GroupAvailability(Availability.SUPPORTED)
    return Observation(
        started_ms=started_ms, cycle=cycle, band=step.unit.band, channel=step.channel.channel,
        frequency_mhz=step.channel.frequency_mhz, width_mhz=step.width_mhz, center_frequency_mhz=step.center_mhz,
        channels=step.channels, dwell_ms=dwell, guard_ms=0, switch_ms=SWITCH_MS[step.width_mhz], drops=0,
        frames_mgmt=mgmt, frames_ctrl=ctrl, frames_data=data, frames_other_primary=frames // 20,
        bytes_total=frames * 120, undecodable=0, retry_count=data // 8, retry_eligible=mgmt + data,
        fcs_good=frames, fcs_bad=bad, fcs_unverified=0, header_invalid=bad // 10, rssi_hist=tuple(hist),
        rssi_count=rssi_count, rssi_sum=sum((-100 + 5 * i + 2) * c for i, c in enumerate(hist)),
        rssi_min=-100 + 5 * min(rssi_values) if rssi_values else None,
        rssi_max=-100 + 5 * max(rssi_values) + 4 if rssi_values else None,
        rssi_bad_hist=tuple(bad_hist), rssi_bad_count=sum(bad_hist),
        rssi_bad_sum=sum((-100 + 5 * i + 2) * c for i, c in enumerate(bad_hist)),
        snr_hist=tuple(snr_hist), snr_count=snr_count, snr_sum=snr_sum,
        snr_bad_hist=tuple(snr_bad_hist), snr_bad_count=snr_bad_hist[0], snr_bad_sum=2 * snr_bad_hist[0],
        evm_count=snr_count, evm_sum=int(sum(((5 * i + 2) * 0.6 + 12) * 4 * c for i, c in enumerate(snr_hist))),
        airtime_est_us=frames * 150, airtime_rated_frames=frames, nav_us=ctrl * 60, bss=bss,
        survey_active_ms=active, survey_busy_ms=survey_busy, survey_rx_ms=survey_rx, survey_tx_ms=0,
        survey_detail_active_us=active * 1000, survey_rx_cck_us=rx_cck * 1000,
        survey_rx_ofdm_us=(survey_rx - rx_cck) * 1000, survey_fa_cck_us=fa_cck * 1000,
        survey_fa_ofdm_us=(survey_busy - survey_rx - fa_cck) * 1000, survey_edcca_us=0,
        **synthetic_ifs(step.unit.band, active, survey_busy),
        survey_nhm=(nhm := synthetic_nhm(step.unit.band, active, survey_busy)),
        # −62 dBm 以上は 2.4GHz だけで測る。−75 dBm 以上の 4 分の 1 にする
        survey_nhm_62_active_us=active * 1000 if step.unit.band == "2ghz" else None,
        survey_nhm_62_count=nhm[-1] // 4 if step.unit.band == "2ghz" else None,
        noise_sum=0, noise_count=0,
        availability={group: supported for group in
                      ("coverage", "frames", "fcs", "retry", "rssi", "airtime", "bss", "bss_load", "survey")},
    )


def synthetic_ifs(band: str, active_ms: int, busy_ms: int) -> dict[str, int]:
    """空き時間の長さの分布（改修版の rtw89）。実測と同じく、総数は busy に比例し、8us 以下は 0。
    2.4GHz は 8〜32us（SIFS を含む）が多く、5/6GHz は長い空き時間が多い。"""
    total = busy_ms * (25 if band == "2ghz" else 8)
    shares = (0.0, 0.69, 0.18, 0.08) if band == "2ghz" else (0.0, 0.40, 0.25, 0.15)
    counts = [int(total * share) for share in shares]
    return dict(zip(IFS_COLUMNS, (active_ms * 1000, *counts, total), strict=True))


def synthetic_nhm(band: str, active_ms: int, busy_ms: int) -> tuple[int, ...]:
    """空き時間の電波の強さの分布（改修版の rtw89）。実測と同じく、2.4GHz は背景と −75 dBm 以上の二山、
    5/6GHz は −100 dBm 前後の一山にする。"""
    total = (active_ms - busy_ms) * 1000 // NHM_COUNT_US
    shares = ((0, 0, 0, 0.04, 0.22, 0.20, 0.10, 0.08, 0.08, 0.08, 0.20) if band == "2ghz"
              else (0, 0.02, 0.23, 0.55, 0.19, 0.01, 0, 0, 0, 0, 0))
    return (active_ms * 1000, *(int(total * share) for share in shares))


def generate(path: Path, *, days: float, end_ms: int, seed: int = 0) -> int:
    """end_ms までの days 日分を書き、書いた observation の数を返す。"""
    rng = random.Random(seed)
    planner = CyclePlanner(jp_txe_catalog(), SamplingConfig(width_mhz=80))
    store = Store.open(StorageConfig(path, 3650, 3650))
    written = 0
    try:
        store.write_catalog(jp_txe_catalog(), end_ms)
        now = end_ms - int(days * DAY_MS)
        cycle = 0
        batch: list[Observation] = []
        while now < end_ms:
            for step in planner.steps():
                now += SWITCH_MS[step.width_mhz]
                batch.append(synthetic_observation(rng, step, cycle, now))
                now += step.dwell_ms
            cycle += 1
            if cycle % CYCLES_PER_TRANSACTION == 0:
                store.write_cycle(batch)
                written += len(batch)
                batch = []
        store.write_cycle(batch)
        written += len(batch)
    finally:
        store.close()
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m wpp.store.synthetic", description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, help="作る DB のパス（なければ作る。既存の DB に追記する）")
    parser.add_argument("--days", type=float, default=30.0, help="何日分を作るか（既定: 30）")
    parser.add_argument("--end-ms", type=int, default=None, help="最後の時刻（UTC の epoch ミリ秒。既定: 今）")
    parser.add_argument("--seed", type=int, default=0, help="乱数の種（既定: 0）")
    args = parser.parse_args(argv)
    import time
    end_ms = args.end_ms if args.end_ms is not None else time.time_ns() // 1_000_000
    count = generate(args.path, days=args.days, end_ms=end_ms, seed=args.seed)
    print(f"observation を {count} 行書いた: {args.path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
