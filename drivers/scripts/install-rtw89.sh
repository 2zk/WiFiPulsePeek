#!/bin/sh
# ビルドした改修版の rtw89 を、起動時に入れ替えるための場所に置く（drivers/README.md）。
# 使うホストで root で実行する。
#
# 使い方: sudo sh install-rtw89.sh [ビルド先] [元の版]
#   ビルド先: build-rtw89.sh のビルド先（既定 /tmp/wpp-rtw89-build）。対象のカーネルの版は、ビルドしたモジュールの vermagic から決める
#   元の版: ビルドした drivers/rtw89 のコミットかリリースの版（manifest に残す。既定は wpp の版）
#
# 置くもの:
#   /opt/wifipulsepeek/rtw89/<カーネルの版>/  4 つの .ko と manifest（元の版、srcversion、sha256）
#   /opt/wifipulsepeek/rtw89/bin/             boot-rtw89.sh、restore-rtw89.sh、rtw89-common.sh
#   /etc/systemd/system/                      wpp-rtw89.service、wpp-rtw89-confirm.service、wpp-rtw89-confirm.timer
#   /etc/wifipulsepeek/rtw89.env              管理経路の driver（なければ、今の default route から作る）
# 有効にはしない（systemctl enable は手順書のとおりに別に行う）。/lib/modules は変えない。
# WPP_RTW89_BASE、WPP_UNIT_DIR、WPP_MODULES_ROOT、WPP_SYSFS は試験のときだけ変える。
set -eu

here=$(cd "$(dirname "$0")" && pwd)
. "$here/rtw89-common.sh"

BASE=${WPP_RTW89_BASE:-/opt/wifipulsepeek/rtw89}
UNIT_DIR=${WPP_UNIT_DIR:-/etc/systemd/system}
MODULES_ROOT=${WPP_MODULES_ROOT:-/lib/modules}
UNITS="wpp-rtw89.service wpp-rtw89-confirm.service wpp-rtw89-confirm.timer"

[ $# -le 2 ] || { echo "使い方: $0 [ビルド先] [元の版]" >&2; exit 2; }
build=${1:-/tmp/wpp-rtw89-build}
source=${2:-$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$here/../../wpp/__init__.py")}
case $source in
    ''|*[!0-9A-Za-z._+-]*) die "元の版に使えない文字がある: $source" ;;
esac

require_root
[ -f "$build/rtw89_core.ko" ] || die "ビルドしたモジュールがありません: $build"
# ほかのユーザーが /tmp に置いたものを、root で読み込まないようにする
owner=$(ls -ldn "$build" | awk '{ print $3 }')
case $owner in
    0|"${SUDO_UID:-0}") ;;
    *) die "ビルド先の持ち主が、root でも sudo を実行したユーザーでもない: $build" ;;
esac
kver=$(modinfo -F vermagic "$build/rtw89_core.ko" | cut -d' ' -f1)
[ -d "$MODULES_ROOT/$kver" ] || die "カーネル $kver が入っていません"
verify_build "$build" "$kver"
ensure_mgmt_drivers

dest=$BASE/$kver
log "改修版を $dest に置く（元の版 ${source}）"
mkdir -p "$BASE"
rm -rf "$dest.tmp"
mkdir "$dest.tmp"
{
    echo "kernel $kver"
    echo "source $source"
    echo "installed $(date '+%F %T')"
} > "$dest.tmp/manifest"
for m in $RTW89_MODULES; do
    install -m 0644 "$build/$m.ko" "$dest.tmp/$m.ko"
    echo "module $m $(modinfo -F srcversion "$build/$m.ko") $(sha256sum "$build/$m.ko" | cut -d' ' -f1)" >> "$dest.tmp/manifest"
done
chmod 0644 "$dest.tmp/manifest"
rm -rf "$dest.old"
if [ -e "$dest" ]; then mv "$dest" "$dest.old"; fi
mv "$dest.tmp" "$dest"
rm -rf "$dest.old"
sed 's/^/    /' "$dest/manifest"

log "スクリプトを $BASE/bin に置く"
mkdir -p "$BASE/bin"
for f in rtw89-common.sh boot-rtw89.sh restore-rtw89.sh; do
    install -m 0755 "$here/$f" "$BASE/bin/$f"
done

if [ -d "$here/../systemd" ]; then
    log "unit を $UNIT_DIR に置く（有効にはしない）"
    for unit in $UNITS; do
        install -m 0644 "$here/../systemd/$unit" "$UNIT_DIR/$unit"
    done
    if [ -z "${WPP_UNIT_DIR:-}" ]; then systemctl daemon-reload; fi
fi
log "完了。起動時に入れ替えるには: systemctl enable wpp-rtw89.service"
