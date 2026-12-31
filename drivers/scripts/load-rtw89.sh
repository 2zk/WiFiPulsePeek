#!/bin/sh
# 標準の rtw89 を外し、ビルドした rtw89 を読み込む。使うホストで root で実行する。
#
# 使い方: sudo sh load-rtw89.sh [ビルド先]
#   ビルド先: build-rtw89.sh のビルド先（既定 /tmp/wpp-rtw89-build）
#
# /lib/modules には何も置かず insmod で読み込むので、再起動すれば標準に戻る。
# 戻すときは restore-rtw89.sh を使う。読み込みに失敗したときは、ここで標準に戻す。
set -eu

here=$(cd "$(dirname "$0")" && pwd)
. "$here/rtw89-common.sh"

build=${1:-/tmp/wpp-rtw89-build}

require_root
verify_build "$build" "$(uname -r)"
[ "$(sysctl -n kernel.panic)" -gt 0 ] \
    || die "kernel.panic が 0 です。先に panic 時の自動再起動を設定してください（drivers/README.md「panic 時の自動再起動」）"

log "事前確認"
check_default_route
route_before=$ROUTE_DRIVERS
check_rtw89_idle
show_taint

swap_to_build "$build" || exit 1

wait_rtw89_netdev || true
log "事後確認"
show_taint
check_default_route_after "$route_before"
log "完了。戻すときは restore-rtw89.sh を実行する"
