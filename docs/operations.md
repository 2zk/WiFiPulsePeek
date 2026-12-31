# 運用

インストールの方法は [install.md](install.md) にあります。

## 構成

| 項目 | 場所 |
| --- | --- |
| アプリ | `/opt/wifipulsepeek/releases/<版>/`。使う版を `/opt/wifipulsepeek/current` で指す |
| 設定 | `/etc/wifipulsepeek/config.toml` |
| DB | `/var/lib/wifipulsepeek/wpp.db`（SQLite） |
| unit | `wpp-sensor.service`（受信、集計、保存）、`wpp-serve.service`（API と画面） |
| user / group | `wpp-sensor`、`wpp-serve`、DB を共有する group `wpp-data` |
| モニタ IF | `wppmon0`（sensor が動いている間だけある） |
| Web | `127.0.0.1:8081` |

- `wpp-sensor` に与える権限は `CAP_NET_ADMIN` と `CAP_NET_RAW` だけです。書き込めるのは `/var/lib/wifipulsepeek` だけです。
- `wpp-serve` には特別な権限を与えません。通信はこのホストの中だけで、DB は読み取り専用で開きます。
- どちらも、失敗すると 10 秒から 5 分まで間隔を延ばしながら再起動します。

## 状態を見る

```bash
systemctl status wpp-sensor.service wpp-serve.service
```

```bash
journalctl -u wpp-sensor.service -n 50
```

DB の要約（最後の更新、1巡の長さ、件数、大きさ、最近の状態の変化）は次で表示します。MAC アドレスや SSID は入っていません。

```bash
cd /opt/wifipulsepeek/current && sudo -u wpp-sensor python3 -B -m wpp.store.inspect
```

DB の大きさは、既定の保持期間（1回の受信ごとの記録が 30 日、15 分ごとの集計が 2 年）で、約 1.1GB と約 650MB になる見込みです（日本で TXE70UH/A を使ったときの実測から）。

## ほかの端末から見る

画面には認証がありません。出すのは識別子を含まない集計値だけですが、その場所の電波の使われ方はわかります。serve は、このホストの中だけで待ち受けます。

### SSH の転送

見る側の端末で実行し、<http://127.0.0.1:18081/> を開きます。

```bash
ssh -N -L 127.0.0.1:18081:127.0.0.1:8081 <ホスト>
```

### Tailscale Serve

自分の tailnet の端末だけに HTTPS で見せます。443 番をほかの用途に使っていないことを、先に `sudo tailscale serve status` で確かめてください。

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8081
```

やめるときは次を実行します。

```bash
sudo tailscale serve --https=443 off
```

インターネットに公開する Tailscale Funnel は使わないでください。

### LAN に HTTP で出す

信頼できる LAN でだけ使ってください。**暗号化も認証もなく、そのネットワークの誰でも見られます。** systemd が 80 番で受けて、`127.0.0.1:8081` に中継します。すべての IF で待ち受けるので、範囲を絞るときはファイアウォールで絞ります。

```bash
sudo install -m 0644 /opt/wifipulsepeek/current/systemd/wpp-lan-proxy.socket /opt/wifipulsepeek/current/systemd/wpp-lan-proxy.service /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl enable --now wpp-lan-proxy.socket
```

やめるときは次を実行します。

```bash
sudo systemctl disable --now wpp-lan-proxy.socket wpp-lan-proxy.service
```

## 止める

```bash
sudo systemctl disable --now wpp-sensor.service wpp-serve.service
```

sensor は、モニタ IF を消してから終わります。`iw dev` に `wppmon0` が残っていれば、`sudo iw dev wppmon0 del` で消します。

## うまく動かないとき

まず `journalctl -u wpp-sensor.service -n 50` と、展開したリリースの `sudo ./install.sh --check` を見ます。

| 症状 | 原因と対処 |
| --- | --- |
| 「規制ドメインが期待値と一致しない」で止まる | [install.md](install.md)「規制ドメインを設定する」 |
| NIC が見つからない | `lsusb` に見えるか、設定の `driver` か `usb_path` が合っているかを確かめる。同じ driver の NIC が2つ以上あるときは `usb_path` で書く。TXE70UH/A が CD として見えているときは `usb-modeswitch` を入れる |
| 観測 NIC が使われない | ネットワークに接続している NIC と、ほかのモニタ IF がある NIC は使わない。接続を切り、NetworkManager の管理から外す |
| 「default route が変わったため中止する」で止まる | ネットワークの接続が変わると、安全のために一度止まり、自動で起動し直す。何度も続くときは、管理経路の接続が不安定になっていないかを調べる |
| ビジー率や雑音が「値なし」になる | 標準のドライバでは測れない。TXE70UH/A なら改修版のドライバ（[../drivers/README.md](../drivers/README.md)）がある |
| `attempt to write a readonly database` で止まる | DB のファイルを、sensor が書けない権限で作っている。下の手順で直す |

DB の権限を直すときは、両方を止めてから、次を順に実行します。

```bash
sudo systemctl stop wpp-serve.service wpp-sensor.service
```

```bash
sudo sh -c 'cd /var/lib/wifipulsepeek && chown wpp-sensor:wpp-data wpp.db* && chmod 0660 wpp.db*'
```

```bash
sudo systemctl start wpp-sensor.service wpp-serve.service
```

## 前の版に戻す

前の版は `/opt/wifipulsepeek/releases/` に残っています。

```bash
sudo ln -sfn releases/<前の版> /opt/wifipulsepeek/current
```

切り替えたら、`wpp-sensor`、`wpp-serve` の順に再起動します。

DB の形式を変えた版から戻すと、sensor が「DB の版がこのプログラムより新しい」と言って起動しません。新しい版に戻すか、DB を別の場所に移して作り直してください。DB の版は、上の `wpp.store.inspect` ではなく `/api/status` の `schema_version` で確かめられます。

使わない版は自動では消えません。`current` が指していないことを確かめて、手で消してください。
