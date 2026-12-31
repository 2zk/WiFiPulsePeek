#!/bin/sh
# モニタ IF の survey を一定間隔で読み、使用中のチャンネルの値を1行ずつ出す。
# 使うホストで、probe と並行して実行する。読むだけで、何も変更しない。
#
# 使い方: sh watch-survey.sh [モニタ IF 名] [最大秒数]
#   既定は wppmon0、180 秒。IF が現れるまで待ち、IF が消えたら終わる。
#
# 出力: 時刻(ms) 周波数(MHz) active(ms) busy(ms) rx(ms) tx(ms) noise(dBm)
set -eu

ifname=${1:-wppmon0}
limit=${2:-180}
start=$(date +%s)

while [ ! -e "/sys/class/net/$ifname" ]; do
    [ $(( $(date +%s) - start )) -lt "$limit" ] || exit 0
    sleep 0.2
done

while [ -e "/sys/class/net/$ifname" ]; do
    [ $(( $(date +%s) - start )) -lt "$limit" ] || exit 0
    now=$(date +%s%3N)
    iw dev "$ifname" survey dump 2>/dev/null | awk -v now="$now" '
        /frequency:/ { inuse = ($0 ~ /in use/); freq = $2; next }
        inuse && /noise:/ { noise = $2 }
        inuse && /channel active time:/ { active = $4 }
        inuse && /channel busy time:/ { busy = $4 }
        inuse && /channel receive time:/ { rx = $4 }
        inuse && /channel transmit time:/ { tx = $4 }
        END { if (freq != "") print now, freq, active + 0, busy + 0, rx + 0, tx + 0, noise }
    '
    sleep 0.5
done
