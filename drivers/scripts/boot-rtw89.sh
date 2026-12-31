#!/bin/sh
# 起動時に、標準の rtw89 を改修版に入れ替える（drivers/README.md）。使うホストで root で実行する。
# wpp-rtw89.service（load）と wpp-rtw89-confirm.timer（confirm）から呼ぶ。
#
# 使い方: sh boot-rtw89.sh load|confirm|status|clear
#   load     改修版に入れ替える。$BASE/<カーネルの版>/ がなければ何もしない（標準のまま）
#   confirm  入れ替えから時間がたって改修版が読み込まれたままなら、試行中の印を消す
#   status   置いてある改修版、試行中の印、読み込まれているモジュールを表示する
#   clear    試行中の印を消す（前回の失敗を調べ終えてから）
#
# 再起動の繰り返しを防ぐ仕組み:
#   入れ替える前に試行中の印（$STATE/attempt）を作り、confirm が消す。起動時に印が残っていれば、
#   前回の起動で入れ替えの途中か直後に止まった（panic など）とみなし、入れ替えずに標準のまま動く。
#   印は人が調べてから clear で消す。
#
# 置き場所: $BASE/<カーネルの版>/ に 4 つの .ko と manifest（install-rtw89.sh が作る）。/lib/modules は変えない。
# WPP_RTW89_BASE、WPP_RTW89_STATE、WPP_BOOT_ID_FILE、WPP_SYSFS、WPP_STOCK_WAIT_S、WPP_ROUTE_WAIT_S は試験のときだけ変える。
set -eu

here=$(cd "$(dirname "$0")" && pwd)
. "$here/rtw89-common.sh"

BASE=${WPP_RTW89_BASE:-/opt/wifipulsepeek/rtw89}
STATE=${WPP_RTW89_STATE:-/var/lib/wpp-rtw89}
BOOT_ID_FILE=${WPP_BOOT_ID_FILE:-/proc/sys/kernel/random/boot_id}
ATTEMPT=$STATE/attempt
STOCK_WAIT_S=${WPP_STOCK_WAIT_S:-30}  # 起動直後に、udev が標準の rtw89 を読み込むのを待つ長さ
ROUTE_WAIT_S=${WPP_ROUTE_WAIT_S:-120}  # 起動直後に、管理用の IF に default route ができるのを待つ長さ

boot_id() { cat "$BOOT_ID_FILE"; }

# manifest に書いた sha256 と、置いてある .ko が一致することを確かめる
verify_manifest() {
    dir=$1
    [ -f "$dir/manifest" ] || { log "manifest がありません: $dir"; return 1; }
    for m in $RTW89_MODULES; do
        want=$(awk -v m="$m" '$1 == "module" && $2 == m { print $4 }' "$dir/manifest")
        [ -n "$want" ] || { log "manifest に $m がありません"; return 1; }
        [ -f "$dir/$m.ko" ] || { log "$m.ko がありません"; return 1; }
        got=$(sha256sum "$dir/$m.ko" | cut -d' ' -f1)
        [ "$got" = "$want" ] || { log "$m.ko の sha256 が manifest と違います"; return 1; }
    done
}

# udev が標準の rtw89 を読み込むのを待つ（読み込みの途中で入れ替えると、insmod がぶつかるため）
wait_stock_loaded() {
    i=0
    while [ $i -lt $STOCK_WAIT_S ]; do
        loaded rtw89_8852cu && return 0
        sleep 1
        i=$((i + 1))
    done
    return 1
}

# 起動直後は、管理用の IF の default route がまだないことがある（リンクが上がる前に unit が動く）。
# できるまで待つ。待っても違う IF に default route があるときは、そのあとの check_default_route が止める
wait_default_route() {
    i=0
    while [ $i -lt $ROUTE_WAIT_S ]; do
        [ -n "$(ip -o route show default)" ] && return 0
        sleep 1
        i=$((i + 1))
    done
    return 1
}

cmd_load() {
    require_root
    kver=$(uname -r)
    dir=$BASE/$kver
    if [ ! -d "$dir" ]; then
        log "カーネル $kver 向けの改修版がない。標準の rtw89 のまま動く（カーネルの更新の後は drivers/README.md の手順で置き直す）"
        exit 0
    fi
    if [ -e "$ATTEMPT" ]; then
        log "前回の入れ替えの印が残っている（$(tr '\n' ' ' < "$ATTEMPT")）。入れ替えずに標準のまま動く"
        die "前回の起動で、入れ替えの途中か直後に止まった可能性がある。調べてから boot-rtw89.sh clear で印を消す"
    fi
    verify_manifest "$dir" || die "改修版のファイルが manifest と合わない。標準のまま動く"
    verify_build "$dir" "$kver"
    [ "$(sysctl -n kernel.panic)" -gt 0 ] \
        || die "kernel.panic が 0 なので入れ替えない（drivers/README.md「panic 時の自動再起動」）"
    if ! wait_stock_loaded; then
        log "${STOCK_WAIT_S} 秒待っても rtw89 が読み込まれない（NIC がない）。入れ替えない"
        exit 0
    fi

    log "事前確認"
    wait_default_route || log "${ROUTE_WAIT_S} 秒待っても default route がない"
    check_default_route
    route_before=$ROUTE_DRIVERS
    check_rtw89_idle
    show_taint

    mkdir -p "$STATE"
    printf 'boot_id=%s\nkernel=%s\nstarted=%s\n' "$(boot_id)" "$kver" "$(date '+%F %T')" > "$ATTEMPT"
    sync
    if ! swap_to_build "$dir"; then
        rm -f "$ATTEMPT"  # panic ではない失敗。標準に戻したので、次の起動ではまた試す
        die "改修版に入れ替えられなかった。標準の rtw89 で動く"
    fi

    wait_rtw89_netdev || true
    log "事後確認"
    show_taint
    check_default_route_after "$route_before"
    log "完了。改修版の rtw89（$(awk '$1 == "source" { print $2 }' "$dir/manifest")）に入れ替えた。confirm で試行中の印を消す"
    # 10 分を今から数え直す。タイマーが動かないと印が消えず、次の起動で入れ替えなくなる
    if ! systemctl --no-block restart wpp-rtw89-confirm.timer; then
        log "警告: wpp-rtw89-confirm.timer を起動できない。10 分ほどたってから boot-rtw89.sh confirm を実行する"
    fi
}

cmd_confirm() {
    require_root
    if [ ! -e "$ATTEMPT" ]; then
        log "試行中の印はない"
        return 0
    fi
    attempt_boot=$(sed -n 's/^boot_id=//p' "$ATTEMPT")
    if [ "$attempt_boot" != "$(boot_id)" ]; then
        log "印は前回の起動のもの。消さずに残す（boot-rtw89.sh status で確かめる）"
        return 0
    fi
    taint=$(cat "$SYSFS/module/rtw89_core/taint" 2>/dev/null || echo -)
    case $taint in
        *O*)
            rm -f "$ATTEMPT"
            log "改修版の rtw89 が読み込まれたまま動いている。試行中の印を消した"
            ;;
        *)
            die "改修版の rtw89 が読み込まれていない（taint '$taint'）。印は残す"
            ;;
    esac
}

cmd_status() {
    kver=$(uname -r)
    log "カーネル: $kver"
    log "置いてある改修版: $(ls "$BASE" 2>/dev/null | grep -v '^bin$' | paste -sd' ' - || true)"
    if [ -f "$BASE/$kver/manifest" ]; then
        sed 's/^/    /' "$BASE/$kver/manifest"
    else
        log "このカーネル向けの改修版はない"
    fi
    if [ -e "$ATTEMPT" ]; then
        log "試行中の印: $(tr '\n' ' ' < "$ATTEMPT")（今の boot_id $(boot_id)）"
    else
        log "試行中の印: なし"
    fi
    show_taint
}

cmd_clear() {
    require_root
    rm -f "$ATTEMPT"
    log "試行中の印を消した。次の起動で入れ替える"
}

case ${1:-} in
    load) cmd_load ;;
    confirm) cmd_confirm ;;
    status) cmd_status ;;
    clear) cmd_clear ;;
    *) echo "使い方: $0 load|confirm|status|clear" >&2; exit 2 ;;
esac
