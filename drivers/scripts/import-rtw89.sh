#!/bin/sh
# Ubuntu のカーネルの git から rtw89 のソースだけを取り出して drivers/rtw89/ に置く。
# 開発機で実行する（使うホストには何も入れない）。
#
# 使い方: drivers/scripts/import-rtw89.sh <作業ディレクトリ> <タグ>
#   作業ディレクトリ: git の取得に使う空のディレクトリ（リポジトリの外）
#   タグ: 使うカーネルと同じ版（例: Ubuntu-7.0.0-48.48）。drivers/KERNEL_TAG に書く（前の内容は消える）
#
# drivers/rtw89/ は、改修の前に一度この内容で置き換わる。改修を載せ直すときは、
# 取り込みを1つのコミットにしてから、改修の差分を当てる（drivers/README.md「新しいカーネルに合わせる」）。
set -eu

repo_url=https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux/+git/resolute
src_path=drivers/net/wireless/realtek/rtw89

if [ $# -ne 2 ]; then
    echo "使い方: $0 <作業ディレクトリ> <タグ>" >&2
    exit 2
fi
workdir=$1
tag=$2

top=$(cd "$(dirname "$0")/../.." && pwd)
dest=$top/drivers/rtw89

case $workdir in
    "$top"|"$top"/*) echo "作業ディレクトリはリポジトリの外にしてください" >&2; exit 2 ;;
esac

clone=$workdir/ubuntu-kernel
if [ ! -d "$clone/.git" ]; then
    # 履歴なし・blob は必要な分だけ・sparse で、rtw89 のディレクトリだけを取り出す
    git clone --depth 1 --filter=blob:none --sparse --branch "$tag" "$repo_url" "$clone"
fi
git -C "$clone" sparse-checkout set "$src_path"
git -C "$clone" -c advice.detachedHead=false checkout -q "$tag"

rm -rf "$dest"
mkdir -p "$dest"
cp -p "$clone/$src_path"/* "$dest"/
echo "$tag" > "$top/drivers/KERNEL_TAG"

commit=$(git -C "$clone" rev-parse HEAD)
kver=$(sed -n 's/^VERSION = //p; s/^PATCHLEVEL = //p; s/^SUBLEVEL = //p' "$clone/Makefile" | paste -sd. -)
echo "tag=$tag"
echo "commit=$commit"
echo "kernel=$kver"
echo "files=$(find "$dest" -type f | wc -l | tr -d ' ')"
