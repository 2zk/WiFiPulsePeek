#!/bin/sh
# 開発用: 手元のコミットを、SSH でつながるホストに入れる（docs/development.md）。
# コミット済みの内容（git archive）をホストの一時ディレクトリに展開し、install.sh を実行する。
# ホストでは、パスワードなしの sudo が要る。サービスは再起動しない（install.sh が方法を表示する）。
#
# 使い方: sh scripts/deploy.sh <SSH の接続先> [コミット（既定: HEAD）]
set -eu

[ $# -ge 1 ] || { echo "使い方: $0 <SSH の接続先> [コミット]" >&2; exit 2; }
host=$1
ref=${2:-HEAD}
cd "$(git rev-parse --show-toplevel)"

paths="LICENSE install.sh wpp config systemd"
# shellcheck disable=SC2086  # paths は空白で区切って渡す
if [ "$ref" = HEAD ] && [ -n "$(git status --porcelain -- $paths)" ]; then
    echo "deploy: コミットしていない変更がある。コミットしてから配置する" >&2
    exit 1
fi
commit=$(git rev-parse --short=12 "$ref^{commit}")

echo "deploy: $commit を $host に入れる" >&2
# shellcheck disable=SC2086,SC2029  # commit は手元で展開する
git archive --format=tar "$commit" $paths | ssh "$host" "set -eu
    dir=\$(mktemp -d)
    trap 'rm -rf \"\$dir\"' EXIT
    tar -x -C \"\$dir\"
    sudo -n env WPP_RELEASE=$commit sh \"\$dir/install.sh\""
