# load-rtw89.sh、restore-rtw89.sh、boot-rtw89.sh が読み込む共通の処理（単体では実行しない）。
# WPP_SYSFS は試験のときだけ変える（既定は /sys）。

# 依存の順。外すときは逆順。
RTW89_MODULES="rtw89_core rtw89_8852c rtw89_usb rtw89_8852cu"
RTW89_MODULES_REV="rtw89_8852cu rtw89_usb rtw89_8852c rtw89_core"
SYSFS=${WPP_SYSFS:-/sys}

log() { echo "[$(date +%H:%M:%S)] $*"; }
die() { echo "[$(date +%H:%M:%S)] 中止: $*" >&2; exit 1; }

require_root() {
    [ "$(id -u)" -eq 0 ] || die "root で実行してください（sudo）"
}

# 管理経路（このホストへの SSH などに使うネットワーク）の IF の driver（空白区切り）。
# /etc/wifipulsepeek/rtw89.env の MGMT_DRIVERS="..." の行（行頭から書く。最後の行が効く）で決める。
# ファイルは、なければ install-rtw89.sh が今の default route から作る。
# IF 名ではなく driver で決めるのは、USB の NIC の IF 名（enx...）が MAC アドレスを含むため。
# ファイルはあるのに値が取れないときや、driver の名前に使えない文字（行末のコメントなど）があるときは止まる。
# 環境変数 MGMT_DRIVERS があればファイルより優先する（試験のとき。sudo と unit では引き継がれない）。
RTW89_ENV=${WPP_RTW89_ENV:-/etc/wifipulsepeek/rtw89.env}
if [ -z "${MGMT_DRIVERS:-}" ] && [ -e "$RTW89_ENV" ]; then
    MGMT_DRIVERS=$(sed -n 's/^MGMT_DRIVERS=//p' "$RTW89_ENV" | tail -n 1 | tr -d "\"'\r")
    [ -n "$(echo "$MGMT_DRIVERS" | tr -d ' ')" ] \
        || die "$RTW89_ENV に MGMT_DRIVERS=\"...\" の行がない（行頭から書く）"
fi
MGMT_DRIVERS=${MGMT_DRIVERS:-}
case " $MGMT_DRIVERS " in
    *[!A-Za-z0-9_\ -]*|*" - "*) die "MGMT_DRIVERS に driver の名前に使えない文字がある（行末のコメントは書けない）: ${MGMT_DRIVERS}" ;;
esac

# netdev の driver の名前（仮想の IF などで driver がなければ -）
if_driver() {
    drv=
    if [ -e "$SYSFS/class/net/$1/device/driver" ]; then
        drv=$(basename "$(readlink -f "$SYSFS/class/net/$1/device/driver")")
    fi
    echo "${drv:--}"
}

# default route を持つ IF の driver（空白区切り、重複なし）。multipath の route は nexthop をすべて見る
default_route_drivers() {
    ip -o route show default | grep -o ' dev [^ ]*' | awk '{ print $2 }' | sort -u | while read -r dev; do
        if_driver "$dev"
    done | sort -u | paste -sd' ' -
}

# default route を持つ IF が、どれも管理用の driver の IF であることを確かめる。
# 有線と予備の Wi-Fi のように、default route が複数あってもよく、予備だけでもよい。
# 観測 NIC（rtw88 / rtw89）と driver のない IF（VPN など）は、MGMT_DRIVERS に書いてあっても認めない。
# IF 名は MAC アドレスを含むことがあるので、ログには driver だけを出す。
# 確かめた driver の並びを ROUTE_DRIVERS に残す（入れ替えの前後で比べるため）。
check_default_route() {
    [ -n "$MGMT_DRIVERS" ] \
        || die "管理経路の driver が決まっていない。$RTW89_ENV に MGMT_DRIVERS=\"...\" の行を書く（drivers/README.md「管理経路の driver」）"
    ROUTE_DRIVERS=$(default_route_drivers)
    [ -n "$ROUTE_DRIVERS" ] || die "default route がありません（管理用の driver: ${MGMT_DRIVERS}）"
    for drv in $ROUTE_DRIVERS; do
        case $drv in
            rtw88_* | rtw89_*) die "default route が観測 NIC の IF（driver ${drv}）にあります" ;;
            -) die "default route が driver のない IF（VPN など）にあります" ;;
        esac
        case " $MGMT_DRIVERS " in
            *" $drv "*) ;;
            *) die "default route が管理用でない IF（driver ${drv}）にあります（管理用の driver: ${MGMT_DRIVERS}）" ;;
        esac
    done
    log "default route: driver $ROUTE_DRIVERS"
}

# MGMT_DRIVERS が決まっていなければ、今の default route の IF の driver にして rtw89.env に書く。
# 観測 NIC や、driver のない IF（VPN など）に default route があるときは、check_default_route が止める
ensure_mgmt_drivers() {
    if [ -n "$MGMT_DRIVERS" ]; then
        check_default_route
        return 0
    fi
    MGMT_DRIVERS=$(default_route_drivers)
    [ -n "$MGMT_DRIVERS" ] || die "default route がないので、管理経路の driver を決められない"
    check_default_route
    mkdir -p "$(dirname "$RTW89_ENV")"
    {
        echo "# 管理経路の IF の driver（空白区切り）。drivers/README.md「管理経路の driver」"
        echo "MGMT_DRIVERS=\"$MGMT_DRIVERS\""
    } > "$RTW89_ENV"
    chmod 0644 "$RTW89_ENV"
    log "管理経路の driver を $RTW89_ENV に書いた: ${MGMT_DRIVERS}（予備の経路があれば、その driver も足す）"
}

# 事後確認。check_default_route に加え、事前（$1）と driver の並びが違えば警告する
# （有線が落ちて予備の Wi-Fi だけになった、など。管理経路は残っているので止めはしない）
check_default_route_after() {
    check_default_route
    [ "$ROUTE_DRIVERS" = "$1" ] \
        || log "警告: default route の driver が入れ替えの前（$1）と違う（${ROUTE_DRIVERS}）。管理経路を確かめる"
}

# driver が rtw89_8852cu の netdev を列挙する
rtw89_netdevs() {
    for d in "$SYSFS"/class/net/*; do
        [ -e "$d/device/driver" ] || continue
        drv=$(basename "$(readlink -f "$d/device/driver")")
        case $drv in rtw89_8852cu) basename "$d" ;; esac
    done
}

# rtw89 の netdev にモニタ IF がなく、どれも UP していないことを確かめる。
# モニタ IF は radiotap の type（803）で見分ける。IF 名は MAC アドレスを含むので出さない。
check_rtw89_idle() {
    for ifn in $(rtw89_netdevs); do
        [ "$(cat "$SYSFS/class/net/$ifn/type")" != 803 ] \
            || die "rtw89 にモニタ IF が残っています。先に削除してください"
        [ "$(cat "$SYSFS/class/net/$ifn/operstate")" != up ] \
            || die "rtw89 の IF が UP しています"
    done
}

loaded() { [ -d "$SYSFS/module/$1" ]; }

unload_rtw89() {
    for m in $RTW89_MODULES_REV; do
        if loaded "$m"; then
            rmmod "$m" || return 1
        fi
    done
}

load_stock_rtw89() {
    modprobe rtw89_8852cu
}

# 読み込まれている rtw89 の taint を表示する（O: out-of-tree、E: 署名なし。空なら標準）
show_taint() {
    for m in $RTW89_MODULES; do
        if loaded "$m"; then
            log "$m: taint='$(cat "$SYSFS/module/$m/taint")' srcversion=$(cat "$SYSFS/module/$m/srcversion" 2>/dev/null || echo -)"
        else
            log "$m: 読み込まれていない"
        fi
    done
}

# rtw89 の netdev が現れるまで待つ（最大 15秒）
wait_rtw89_netdev() {
    i=0
    while [ $i -lt 15 ]; do
        n=$(rtw89_netdevs | wc -l)
        if [ "$n" -gt 0 ]; then
            log "rtw89 の netdev: ${n} 個"
            return 0
        fi
        sleep 1
        i=$((i + 1))
    done
    log "警告: rtw89 の netdev が現れません"
    return 1
}

# ビルドしたモジュールが揃っていて、vermagic が対象のカーネルの標準のモジュールと同じことを確かめる
verify_build() {
    build=$1
    kver=$2
    for m in $RTW89_MODULES; do
        [ -f "$build/$m.ko" ] || die "ビルドしたモジュールがありません: $build/$m.ko"
        [ "$(modinfo -F vermagic "$build/$m.ko")" = "$(modinfo -k "$kver" -F vermagic "$m")" ] \
            || die "vermagic がカーネル $kver の標準と違います: $m"
    done
}

# 標準の rtw89 を外し、ビルドしたものを insmod する。失敗したら標準に戻して 1 を返す
swap_to_build() {
    build=$1
    log "標準の rtw89 を外す"
    unload_rtw89 || { log "rmmod に失敗しました（標準のモジュールのまま）"; return 1; }
    for m in $RTW89_MODULES; do
        log "insmod $m"
        if ! insmod "$build/$m.ko"; then
            log "読み込みに失敗したので、標準に戻す"
            unload_rtw89 || true
            load_stock_rtw89 || true
            show_taint
            return 1
        fi
    done
    return 0
}
