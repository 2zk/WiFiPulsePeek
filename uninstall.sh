#!/bin/sh
# install.sh と drivers/scripts/install-rtw89.sh で入れたものを消す。
#
# 使い方:
#   sudo ./uninstall.sh           サービス、アプリ、改修版のドライバを消す。設定、DB、user は残す
#   sudo ./uninstall.sh --purge   設定、DB（観測の記録）、user / group も消す。元に戻せない
#
# 規制ドメイン、NetworkManager、kernel.panic の設定は消さない（自分で入れたものなので。docs/install.md「削除」）。
# WPP_ROOT は試験のときだけ使う。
set -eu

root=${WPP_ROOT:-}
app=$root/opt/wifipulsepeek
units=$root/etc/systemd/system
UNITS="wpp-lan-proxy.socket wpp-lan-proxy.service wpp-serve.service wpp-sensor.service
wpp-rtw89-confirm.timer wpp-rtw89-confirm.service wpp-rtw89.service"

log() { echo "uninstall: $*"; }
die() { echo "uninstall: 中止: $*" >&2; exit 1; }

purge=0
case ${1:-} in
    '') ;;
    --purge) purge=1 ;;
    *) sed -n '2,6s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || die "root で実行する（sudo ./uninstall.sh）"

for unit in $UNITS; do
    if [ -e "$units/$unit" ]; then
        systemctl disable --now "$unit" || die "$unit を止められない"
        rm "$units/$unit"
        log "消した: $unit"
    fi
done
systemctl daemon-reload

# 改修版のドライバが読み込まれていれば、標準に戻す。戻せなくても、再起動すれば標準になる
case $(cat "$root/sys/module/rtw89_core/taint" 2>/dev/null || true) in
    *O*)
        if [ -f "$app/rtw89/bin/restore-rtw89.sh" ] && sh "$app/rtw89/bin/restore-rtw89.sh"; then
            log "標準の rtw89 に戻した"
        else
            log "注意: 改修版の rtw89 が読み込まれたまま。再起動すると標準に戻る"
        fi
        ;;
esac

rm -rf "$app" "$root/var/lib/wpp-rtw89"
log "消した: $app"

if [ "$purge" -eq 0 ]; then
    log "完了。設定（$root/etc/wifipulsepeek）と DB（$root/var/lib/wifipulsepeek）は残した。消すときは --purge を付ける"
    exit 0
fi

rm -rf "$root/etc/wifipulsepeek" "$root/var/lib/wifipulsepeek"
for user in wpp-sensor wpp-serve; do
    if getent passwd "$user" > /dev/null; then userdel "$user"; fi
done
for group in wpp-serve wpp-data; do
    if getent group "$group" > /dev/null; then groupdel "$group"; fi
done
log "完了。設定、DB、user / group も消した"
