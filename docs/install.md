# インストール

## 必要なもの

| 項目 | 内容 |
| --- | --- |
| OS | systemd のある Linux。動作を確認しているのは Ubuntu 26.04（amd64）だけ |
| Python | `/usr/bin/python3` が 3.12 以上。追加のパッケージは要らない |
| コマンド | `iw`、`ip`（Ubuntu では `sudo apt install iw iproute2`） |
| 観測 NIC | モニタモードに対応した USB Wi-Fi NIC。確認しているのは下の2つ |
| 管理経路 | **観測 NIC とは別の**ネットワーク接続（有線 LAN など）。観測 NIC は、観測の間ネットワークにつなげない |
| 空き容量 | 既定の保持期間で約 2GB |

| 観測 NIC | driver | できること |
| --- | --- | --- |
| TP-Link Archer TXE70UH/A | `rtw89_8852cu` | 2.4 / 5 / 6GHz。改修版のドライバを使うと、電波の使用時間（ビジー率）や雑音も測れる |
| TP-Link Archer T2U Plus | `rtw88_8821au` | 2.4 / 5GHz。設定の `width_mhz` は 20 にする |

どちらの driver も、確認したカーネル（Ubuntu 26.04 の 7.0）に入っています。TXE70UH/A は、最初は仮想の CD として認識されます。NIC として見えないときは `usb-modeswitch` を入れて、挿し直してください。

確認しているのは日本の規制ドメイン（`JP`）だけです。

## 入れる

[最新のリリース](https://github.com/2zk/WiFiPulsePeek/releases/latest)の Source code（tar.gz）を展開し、その中で実行します。

```bash
./install.sh --check
```

必要なものを調べます。何も変更しません。`[不足]` があれば入れられません。`[注意]` は、入れた後に片付けてもかまいません。

```bash
sudo ./install.sh
```

アプリ、設定例、systemd の unit、専用の user を置きます。サービスはまだ起動しません。

### 設定する

`/etc/wifipulsepeek/config.toml` の `[radio]` を、使う NIC と国に合わせます。項目の意味はファイルの中に書いてあります。

```toml
[radio]
driver = "rtw89_8852cu"      # Archer T2U Plus なら "rtw88_8821au"
expected_country = "JP"

[sampling]
width_mhz = 80               # Archer T2U Plus なら 20
```

### 規制ドメインを設定する

ホストの規制ドメインが `expected_country` と違うと、観測を始めません。使えるチャンネルと、レーダーを避けるためのルールが国ごとに決まっているためです。WiFiPulsePeek は確かめるだけで、変更はしません。**実際に使う国**を設定してください。

```bash
echo 'options cfg80211 ieee80211_regdom=JP' | sudo tee /etc/modprobe.d/wpp-regdom.conf
```

再起動すると有効になります。`iw reg get` の `global` の下が `country JP` になっていることを確かめます。戻すときは、このファイルを消して再起動します。

### NetworkManager の管理から外す

デスクトップ版の Ubuntu などで NetworkManager を使っているときは、観測 NIC を使わないようにします。管理したままだと、NetworkManager がその NIC で周囲のネットワークを探し、電波を送信します。driver の名前は、使う NIC に合わせます。

```bash
printf '[keyfile]\nunmanaged-devices=driver:rtw89_8852cu\n' | sudo tee /etc/NetworkManager/conf.d/90-wpp-unmanaged.conf
```

```bash
sudo systemctl reload NetworkManager
```

### 起動する

もう一度 `sudo ./install.sh --check` を実行して `[注意]` が残っていないことを確かめ、起動します。

```bash
sudo systemctl enable --now wpp-sensor.service wpp-serve.service
```

このホストのブラウザで <http://127.0.0.1:8081/> を開きます。最初の値が出るまで1分ほどかかります。ほかの端末から見る方法と、動かないときの調べ方は [operations.md](operations.md) にあります。

## 改修版のドライバを入れる（任意、TXE70UH/A だけ）

標準のドライバでも動きますが、ビジー率、雑音、SNR は測れず、チャンネルの切替も遅くなります。改修版のドライバはカーネルの版ごとに作る必要があり、カーネルが止まる危険もあります。手順と注意は [drivers/README.md](../drivers/README.md) を読んでください。

## 更新

新しいリリースを展開し、同じように `sudo ./install.sh` を実行します。設定と DB はそのまま使います。新しい版に切り替えるには、表示されるとおり sensor、serve の順に再起動します。DB の形式が変わる版では、sensor が起動するときに DB を移すためです。

```bash
sudo systemctl restart wpp-sensor.service
```

```bash
sudo systemctl restart wpp-serve.service
```

前の版への戻し方は [operations.md](operations.md)「前の版に戻す」にあります。

## 削除

```bash
sudo ./uninstall.sh
```

サービス、アプリ、改修版のドライバを消します。設定と DB は残します。

設定、DB（観測の記録）、専用の user も消すときは、次を実行します。**元に戻せません。**

```bash
sudo ./uninstall.sh --purge
```

自分で入れた次の設定は消しません。要らなければ消して、再起動してください。

- `/etc/modprobe.d/wpp-regdom.conf`（規制ドメイン）
- `/etc/NetworkManager/conf.d/90-wpp-unmanaged.conf`（NetworkManager）
- `/etc/sysctl.d/90-wpp-kernel-panic.conf`（改修版のドライバのための、panic 時の自動再起動）
