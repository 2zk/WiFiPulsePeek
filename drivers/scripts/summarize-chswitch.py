"""trace-chswitch.sh の出力から、チャンネル切替の時間の内訳を帯域ごとに集計する。

使い方: python3 summarize-chswitch.py <trace ファイル>

function_graph（funcgraph-abstime、funcgraph-tail あり）の行から、関数ごとの所要時間を拾う。
直前の rdev_set_monitor_channel のイベントの周波数（切替先）で帯域を決める。
mac80211 はモニタ IF のチャンネルを変えるとき、chanctx の unassign と assign を順に呼ぶ。
rtw89 はその両方でチャンネルの設定と較正を行うので、どちらの中の呼び出しかを分けて数える。
結果は Markdown の表で標準出力に出す。標準ライブラリだけを使う。
"""

from __future__ import annotations

import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable

# 関数呼び出しの終わり（"} /* name */"）か、葉（"name();"）で、所要時間が付く行
_DURATION = r"[+!#*@$]?\s*(?P<us>\d+(?:\.\d+)?) us"
_CLOSE = re.compile(r"\|\s*\d+\)\s*" + _DURATION + r"\s*\|\s*\}\s*/\*\s*(?P<name>[^\s*]+)")
_LEAF = re.compile(r"\|\s*\d+\)\s*" + _DURATION + r"\s*\|\s*(?P<name>[A-Za-z_][\w.]*)(?:\s*\[[\w]+\])?\(\);")
_ENTRY = re.compile(r"\|\s*\d+\)\s*\|\s*(?P<name>[A-Za-z_][\w.]*)(?:\s*\[[\w]+\])?\(\)\s*\{")
_EVENT = re.compile(r"rdev_set_monitor_channel:.*?control freq: (?P<freq>\d+)")

BAND_ORDER = ("2.4GHz", "5GHz", "6GHz")
_PHASES = {
    "rtw89_ops_unassign_vif_chanctx": "unassign",
    "rtw89_ops_assign_vif_chanctx": "assign",
}


def band_of(freq_mhz: int) -> str:
    if freq_mhz < 3000:
        return "2.4GHz"
    if freq_mhz < 5925:
        return "5GHz"
    return "6GHz"


def parse(lines: Iterable[str]) -> tuple[dict[str, dict[str, list[float]]], list[str]]:
    """帯域 → 関数の名前 → 所要時間（ms）の一覧と、名前の出現順を返す。

    unassign / assign の中の呼び出しは、名前の前に "unassign:" / "assign:" を付ける。
    """
    samples: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    order: list[str] = []
    band: str | None = None
    phase = ""
    for line in lines:
        event = _EVENT.search(line)
        if event:
            band = band_of(int(event.group("freq")))
            phase = ""
            continue
        entry = _ENTRY.search(line)
        if entry:
            phase = _PHASES.get(entry.group("name"), phase)
            continue
        match = _CLOSE.search(line) or _LEAF.search(line)
        if not match or band is None:
            continue
        name = match.group("name")
        key = name if name in _PHASES or not phase else f"{phase}:{name}"
        if name in _PHASES:
            phase = ""
        if key not in order:
            order.append(key)
        samples[band][key].append(float(match.group("us")) / 1000.0)
    return samples, order


def _p90(values: list[float]) -> float:
    if len(values) < 2:
        return values[0]
    return statistics.quantiles(values, n=10, method="inclusive")[-1]


def render(samples: dict[str, dict[str, list[float]]], order: list[str]) -> str:
    out: list[str] = []
    for band in BAND_ORDER:
        if band not in samples:
            continue
        out.append(f"### {band}")
        out.append("")
        out.append("| 関数 | 回数 | 中央値 ms | p90 ms | 最大 ms |")
        out.append("| --- | ---: | ---: | ---: | ---: |")
        for name in order:
            values = samples[band].get(name)
            if not values:
                continue
            out.append(
                f"| `{name}` | {len(values)} | {statistics.median(values):.2f} "
                f"| {_p90(values):.2f} | {max(values):.2f} |"
            )
        out.append("")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} <trace>", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8", errors="replace") as handle:
        samples, order = parse(handle)
    if not samples:
        print("集計できる行がありません", file=sys.stderr)
        return 1
    print(render(samples, order))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
