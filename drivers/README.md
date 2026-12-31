# 改修版の rtw89（任意）

TP-Link Archer TXE70UH/A（RTL8852CU）のドライバ rtw89 を、受信専用の観測に向くよう改修したものです。標準のドライバでも WiFiPulsePeek は動きます。改修版にすると、次のことができるようになります。

| 項目 | 標準 | 改修版 |
| --- | --- | --- |
| 電波の使用時間（survey の busy / rx / tx） | 出ない | 出る |
| 雑音の大きさと分布、busy の内訳、空き時間の回数 | 出ない | 出る |
| 信号強度 | 一部のフレームだけに付く | 制御フレームと壊れたフレーム（FCS 不良）にも付く |
| SNR と EVM | 出ない | 出る（OFDM 以上のフレーム） |
| チャンネルの切替 | 約 485ms | 約 160ms |

## 注意

- **カーネルのモジュールなので、不具合があるとホストが止まります。** 手元で電源を操作できるホストで使ってください。無保証です。
- 送信の処理、送信出力、規制ドメイン、DFS は変えていません。ただし、モニタ IF だけのときは送信のための較正を省くので、**改修版ではモニタ IF から送信（injection）しないでください**。ほかの IF を足すと、標準と同じ較正に戻ります。
- 署名のないモジュールなので、Secure Boot が有効だと読み込めません。Secure Boot を切ると、起動時の改ざんの検査がなくなります。切るかどうかは、そのことを承知のうえで決めてください。

## 対応するカーネル

Ubuntu 26.04 の次の版だけです（[KERNEL_TAG](KERNEL_TAG)）。

| カーネル | 確認したこと |
| --- | --- |
| `7.0.0-48` | ビルドと、実機での動作 |
| `7.0.0-56` | ビルドと、実機での動作。元の rtw89 のソースは `7.0.0-48` と同じ |

ほかの版では `build-rtw89.sh` が止まります。版が違ってもビルドが通ることがありますが、カーネルの中の決まりが変わっていると、読み込んだときに止まるおそれがあるためです。

カーネルが更新されると、改修版は使われず、標準のドライバで動き続けます。新しい版に対応したリリースが出たら、もう一度「入れる」の手順を行ってください。対応している版なら、再起動の前に `KVER=<新しい版> sh drivers/scripts/build-rtw89.sh` でビルドして置いておくと、再起動の後も改修版で動きます（新しい版の `linux-headers` が要ります）。

## ライセンス

`drivers/rtw89/` は Linux カーネルのソースとその改修で、元と同じ **GPL-2.0 OR BSD-3-Clause** です（各ファイルの SPDX の表示のとおり。全文は [LICENSES/](LICENSES/)）。著作権は各ファイルの先頭に書かれた権利者にあります。`drivers/scripts/` と `drivers/systemd/` は、アプリと同じ MIT です。

## 入れる

先に [docs/install.md](../docs/install.md) の手順でアプリを入れ、標準のドライバで動くことを確かめておきます。展開したリリースのディレクトリで実行します。

### 1. panic 時の自動再起動

カーネルが止まったときに、10 秒後に自動で再起動するようにします。設定していないと、改修版を読み込みません。

```bash
echo 'kernel.panic = 10' | sudo tee /etc/sysctl.d/90-wpp-kernel-panic.conf
```

```bash
sudo sysctl -w kernel.panic=10
```

panic にならずに固まった場合は、自動では戻りません。手で電源を入れ直してください。

### 2. ビルドする

`gcc`、`make`、カーネルのヘッダを使います。一般ユーザーで実行します。

```bash
sudo apt install build-essential linux-headers-$(uname -r)
```

```bash
sh drivers/scripts/build-rtw89.sh
```

作るのは `rtw89_core`、`rtw89_usb`、`rtw89_8852c`、`rtw89_8852cu` の4つだけです。`/tmp/wpp-rtw89-build` に置き、システムには何も入れません。

### 3. 置く

```bash
sudo sh drivers/scripts/install-rtw89.sh
```

`/opt/wifipulsepeek/rtw89/<カーネルの版>/` にモジュールを、`/etc/systemd/system/` に unit を置きます。`/lib/modules` は変えず、まだ有効にもしません。

### 4. 有効にして入れ替える

```bash
sudo systemctl enable wpp-rtw89.service
```

```bash
sudo systemctl stop wpp-sensor.service && sudo systemctl restart wpp-rtw89.service; sudo systemctl start wpp-sensor.service
```

画面の上の NIC の表示が「改修版」になれば成功です。くわしい状態は次で見られます。

```bash
sudo sh /opt/wifipulsepeek/rtw89/bin/boot-rtw89.sh status
```

## 管理経路の driver

入れ替えの前後に、default route を持つ IF が管理経路（SSH などに使うネットワーク）の driver のものであることを確かめ、違えば止まります。driver は `/etc/wifipulsepeek/rtw89.env` で決めます。ファイルがなければ、`install-rtw89.sh` が今の default route から作ります。

```text
MGMT_DRIVERS="r8169"
```

- 有線と予備の Wi-Fi のように経路が2つあるときは、`MGMT_DRIVERS="ax88179_178a iwlwifi"` のように空白で区切って書きます。
- 1行で、行頭から書きます。行末のコメントは書けません。
- 観測 NIC（rtw88 / rtw89）と、VPN のように driver のない IF に default route があるときは、設定によらず止まります。

## しくみ

起動するとまず標準の rtw89 が読み込まれ、その後に `wpp-rtw89.service` が改修版に入れ替えます。次のときは標準のまま動きます。

- そのカーネル向けの改修版がない、ファイルの sha256 が合わない、`kernel.panic` が 0、管理経路を確かめられない、モニタ IF がある。
- 前の起動で、入れ替えの途中か直後に止まった。入れ替える前に印（`/var/lib/wpp-rtw89/attempt`）を付け、入れ替えてから 10 分動き続けたら `wpp-rtw89-confirm.timer` が消します。起動時に印が残っていれば入れ替えないので、再起動を繰り返しません。原因を調べ終えたら、次で印を消します。

```bash
sudo sh /opt/wifipulsepeek/rtw89/bin/boot-rtw89.sh clear
```

## 標準に戻す

次の起動から標準にします。

```bash
sudo systemctl disable wpp-rtw89.service
```

再起動せずに今すぐ戻すときは、続けて次を実行します。戻らなければ再起動します。

```bash
sudo systemctl stop wpp-sensor.service && sudo sh /opt/wifipulsepeek/rtw89/bin/restore-rtw89.sh; sudo systemctl start wpp-sensor.service
```

`uninstall.sh` は、改修版もまとめて消します。

---

ここからは、改修する人向けの説明です。

## 元にしたソース

| 項目 | 値 |
| --- | --- |
| リポジトリ | `https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux/+git/resolute` |
| タグ | `Ubuntu-7.0.0-48.48`（commit `4677aea1eed99640ebca409887bb9ce7871ffe06`、カーネル 7.0.14）。`Ubuntu-7.0.0-56.56`（commit `c7e953e0f34830fa9d7cef33643a7ce68eed4c8c`、カーネル 7.0.14）でも、このディレクトリの中身は同じ |
| ディレクトリ | `drivers/net/wireless/realtek/rtw89/`（98 ファイル） |

このリポジトリの最初のコミットが無改修の取り込みで、次のコミットが改修です。改修のすべては次で見られます。

```bash
git diff $(git rev-list --max-parents=0 HEAD) -- drivers/rtw89
```

### 新しいカーネルに合わせる

1. 今の改修を差分にしておきます: `git diff <前の取り込みのコミット> -- drivers/rtw89 > /tmp/rtw89.patch`
2. 使うカーネルと同じ版のタグを取り込みます。`KERNEL_TAG` も書き換わります: `drivers/scripts/import-rtw89.sh <リポジトリの外の空のディレクトリ> Ubuntu-<版>`
3. `drivers/rtw89` が前の取り込みと同じ（`git diff <前の取り込みのコミット> -- drivers/rtw89` が空）なら、`git checkout -- drivers` で戻し、`KERNEL_TAG` に新しいタグの行を足すだけにします。mac80211 と cfg80211 の変更が影響しないことを確かめ、ビルドして実機で試します。違うときは、取り込みだけをコミットして次へ進みます。
4. 改修を当てます: `git apply -3 /tmp/rtw89.patch`
5. 差分が前と同じことを確かめてからコミットし、実機で確かめます。

起動時の入れ替えをせずに試すときは、`build-rtw89.sh` の後に `sudo sh drivers/scripts/load-rtw89.sh` で読み込みます。再起動すれば標準に戻ります。

## 改修の内容

改修した箇所には `WiFiPulsePeek:` のコメントを付けています。どれも、モニタ IF だけのときに効きます（最後の1つを除く）。

| 改修 | 内容 | ファイル |
| --- | --- | --- |
| survey | ハードウェアの測定（IFS-CLM）を 100ms の窓で繰り返し、今のチャンネルの active / busy / rx / tx の累計を survey で返す | `phy.c`、`core.c`、`mac80211.c` |
| 較正の省略 | チャンネルを切り替えるとき、受信に要る較正（RX DCK、IQK）だけを行い、送信のための較正（TSSI、DPK）と BT 共存の待ちを省く。切替の途中で使わないチャンネルに戻すときは較正しない。モニタ以外の IF を足したときは、今のチャンネルで標準と同じ較正をやり直す | `core.c`、`rtw8852c.c`、`mac80211.c` |
| 制御フレームの信号強度 | 制御フレームも PPDU 状態と対応付け、信号強度を付ける | `core.c` |
| 雑音レベル | 同じ窓で NHM（電波の強さの分布）も測り、受信中でない時間の平均を survey の noise で返す | `phy.c`、`rtw8852c.c`、`mac80211.c` |
| busy の内訳 | 受信、誤検出、EDCCA の時間と、空き時間の回数、電波の強さの分布を、sysfs の `monitor_survey` で返す | `phy.c`、`core.c` |
| FCS 不良の信号強度 | 壊れたフレームにも PPDU 状態を報告させる | `mac.c` |
| SNR と EVM | 自分宛てでないフレームの SNR と EVM も読み、radiotap に付けて渡す | `core.c`、`core.h` |
| −62 dBm の区切り | 2.4GHz だけ、−62 dBm 以上の時間も数える | `phy.c`、`core.h` |
| 短すぎるフレーム | 802.11 の部分が 4 バイト以下のフレームを捨てる。mac80211 が警告を出すのを防ぐ。モニタ IF の有無によらない | `core.c` |

### radiotap の受信の品質

SNR と EVM は、radiotap の TLV（`IEEE80211_RADIOTAP_TLV`、ビット 28）の後ろに、vendor namespace の TLV として付けます。mac80211 は `RX_FLAG_RADIOTAP_TLV_AT_END` のとき、ドライバが積んだ TLV をそのまま radiotap に写します（HE、EHT の TLV と並ぶ）。

| 位置 | 長さ | 内容 |
| --- | ---: | --- |
| 0 | 2 | 種類 30（vendor namespace、le16） |
| 2 | 2 | 長さ 12（le16） |
| 4 | 3 | OUI `02:57:50`（ローカル管理のビットを立てた、この改修だけの値） |
| 7 | 1 | sub namespace 0 |
| 8 | 2 | vendor の種類 1（le16） |
| 10 | 2 | 予約（0） |
| 12 | 1 | SNR（dB、0〜63） |
| 13 | 1 | EVM の最小（0.25 dB 単位） |
| 14 | 1 | EVM の最大（0.25 dB 単位。1 ストリームでは意味を持たない） |
| 15 | 1 | 予約（0） |

- 付くのは、PPDU 状態と対応し、IE01 に値のあったフレーム（OFDM 以上）だけ。CCK のフレームには付かない。
- wpp は OUI、sub namespace、種類が合い、長さが 12 以上のものだけを読む（`wpp/decode/radiotap.py`）。

### sysfs の monitor_survey

`/sys/class/net/<モニタ IF>/device/monitor_survey`（USB インタフェースのデバイスの属性。読み取り専用で、一般ユーザーで読める）。モニタ IF だけで survey を測っている間、今のチャンネルの累計を「名前 値」の行で返します。survey と同じく、チャンネルを設定するたびに 0 に戻るので、dwell の前後の差で使います。測っていないとき（モニタ以外の IF がある、`monitor_survey_detail=N`）は空です。

| 名前 | 意味 |
| --- | --- |
| `frequency` | 今のチャンネルの周波数（MHz）。iw の survey の `[in use]` と同じ |
| `windows` | 足した窓の数 |
| `active_us`、`busy_us`、`tx_us` | survey の active / busy / tx と同じ値（us） |
| `cck_rx_us`、`ofdm_rx_us` | CCK と OFDM の CCA の時間（誤検出を除く）。足すと survey の rx（窓ごとの頭打ちの前） |
| `cck_fa_us`、`ofdm_fa_us` | CCK と OFDM の誤検出の時間 |
| `edcca_us` | EDCCA の時間（CCA なし）。接続していない rtw89 はしきい値を事実上無効にするので、起動の約 2 秒後からは強い電波があっても 0 |
| `ifs_upper_us` | 空き時間の 4 区間の上端（us）。区間はレジスタの単位で [下端, 上端] なので、厳密には上端 + 1 単位未満 |
| `ifs_count` | 区間ごとの空き時間の回数。最後の区間より長い空き時間は数えない |
| `ifs_total` | 空き時間の総数（区間によらない）。区間ごとの回数の和はこれ以下になる |
| `ifs_saturated` | どこかの区間の回数が欄の上限（1 窓で 8852C は 65535、ほかの AX のチップは 255）に達した窓の数。0 でなければ、その区間の回数は実際より少ない |
| `nhm_windows` | NHM を足した窓の数。NHM を測っていない dwell（`monitor_noise=N` など）では、この行と `nhm_count`、`nhm_over_62` は出ない |
| `nhm_count` | NHM の 12 区間ごとの数（1 つが 4us）。wpp は区間 0〜10 を DB に残す。区切りを変えるときは `wpp/aggregate/observation.py` の `NHM_EDGES_DBM` と、版の違う数を見分ける方法も合わせる。区間 0 は −106 dBm 未満、区間 1〜9 は −106、−103、−100、−97、−94、−91、−88、−85、−81、−75 dBm で区切った区間、区間 10 は −75 dBm 以上 −1 dBm 未満、区間 11 は −1 dBm 以上（upstream の回避策の区間。雑音の計算には含めない）。しきい値は負の数になるので出さない（どの行も 0 以上の整数にする） |
| `nhm_over_62` | 区間 10 のうち −62 dBm 以上 −1 dBm 未満の数（1 つが 4us）。2.4GHz だけで出る。2.4GHz ではしきい値の −106 dBm の代わりに −62 dBm で区切るので、`nhm_count` の区間 0 はいつも 0 で、−106 dBm 未満は区間 1 に入る |

- 内訳は窓の長さで頭打ちにしないので、合計が `busy_us` を超えることがある。
- 区間のしきい値は upstream の初期化のときに単位 32us で計算されたまま（64、256、1024、4096us のつもり）で、100ms の窓の単位は 4us なので、実際の上端は 8、32、128、512us になる見込み。表示される `ifs_upper_us` は、今の窓の単位で換算した値。8852C の回数のレジスタは、upstream の rtw89 が読む AX 共通の場所と違うので、8852C のときは別の場所から読む。T1（8us 以下）は SIFS より短いので 0 になる。
- 読むときに wiphy のロックを取り、survey と同じ時点の値にする。iw の survey とは別に読むので、間に窓が終わると 1 窓分ずれることがある。

```bash
cat /sys/class/net/wppmon0/device/monitor_survey
```

### モジュールパラメータ（rtw89_core）

改修版を読み込んだまま、実行中に標準の動作へ戻して比べられるようにしています（どちらも既定は `Y`）。

| パラメータ | `N` にしたとき |
| --- | --- |
| `monitor_rx_only_rfk` | 較正の省略をやめ、標準と同じ較正をする |
| `monitor_ctrl_ppdu_sts` | 制御フレームへの信号強度の付与をやめ、制御フレームを PPDU 状態なしで渡す |
| `monitor_noise` | NHM を測らない（survey に noise を付けない）。次の切替から効く |
| `monitor_survey_detail` | `monitor_survey` を空にする（ロックも取らない）。足し合わせはメモリの上だけなので続ける |
| `monitor_bad_fcs_sts` | CRC の正しい PPDU だけに PPDU 状態を報告させる（FCS 不良のフレームに信号強度が付かない）。次の切替から効く |
| `monitor_rx_quality` | radiotap に SNR と EVM を付けない。すぐに効く |

```bash
echo N | sudo tee /sys/module/rtw89_core/parameters/monitor_rx_only_rfk
```

survey はパラメータで止められません。止めるときは標準のモジュールに戻します。

改修は送信、送信出力、規制ドメイン、DFS に関わる処理には入れません（[docs/design.md](../docs/design.md)「ドライバの改修」）。

## チャンネル切替の時間の内訳を測る

ドライバを変えずに、ftrace の function_graph で関数ごとの所要時間を測ります。記録するのは `trace-chswitch.sh` に並べた関数（`rtw8852c_rfk_channel` とその中の RX DCK、IQK、TSSI、DPK、BT 共存の待ちなど）だけです。cfg80211 の `rdev_set_monitor_channel` のイベントも同じバッファに残し、帯域ごとに分けます。終わったら（失敗しても）ftrace の設定を元に戻します。

```bash
sudo sh drivers/scripts/trace-chswitch.sh /tmp/wpp-trace.txt python3 -B -m wpp probe --driver rtw89_8852cu --dwell-ms 500 > probe.json
```

```bash
python3 drivers/scripts/summarize-chswitch.py /tmp/wpp-trace.txt
```

trace にはモニタ IF の名前（`wppmon0`）と phy の名前が入りますが、MAC アドレスや SSID は入りません。
