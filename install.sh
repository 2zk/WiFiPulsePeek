#!/bin/sh
# WiFiPulsePeek をこのホスト（systemd のある Linux）に入れる。更新にも同じものを使う。
# 手順と必要なものは docs/install.md にある。
#
# 使い方:
#   ./install.sh --check   必要なものがそろっているかを調べる（何も変更しない）
#   sudo ./install.sh      調べてから入れる
#
# 入れるもの:
#   アプリ  /opt/wifipulsepeek/releases/<版>/（使う版を /opt/wifipulsepeek/current で指す）
#   設定    /etc/wifipulsepeek/config.toml（なければ設定例を置く。あれば触らない）
#   DB      /var/lib/wifipulsepeek/（ディレクトリだけを作る）
#   unit    /etc/systemd/system/wpp-sensor.service、wpp-serve.service
#   user / group  wpp-sensor、wpp-serve（ログインしない system user）、wpp-data（DB を共有する group）
#
# サービスの有効化、起動、再起動はしない。規制ドメインと NetworkManager の設定も変えない（方法を表示する）。
# WPP_RELEASE は置く版の名前を変えるとき（scripts/deploy.sh）、WPP_ROOT と WPP_PYTHON は試験のときだけ使う。
set -eu

src=$(cd "$(dirname "$0")" && pwd)
root=${WPP_ROOT:-}
python=${WPP_PYTHON:-/usr/bin/python3}  # unit が使う Python
app=$root/opt/wifipulsepeek
etc=$root/etc/wifipulsepeek
data=$root/var/lib/wifipulsepeek
units=$root/etc/systemd/system
sysfs=$root/sys

errors=0
warnings=0
log() { echo "install: $*"; }
die() { echo "install: 中止: $*" >&2; exit 1; }
ok() { echo "  [ OK ] $*"; }
warn() { echo "  [注意] $*"; warnings=$((warnings + 1)); }
bad() { echo "  [不足] $*"; errors=$((errors + 1)); }

check_only=0
case ${1:-} in
    '') ;;
    --check) check_only=1 ;;
    *) sed -n '2,8s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
esac

# --- 確認（読み取りだけ） ---

check_commands() {
    if [ "$(uname -s)" != Linux ]; then
        bad "Linux が必要（このホストは $(uname -s)）"
    fi
    if [ -x "$python" ]; then
        if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
            ok "$("$python" --version)"
        else
            bad "Python 3.12 以上が必要（$python は $("$python" --version 2>&1)）"
        fi
    else
        bad "$python がない"
    fi
    for c in iw ip systemctl; do
        if command -v "$c" > /dev/null; then ok "$c"; else bad "$c がない"; fi
    done
}

# 設定（なければ設定例）から、観測 NIC の指定と国を読む
read_config() {
    config=$etc/config.toml
    if [ -d "$etc" ] && [ ! -x "$etc" ]; then  # 一般ユーザーには、設定があるかどうかも見えない
        warn "$etc を読めないので、NIC と規制ドメインは調べない（sudo を付けると調べる）"
        return 1
    fi
    if [ ! -e "$config" ]; then config=$src/config/config.example.toml; fi
    if [ ! -r "$config" ]; then
        warn "$config を読めないので、NIC と規制ドメインは調べない（sudo を付けると調べる）"
        return 1
    fi
    if ! values=$(cd "$src" && "$python" -B -c '
import sys
from pathlib import Path
from wpp.config import load_config
radio = load_config(Path(sys.argv[1])).radio
print(radio.selector.driver or "-", radio.selector.usb_path or "-", radio.expected_country)
' "$config" 2>&1); then
        bad "設定が正しくない（${config}）: $(echo "$values" | tail -n 1)"
        return 1
    fi
    driver=${values%% *}
    country=${values##* }
    usb_path=${values#* }
    usb_path=${usb_path%% *}
    ok "設定: $config"
}

# 設定に合う netdev を並べる。IF 名は MAC アドレスを含むことがあるので、表示はしない
matching_netdevs() {
    for d in "$sysfs"/class/net/*; do
        [ -e "$d/device/driver" ] || continue
        [ "$(cat "$d/type" 2>/dev/null)" != 803 ] || continue  # モニタ IF は除く
        if [ "$driver" != - ]; then
            [ "$(basename "$(readlink -f "$d/device/driver")")" = "$driver" ] || continue
        else
            case $(basename "$(readlink -f "$d/device")") in "$usb_path":*) ;; *) continue ;; esac
        fi
        basename "$d"
    done
}

check_nic() {
    if [ "$driver" != - ]; then label="driver $driver"; else label="USB path $usb_path"; fi
    devs=$(matching_netdevs)
    count=$(echo "$devs" | grep -c . || true)
    case $count in
        0) warn "観測 NIC（${label}）が見つからない。NIC をつなぎ、設定の [radio] を確かめる"; return ;;
        1) ok "観測 NIC: $label" ;;
        *) warn "観測 NIC（${label}）が $count 個ある。設定の [radio] を usb_path で書く"; return ;;
    esac
    if ip -o route show default | grep -q " dev $devs "; then
        bad "観測 NIC に default route がある。観測には、ネットワークの接続に使っていない NIC が要る"
    fi
    if command -v nmcli > /dev/null; then
        state=$(nmcli -g GENERAL.STATE device show "$devs" 2>/dev/null || true)
        case $state in
            ''|10|'10 '*) ;;  # 10 は unmanaged
            *) warn "観測 NIC を NetworkManager が管理している。外す設定は docs/install.md「NetworkManager の管理から外す」" ;;
        esac
    fi
}

check_country() {
    # 内蔵 Wi-Fi などが phy ごとに持つ値ではなく、最初にある global の値を見る
    current=$(iw reg get 2>/dev/null | awk '/^phy#/ { exit } /^country/ { sub(":", "", $2); print $2; exit }')
    if [ "$current" = "$country" ]; then
        ok "規制ドメイン: $country"
    else
        warn "規制ドメインが $country になっていない。このままでは観測を始めない。設定の方法は docs/install.md「規制ドメインを設定する」"
    fi
}

log "必要なものを調べる"
check_commands
if [ "$errors" -eq 0 ] && read_config; then
    check_nic
    check_country
fi
if [ "$errors" -gt 0 ]; then
    die "足りないものがある（${errors} 件）。docs/install.md「必要なもの」を見る"
fi
if [ "$check_only" -eq 1 ]; then
    log "確認だけを行った（注意 $warnings 件）。入れるときは sudo ./install.sh"
    exit 0
fi

# --- 導入 ---

[ "$(id -u)" -eq 0 ] || die "root で実行する（sudo ./install.sh）"

version=${WPP_RELEASE:-$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$src/wpp/__init__.py")}
case $version in
    ''|.*|*[!0-9A-Za-z._+-]*) die "版の名前に使えない文字がある: $version" ;;
esac

ensure_group() {
    getent group "$1" > /dev/null || groupadd --system "$1"
}
ensure_user() {  # ensure_user <名前> <主 group> [追加の group]
    if ! getent passwd "$1" > /dev/null; then
        useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid "$2" "$1"
    fi
    if [ -n "${3:-}" ]; then
        usermod --append --groups "$3" "$1"
    fi
}

ensure_group wpp-data
ensure_group wpp-serve
ensure_user wpp-sensor wpp-data
ensure_user wpp-serve wpp-serve wpp-data

install -d -o root -g root -m 0755 "$app" "$app/releases"
install -d -o root -g wpp-data -m 0750 "$etc"
# DB は sensor が書き、serve（wpp-data）が読む。新しいファイルも wpp-data にする（setgid）
install -d -o wpp-sensor -g wpp-data -m 2770 "$data"

# 途中で止まっても使っている版が壊れないように、別の名前で写してから入れ替える
release=$app/releases/$version
rm -rf "$release.tmp"
mkdir "$release.tmp"
for d in wpp config systemd; do
    cp -R "$src/$d" "$release.tmp/$d"
done
cp "$src/LICENSE" "$release.tmp/LICENSE"
find "$release.tmp" -type d -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root "$release.tmp"
chmod -R u=rwX,go=rX "$release.tmp"
rm -rf "$release.old"
if [ -e "$release" ]; then mv "$release" "$release.old"; fi
mv "$release.tmp" "$release"
rm -rf "$release.old"
# current がない瞬間を作らないように、置き換える
rm -f "$app/current.tmp"
ln -s "releases/$version" "$app/current.tmp"
"$python" -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$app/current.tmp" "$app/current"
log "アプリ: $release"

if [ ! -e "$etc/config.toml" ]; then
    install -o root -g wpp-data -m 0640 "$release/config/config.example.toml" "$etc/config.toml"
    log "設定例を置いた: $etc/config.toml"
fi

for unit in wpp-sensor.service wpp-serve.service; do
    install -o root -g root -m 0644 "$release/systemd/$unit" "$units/$unit"
done
systemctl daemon-reload

log "完了（${version}）"
if [ "$warnings" -gt 0 ]; then
    log "上の [注意] を先に片付ける（${warnings} 件）"
fi
if systemctl is-active --quiet wpp-sensor.service || systemctl is-active --quiet wpp-serve.service; then
    log "動いているサービスは前の版のまま。新しい版にするには、この順に再起動する:"
    echo "    sudo systemctl restart wpp-sensor.service"
    echo "    sudo systemctl restart wpp-serve.service"
else
    log "$etc/config.toml を確かめてから、サービスを起動する:"
    echo "    sudo systemctl enable --now wpp-sensor.service wpp-serve.service"
    log "起動したら、このホストのブラウザで http://127.0.0.1:8081/ を開く"
fi
