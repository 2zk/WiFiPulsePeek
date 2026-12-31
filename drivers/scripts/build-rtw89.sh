#!/bin/sh
# rtw89 を out-of-tree でビルドする。使うホストで、一般ユーザーで実行する。
# 実行中のカーネルのヘッダ（/lib/modules/$(uname -r)/build）を使う。
# KVER を指定すると、そのカーネル向けにビルドする（入ったが、まだ再起動していない新しいカーネルなど）。
# カーネルの版が、対応する版（drivers/KERNEL_TAG。1行に1つ）のどれとも違えば止まる。版が違ってもビルドが通ることがあり、
# そのまま読み込むとカーネルが止まるおそれがあるため。承知のうえで試すときは WPP_ALLOW_OTHER_KERNEL=1 を付ける。
# 何もインストールしない（/lib/modules には置かない）。
#
# 使い方: [KVER=<カーネルの版>] build-rtw89.sh [ビルド先]
#   ビルド先: 既定は /tmp/wpp-rtw89-build（tmpfs なので再起動で消える）。
#             名前は wpp-rtw89 で始めること（中身を消してから作り直すため）。
#
# ビルドするのは rtw89_core、rtw89_usb、rtw89_8852c、rtw89_8852cu の4つだけ。
# それ以外のチップと PCI の設定は、コマンドラインで空にして外す。
# CONFIG_RTW89_DEBUG* や CONFIG_PM などは、実行中のカーネルの設定のまま使う。
set -eu

here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../rtw89" && pwd)
build=${1:-/tmp/wpp-rtw89-build}
kver=${KVER:-$(uname -r)}
kdir=/lib/modules/$kver/build

case $(basename "$build") in
    wpp-rtw89*) ;;
    *) echo "ビルド先の名前は wpp-rtw89 で始めてください: $build" >&2; exit 2 ;;
esac
# Ubuntu-7.0.0-48.48 のタグなら、7.0.0-48-generic などのカーネルに合う
supported=
for tag in $(cat "$here/../KERNEL_TAG"); do
    abi=${tag#Ubuntu-}
    abi=${abi%.*}
    case $kver in "$abi"-*) supported=1 ;; esac
done
if [ -z "$supported" ]; then
    tags=$(paste -sd' ' "$here/../KERNEL_TAG")
    if [ "${WPP_ALLOW_OTHER_KERNEL:-}" != 1 ]; then
        echo "カーネル $kver は、対応する版（${tags}）と版が違うのでビルドしません。標準の rtw89 で使ってください（drivers/README.md「対応するカーネル」）" >&2
        exit 1
    fi
    echo "警告: カーネル $kver は、対応する版（${tags}）と版が違います" >&2
fi

if [ ! -f "$kdir/Module.symvers" ]; then
    echo "カーネル $kver のヘッダがありません: $kdir" >&2
    exit 1
fi

rm -rf "$build"
mkdir -p "$build"
cp -p "$src"/* "$build"/

make -C "$kdir" M="$build" -j"$(nproc)" \
    CONFIG_RTW89_PCI= \
    CONFIG_RTW89_8851B= CONFIG_RTW89_8851BE= CONFIG_RTW89_8851BU= \
    CONFIG_RTW89_8852A= CONFIG_RTW89_8852AE= CONFIG_RTW89_8852AU= \
    CONFIG_RTW89_8852B_COMMON= \
    CONFIG_RTW89_8852B= CONFIG_RTW89_8852BE= CONFIG_RTW89_8852BU= \
    CONFIG_RTW89_8852BT= CONFIG_RTW89_8852BTE= \
    CONFIG_RTW89_8852CE= \
    CONFIG_RTW89_8922A= CONFIG_RTW89_8922AE= \
    modules

# 対象のカーネルの標準のモジュールと比べる。
# srcversion は、改修していないソースからビルドしても標準と違うことがある（表示するだけで、止めない）。
status=0
for m in rtw89_core rtw89_usb rtw89_8852c rtw89_8852cu; do
    ko=$build/$m.ko
    if [ ! -f "$ko" ]; then
        echo "できていません: $ko" >&2
        status=1
        continue
    fi
    built_vm=$(modinfo -F vermagic "$ko")
    std_vm=$(modinfo -k "$kver" -F vermagic "$m")
    if [ "$built_vm" != "$std_vm" ]; then
        echo "vermagic が標準と違います: $m ($built_vm / $std_vm)" >&2
        status=1
    fi
    built_sv=$(modinfo -F srcversion "$ko")
    std_sv=$(modinfo -k "$kver" -F srcversion "$m")
    if [ "$built_sv" = "$std_sv" ]; then same=same; else same=modified; fi
    printf '%-14s srcversion %s (%s)  sha256 %s\n' "$m" "$built_sv" "$same" \
        "$(sha256sum "$ko" | cut -c1-16)"
done
exit $status
