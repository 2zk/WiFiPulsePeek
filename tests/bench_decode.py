"""decode_frame の1フレームあたりの解析時間を測る。

実行: python -m tests.bench_decode [フレーム数]
unittest の自動検出には含めない（ファイル名が test_ で始まらない）。
"""

import platform
import random
import sys
import time

from tests import frames as f
from wpp.decode import decode_frame


def sample_frames() -> list[bytes]:
    """開発時に観測した構成（control frame が多い）に近い混ぜ方のフレーム群。"""
    ap, sta = f.mac(1), f.mac(2)
    beacon = f.capture(
        [f.tsft(1), f.rate(6), f.channel(5180), f.signal(-62), f.rx_flags()],
        f.beacon(ap, f.ssid_ie(b"example-net") + f.ds_ie(36) + f.bss_load_ie(4, 80)
                 + f.ht_operation_ie(36, 1, True) + f.vht_operation_ie(1, 42) + f.he_operation_ie() + b"\xdd\x10" + b"\x00" * 16),
    )
    data_vht = f.capture(
        [f.tsft(2), f.channel(5180), f.signal(-55), f.rx_flags(), f.ampdu(7), f.vht(((7, 2),), bandwidth=4)],
        f.data_frame(ap, sta, ap, from_ds=True, qos=True, protected=True, payload=b"\x00" * 1400),
    )
    data_he = f.capture(
        [f.tsft(3), f.channel(5180), f.signal(-58), f.rx_flags(), f.he(0x4020, 0x0006, 9 << 8, 0, 2, 2)],
        f.data_frame(sta, ap, ap, to_ds=True, qos=True, protected=True, payload=b"\x00" * 600),
    )
    ack = f.capture([f.tsft(4), f.channel(5180), f.rx_flags()], f.ack(sta))
    block_ack = f.capture([f.tsft(5), f.channel(5180), f.rx_flags()], f.rts(ap, sta) + b"\x00" * 12)
    multi_antenna = f.capture(
        [f.tsft(6), f.rate(1), f.channel(2412), f.signal(-70), f.rx_flags()],
        f.beacon(ap, f.ssid_ie(b"example-24") + f.ds_ie(1)),
        extra_words=([f.signal(-69), f.antenna(0)], [f.signal(-73), f.antenna(1)]),
    )
    mix = [beacon] * 5 + [data_vht] * 15 + [data_he] * 10 + [ack] * 45 + [block_ack] * 20 + [multi_antenna] * 5
    random.Random(1).shuffle(mix)
    return mix


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    frames = sample_frames()
    for data in frames:  # 事前に一巡
        decode_frame(data)
    started = time.perf_counter()
    for index in range(count):
        decode_frame(frames[index % len(frames)])
    elapsed = time.perf_counter() - started
    per_frame_us = elapsed / count * 1_000_000
    print(f"Python {platform.python_version()} / {platform.machine()} / {platform.system()}")
    print(f"{count} フレーム: {elapsed:.3f} 秒、1フレームあたり {per_frame_us:.2f} µs"
          f"（1コアで約 {1_000_000 / per_frame_us:,.0f} フレーム/秒）")


if __name__ == "__main__":
    main()
