# WiFiPulsePeek

**周りの Wi-Fi の混み具合を、記録して振り返る。 / Record how busy the Wi-Fi channels around you are, and look back.**

[日本語](#日本語) | [English](#english)

## 日本語

USB の Wi-Fi NIC で周囲の 2.4GHz / 5GHz / 6GHz のチャンネルを受信し続け、混み具合をブラウザで見られるようにする、Linux 用のツールです。

- **ヒートマップ**: 時間 × チャンネルで、過去にさかのぼって見られます
- **直近5分**: チャンネルごとの混み具合と、周りの AP の帯域幅の重なりを並べます
- **根拠を示す**: NIC が測った値、AP が知らせている値、フレームからの推定を分けて表示します
- **受信だけ**: 電波を送信しません。MAC アドレス、SSID、通信の内容は保存しません

<img src="docs/images/heatmap.png" width="720" alt="ヒートマップの画面。2.4GHz と 5GHz のチャンネルごとのビジー率を7日分並べ、毎日昼ごろに色が濃くなっている">

ヒートマップ（7日分）。色が濃いほど混んでいます。この例では、毎日昼ごろに混雑していることがわかります。

<img src="docs/images/current.png" width="720" alt="直近5分の画面。チャンネルごとのビジー率の棒と、AP の数、帯域幅の重なりが並んでいる">

直近5分。空いているチャンネルを探せます。

画面の値は、説明のために作ったサンプルです。ビジー率の表示には、改修版のドライバが要ります。画面と文書は日本語だけです。

> [!IMPORTANT]
> **表示する値は、あくまで参考値です。** 1台の NIC で全チャンネルを約1分かけて順に巡回し、1つのチャンネルを受信するのは1巡に 0.5〜1 秒だけです。ヒートマップの1マス（5分）でも、もとになるのは数秒分の受信です。受信していない間の電波は記録されず、値は NIC の性能や置き場所でも変わります。

### 必要なもの

- systemd のある Linux と Python 3.12 以上。動作を確認しているのは Ubuntu 26.04 だけです
- モニタモードに対応した USB Wi-Fi NIC。確認しているのは TP-Link Archer TXE70UH/A だけです
- 観測用の NIC とは別の、ネットワーク接続（有線 LAN など）

確認しているのは日本の規制ドメインだけです。

### インストール

[最新のリリース](https://github.com/2zk/WiFiPulsePeek/releases/latest)の Source code（tar.gz）を展開し、その中で実行します。

```bash
./install.sh --check
```

```bash
sudo ./install.sh
```

この後に、NIC と規制ドメインを設定してから起動します。[インストールの手順](docs/install.md)を見てください。更新と削除の方法も書いてあります。

TXE70UH/A では、[改修版のドライバ](drivers/README.md)を入れると、電波の使用時間や雑音も測れます。カーネルのモジュールなので、注意をよく読んでから使ってください。

### 詳しく

[運用](docs/operations.md) | [指標の定義](docs/metrics.md) | [NIC の能力](docs/hardware.md) | [設計](docs/design.md) | [API](docs/api.md) | [開発](docs/development.md)

### ライセンス

[MIT License](LICENSE)。ただし `drivers/rtw89/` は Linux カーネルのドライバを改修したもので、元と同じ GPL-2.0 OR BSD-3-Clause です（[drivers/LICENSES/](drivers/LICENSES/)）。

個人で開発しているもので、無保証です。電波や通信に関するルールは国によって違うので、使う国のルールを確かめてください。TP-Link や Realtek とは関係ありません。

## English

WiFiPulsePeek is a Linux tool that keeps listening to the 2.4 GHz, 5 GHz, and 6 GHz channels around you with a USB Wi-Fi adapter, and shows how busy they are in your browser.

- **Heatmap**: Time by channel, so you can look back at the past
- **Last 5 minutes**: How busy each channel is, and how nearby access points overlap
- **Shows its evidence**: Values measured by the adapter, reported by access points, and estimated from frames are kept apart
- **Receive only**: It never transmits, and never stores MAC addresses, SSIDs, or the contents of traffic

<img src="docs/images/heatmap.png" width="720" alt="The heatmap, showing seven days of channel busy time on 2.4 GHz and 5 GHz, darker around midday every day">

The heatmap for 7 days. Darker means busier. In this example, the channels get crowded around midday every day.

<img src="docs/images/current.png" width="720" alt="The last 5 minutes, with a bar for the busy time of each channel, the number of access points, and how they overlap">

The last 5 minutes, for finding a quiet channel.

The values in these screenshots are made-up samples. Channel busy time requires the optional modified driver. The web UI and the documentation are in Japanese only.

> [!IMPORTANT]
> **Treat the values as rough estimates.** A single adapter cycles through all channels in about a minute and listens to each one for only 0.5 to 1 second per cycle. Even one heatmap cell (5 minutes) is based on just a few seconds of reception. Anything transmitted while it is on another channel is missed, and the values also depend on the adapter and where you place it.

### Requirements

- Linux with systemd, and Python 3.12 or later. Tested only on Ubuntu 26.04
- A USB Wi-Fi adapter that supports monitor mode. Tested only with the TP-Link Archer TXE70UH/A
- A separate network connection for the host, such as wired Ethernet

Tested only with the Japanese regulatory domain.

### Installation

Extract the source code (tar.gz) of the [latest release](https://github.com/2zk/WiFiPulsePeek/releases/latest) and run these inside it.

```bash
./install.sh --check
```

```bash
sudo ./install.sh
```

Then set your adapter and country in `/etc/wifipulsepeek/config.toml`, set the regulatory domain of the host to the country you are in, and start the services. See [docs/install.md](docs/install.md) (Japanese) for each step, updating, and uninstalling.

```bash
sudo systemctl enable --now wpp-sensor.service wpp-serve.service
```

Open <http://127.0.0.1:8081/> on the host.

For the TXE70UH/A, an optional [modified driver](drivers/README.md) (Japanese) also measures channel busy time and noise. It is a kernel module for one specific Ubuntu kernel and can crash the host, so read the notes first.

### License

[MIT License](LICENSE), except `drivers/rtw89/`, which is a modified Linux kernel driver under its original license, GPL-2.0 OR BSD-3-Clause ([drivers/LICENSES/](drivers/LICENSES/)).

This is a personal project and comes with no warranty. Rules on radio and communications differ by country, so check the ones that apply to you. Not affiliated with TP-Link or Realtek.
