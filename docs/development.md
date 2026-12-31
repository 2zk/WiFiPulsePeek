# 開発ガイド

## 環境

- Python 3.12 以上。標準ライブラリだけを使い、依存パッケージはないので、venv は要らない。
- unit test と pcap のリプレイは、Mac と Linux で動く。NIC を使うコマンド（`wpp probe`、`wpp sensor`）は Linux 専用で、`iw` と `ip` を使う。

```bash
# テスト（-W error で警告もエラーとして扱う）
python3 -W error -m unittest discover -s tests

# uv があれば、Python の版を選んで実行できる
uv run --no-project --python 3.12 python -W error -m unittest discover -s tests

# コマンドの入口
python3 -m wpp --help

# フレーム解析の速さ（1フレームあたりの時間）
python3 -m tests.bench_decode
```

新しい版の Python だけにある機能を使うと、手元では気づけないことがあります。3.12 でもテストを通してください。

## ディレクトリ構成

```text
wpp/                    Python パッケージ（python3 -m wpp <command>）
  __main__.py, cli.py   コマンドの入口。サブコマンドは probe / sensor / serve / replay
  commands.py           外部コマンドの実行（差し替え可能。子プロセスは LC_ALL=C で起動）
  clock.py              時計（差し替え可能。monotonic / now_ms / sleep）
  radio/                NIC の検出、モニタ IF、route の監視、規制ドメイン、チャンネル検出（Linux 専用）
  decode/               radiotap / 802.11 / IE の解析（OS に依存しない）
  probe.py              実機の能力確認
  config.py             設定ファイルの読み込み
  sensor.py, replay.py  sensor と replay のコマンド
  capture/              AF_PACKET での受信、チャンネル巡回、pcap の読み書き
                        dwell.py は受信の結果の記録（集計と保存へ渡すもの）
  aggregate/            dwell 単位の集計と airtime の推定
  output.py             sensor と replay の出力先（DB と JSONL）
  store/                SQLite、マイグレーション、ロールアップ、合成 DB
  serve.py              serve のコマンド
  web/                  API（api.py）、HTTP サーバ（server.py）、静的 UI（static/）
tests/
  frames.py             テスト用の 802.11 フレームの合成
  support.py            差し替え用の偽物（ScriptedRunner、FakeClock）
  test_*.py             unit test と結合テスト（ハードウェア不要）
config/                 設定の例
systemd/                unit
drivers/                改修版の rtw89 と、そのスクリプト（drivers/README.md）
docs/                   文書
```

設計は [design.md](design.md)、指標の定義は [metrics.md](metrics.md)、API は [api.md](api.md)、画面は [ui.md](ui.md) にあります。

## テストの方針

- テストファイルは `tests/test_<対象>.py` とし、`unittest` で書く。
- 外部コマンドは `tests.support.ScriptedRunner` に、時計は `tests.support.FakeClock` に差し替える。`ScriptedRunner` は想定外のコマンドが呼ばれるとテストを失敗させるので、`iw reg set` のような実行してはいけないコマンドを呼んでいないことも確かめられる。
- Linux 専用のコード（AF_PACKET、`iw`、`ip`）も、外部コマンドとソケットを差し替えて、ハードウェアなしでテストできるようにする。
- `tests/test_stdlib_only.py` で、`wpp/` が標準ライブラリしか import していないことを確かめている。
- テストに使うフレームと pcap は、テストの中で合成して一時ディレクトリに作る。実際に受信したものはリポジトリに入れない（`.gitignore` で `*.pcap` を除外している）。MAC アドレスは文書用の範囲（`00:00:5e:00:53:xx`）、IP アドレスも文書用の範囲だけを使う。

## 識別子を記録しない

MAC アドレス、SSID、BSSID、IP アドレスを、DB、ログ、文書、テスト、issue に残さないでください。`iw dev` と `ip` の出力や、USB の NIC の IF 名（`wlx` + MAC アドレス）にも含まれるので、貼り付ける前にマスクします。

## 実機で試す

管理に使っている回線（SSH が通っている IF）を切らないように、作業の前後で同じ確認をします。

```bash
ip -brief link
ip route show default          # 管理用の IF にあること。作業の前後で変わらないこと
LC_ALL=C iw reg get            # 規制ドメインが設定の expected_country と同じこと
iw dev                         # 終わった後に、モニタ IF（wppmon0）が残っていないこと
```

- あわせて、別の SSH 接続を新しく張れることを確かめる。default route が変わった、または SSH が不安定になったときは、作業を止めて復旧を優先する。
- モニタ IF が残ってしまったら、それだけを `sudo iw dev wppmon0 del` で消す。
- 観測 NIC は、どの SSID にも接続しない。probe や injection などの送信もしない。

インストールせずに試すときは、リポジトリをホストの一時ディレクトリに置いて実行します。モニタ IF の作成に root 権限が要ります。`-B` は、root 所有の `__pycache__` を作らないためです。

```bash
git archive --format=tar HEAD | ssh <ホスト> 'mkdir -p /tmp/wpp-dev && tar -xf - -C /tmp/wpp-dev'
```

### probe（NIC の能力の確認）

`wpp probe` は観測 NIC にモニタ IF を作り、各チャンネルを `--dwell-ms`（既定 2000ms）ずつ受信して、識別子を含まない JSON を標準出力に出します。進み具合は標準エラーに出ます。所要時間は「使えるチャンネル数 × (dwell + 切替の時間)」です。

```bash
ssh <ホスト> 'cd /tmp/wpp-dev && sudo python3 -B -m wpp probe --driver rtw89_8852cu' > probe.json
```

| オプション | 意味 |
| --- | --- |
| `--bands 2.4,5,6` | 対象の帯域（既定は `2.4,5`）。6GHz は規制ドメインで disabled でないチャンネルだけを使う |
| `--channels 36,40` | 対象のチャンネル番号。6GHz の番号は 2.4/5GHz と重なるので、重なる番号を指定するときは `--bands` で帯域を1つに絞る |
| `--width 80` | モニタ IF のチャンネル幅（20/40/80/160、既定 20）。まとまりに使えないチャンネルがあれば `width_unavailable` として飛ばす。2.4GHz は 40MHz だけ |
| `--dwell-ms 500` | 1チャンネルあたりの受信時間 |
| `--expected-country JP` | 期待する規制ドメイン（既定 `JP`）。違えば止まる |

選んだ NIC の phy に別のモニタ IF があると止まります。`wpp-sensor` が動いているときは、先に止めてください。

### sensor の短時間の実行

`wpp sensor` は設定ファイルに従って巡回し、dwell ごとの集計（observation）を DB に書きます。`--cycles` で巡数を決めて終え、`--jsonl` を付けると標準出力にも出します。設定は `config/config.example.toml` を元に作り、`storage.path` を `/tmp` の下にします。

```bash
ssh <ホスト> 'cd /tmp/wpp-dev && sudo python3 -B -m wpp sensor --config /tmp/wpp-dev/config.toml --cycles 3 --jsonl' > sensor.jsonl
```

出力の `type` は、`event`（状態の変化）、`observation`（1回の受信の集計）、`cycle`（1巡の実長と `overhead_ratio`）の3種類です。

## ハードウェアなしで試す

### 合成 DB

```bash
python3 -m wpp.store.synthetic /tmp/wpp-synthetic.db --days 30
```

実際と同じ巡回を想定した乱数の observation を、sensor と同じ経路で書きます。30 日分で約 330 万行、約 890MB、数分かかります。画面を見るときは、`storage.path` をこの DB にした設定で `python3 -m wpp serve --config <設定>` を実行します。

### replay（pcap から集計する）

`wpp replay <pcap>` は、radiotap 付きの 802.11 の pcap（libpcap の形式。pcapng は不可）を読み、sensor と同じ集計をして observation を JSONL で出します。root 権限もハードウェアも要りません。

```bash
python3 -m wpp replay capture.pcap --width 80 > observations.jsonl
```

- pcap には巡回の記録がないので、radiotap の周波数と受信時刻から dwell を再現する。同じ周波数が続く間を1つの dwell とし、切替の直後 500ms の間に届いた前の dwell の周波数のフレームは捨てる。
- dwell の長さは最初のフレームから次の dwell の最初のフレームまで。切替時間と drops は 0、survey は null になる。
- 受信した幅は pcap からわからないので `--width`（20 か 80、既定 20）で与える。
- pcap には他人の通信の識別子や中身が入る。調査で取るときは、目的・保存先・削除時期を決めてから取り、リポジトリや issue に入れない。

## 手元のコミットをホストに入れる

コミットした内容を SSH で送り、ホストの `install.sh` を実行します。ホストでは、パスワードなしの sudo が要ります。版の名前はコミットの短い ID になります。サービスは再起動しないので、表示される手順で再起動します。

```bash
sh scripts/deploy.sh <ホスト>
```
