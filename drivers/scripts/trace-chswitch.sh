#!/bin/sh
# チャンネル切替の時間の内訳を ftrace で測る。使うホストで root で実行する。
#
# 使い方: sudo sh trace-chswitch.sh <出力ファイル> <コマンド> [引数...]
#   例: sudo sh trace-chswitch.sh /tmp/wpp-trace.txt python3 -B -m wpp probe --driver rtw89_8852cu
#
# function_graph で、下の関数だけを記録する（set_ftrace_filter）。それぞれの所要時間が
# 入れ子で残る。あわせて cfg80211 の rdev_set_monitor_channel のイベントを有効にし、
# どの周波数に切り替えたかを同じバッファに残す。ドライバは変更しない（読むだけ）。
# 終わったら（失敗しても）ftrace の設定を元に戻す。
# 集計は summarize-chswitch.py で行う。
set -eu

T=/sys/kernel/tracing
EVENT=$T/events/cfg80211/rdev_set_monitor_channel/enable
FUNCS="
ieee80211_set_monitor_channel
_ieee80211_link_use_channel
_ieee80211_change_chanctx
ieee80211_hw_config
rtw89_ops_config
rtw89_ops_add_chanctx
rtw89_ops_change_chanctx
rtw89_ops_remove_chanctx
rtw89_ops_assign_vif_chanctx
rtw89_ops_unassign_vif_chanctx
rtw89_set_channel
__rtw89_set_channel
rtw8852c_set_channel
rtw8852c_set_txpwr
rtw89_btc_ntfy_switch_band
rtw8852c_rfk_band_changed
rtw89_chip_rfk_channel
rtw8852c_rfk_channel
rtw8852c_mcc_get_ch_info
rtw89_btc_ntfy_conn_rfk
rtw8852c_rx_dck
rtw8852c_iqk
rtw89_btc_ntfy_preserve_bt_time
rtw8852c_tssi
rtw8852c_dpk
rtw89_fw_h2c_rf_ntfy_mcc
"

if [ $# -lt 2 ]; then
    echo "usage: $0 <outfile> <command> [args...]" >&2
    exit 2
fi
out=$1
shift
[ "$(id -u)" -eq 0 ] || { echo "root で実行してください" >&2; exit 1; }
[ "$(cat $T/current_tracer)" = nop ] || { echo "ftrace は使用中です: $(cat $T/current_tracer)" >&2; exit 1; }

orig_clock=$(sed -n 's/.*\[\(.*\)\].*/\1/p' $T/trace_clock)
orig_buf=$(sed 's/ .*//' $T/buffer_size_kb)
orig_on=$(cat $T/tracing_on)

restore() {
    echo 0 > $T/tracing_on
    echo nop > $T/current_tracer
    echo > $T/set_ftrace_filter
    echo 0 > "$EVENT"
    echo 0 > $T/options/funcgraph-abstime
    echo 0 > $T/options/funcgraph-tail
    echo "$orig_clock" > $T/trace_clock
    echo "$orig_buf" > $T/buffer_size_kb
    echo > $T/trace
    echo "$orig_on" > $T/tracing_on
}
trap restore EXIT
trap 'exit 130' INT TERM

echo 0 > $T/tracing_on
echo > $T/trace
echo mono > $T/trace_clock
echo 8192 > $T/buffer_size_kb
for f in $FUNCS; do
    echo "$f" >> $T/set_ftrace_filter 2>/dev/null || echo "トレースできない関数を飛ばします: $f" >&2
done
echo function_graph > $T/current_tracer
echo 1 > $T/options/funcgraph-abstime
echo 1 > $T/options/funcgraph-tail
echo 1 > "$EVENT"
echo 1 > $T/tracing_on

status=0
"$@" || status=$?

echo 0 > $T/tracing_on
cat $T/trace > "$out"
echo "trace: $out ($(wc -l < "$out") 行)" >&2
exit $status
