#!/bin/sh
# 読み込んだ rtw89 を外し、標準の rtw89（/lib/modules の署名つきのもの）に戻す。
# 使うホストで root で実行する。
#
# 使い方: sudo sh restore-rtw89.sh
#
# これで戻らないときは、再起動すれば標準のモジュールが読み込まれる
# （改修版は /lib/modules に置かず、自動で読み込む設定もしていないため）。
set -eu

here=$(cd "$(dirname "$0")" && pwd)
. "$here/rtw89-common.sh"

require_root

log "事前確認"
check_default_route
route_before=$ROUTE_DRIVERS
check_rtw89_idle
show_taint

log "rtw89 を外す"
unload_rtw89 || die "rmmod に失敗しました。再起動で標準に戻せます"
log "標準の rtw89 を読み込む"
load_stock_rtw89

wait_rtw89_netdev || true
log "事後確認"
show_taint
for m in $RTW89_MODULES; do
    [ -z "$(cat "/sys/module/$m/taint")" ] || die "$m が標準のモジュールではありません"
done
check_default_route_after "$route_before"
log "完了。標準の rtw89 に戻った（taint は再起動まで /proc/sys/kernel/tainted に残る）"
