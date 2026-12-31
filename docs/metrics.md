# 指標の定義

`wpp sensor` が 1 dwell（1回の受信）ごとに作る observation の中身と、そこから読み出すときに計算する指標の定義です。設計の考え方は [design.md](design.md)「指標と根拠の段階」にあります。実装は `wpp/aggregate/observation.py` です。

## 原則

- observation には、件数・合計・ヒストグラムのような**足し合わせられる量**だけを入れる。比率や平均は、読み出すときに足し合わせた量から計算する（15分のロールアップや、時間ごとの集計でもそのまま足せる）。
- **0 と NULL を分ける**。0 は「受信したが、該当するものがなかった」。NULL（JSON の `null`）は「取得できなかった」。どちらなのかは、指標グループごとの availability と理由コードでもわかる。
- **識別子を出さない**。MAC アドレス、SSID、BSSID は、メモリ内の BSS の一時表（TTL 10分、最大 4,096 件）の中だけで使い、observation には件数しか入れない。

## 受信の単位

| 項目 | 意味 |
| --- | --- |
| `band`、`channel`、`frequency_mhz` | 帯域と、主チャンネル（radiotap の周波数で振り分けた先） |
| `width_mhz`、`center_frequency_mhz`、`channels` | 受信した幅、まとまりの中心周波数、まとまりに含まれる 20MHz のチャンネル。20MHz なら `channels` は主チャンネルだけ |
| `started_ms` | 窓の始まり（切替の完了、UTC の epoch ミリ秒） |
| `cycle` | 巡の番号（sensor の起動から数える） |

- 5/6GHz を 80MHz の幅で受信するとき（[design.md](design.md)「チャンネル巡回」）も、**どの量も主チャンネル（20MHz）の観測**として扱う。まとまりの4つの 20MHz を、1巡に1回ずつ主チャンネルにする。広帯域の PPDU はどれを主チャンネルにしても受信するので、同じ通信がまとまりの中の複数のチャンネルに出る。
- 20MHz の PPDU（beacon や多くの制御フレーム）は主チャンネルのものしか届かない。BSS の量（`bss`）は、BSS の一時表から主チャンネルの分だけを出す。
- 古い版の 80MHz の記録は、まとまり全体の観測（DB の `unit_channel` は 42 などの中心チャンネル）になっている。

## 指標グループ

### coverage（観測できた時間）

| 量 | 定義 |
| --- | --- |
| `dwell_ms` | 実観測時間。切替の完了から、次の切替を始めるまで（monotonic で測る） |
| `guard_ms` | 周波数のないフレームに使った guard（使わなければ 0） |
| `switch_ms` | 切替と読み戻しにかかった時間 |
| `drops` | カーネルでの取りこぼし（`PACKET_STATISTICS`）。切替の間の取りこぼしは含めない |

- 窓は切替の完了から。カーネルの受信時刻がそれより前のフレームと、radiotap の周波数が主チャンネルと違うフレームは捨てる。捨てたフレームは observation に入らない。
- coverage は常に `supported`。

### frames（フレームの量）

| 量 | 定義 |
| --- | --- |
| `frames_mgmt`、`frames_ctrl`、`frames_data` | FCS が不良でなく、ヘッダを解析できたフレームの種類別の数 |
| `frames_other_primary` | そのうち、BSS の一時表で主チャンネルが受信した範囲（`channels`）の外にある BSS のフレーム。2.4GHz で隣のチャンネルから届いたフレームなど |
| `bytes_total` | radiotap を解析できたフレームの 802.11 の長さ（FCS を含む）の合計。FCS 不良も含める |
| `undecodable` | radiotap を解析できなかったフレームの数 |

- 読み出し: フレームレート = `frames_*` の合計 / (`dwell_ms` / 1000)。
- FCS が不良のフレームは中身が壊れているかもしれないので、種類や Retry、BSS には使わない。
- 理由コード `capture_drops`: `drops` が 0 でないとき。値は下限になる。

### retry

| 量 | 定義 |
| --- | --- |
| `retry_count` | Retry ビットが立っている management と data の数（FCS 不良とヘッダ不正を除く） |
| `retry_eligible` | 分母。management と data の数（同じ条件） |

- 読み出し: Retry 比 = `retry_count` / `retry_eligible`。
- `retry_eligible` が 0 なら `unavailable`（`no_frames`）。

### fcs

| 量 | 定義 |
| --- | --- |
| `fcs_good`、`fcs_bad`、`fcs_unverified` | radiotap を解析できたフレームの FCS の状態。FCS が付いていれば `zlib.crc32` で自分でも確かめる。FCS がなく Bad FCS の印もなければ unverified |
| `header_invalid` | radiotap は解析できたが、802.11 のヘッダが短いか壊れていたフレームの数 |

- `fcs_good + fcs_bad + fcs_unverified` は、radiotap を解析できたフレームの数と等しい。
- 読み出し: Bad FCS 比 = `fcs_bad` / (`fcs_good` + `fcs_bad`)。
- 注意: Bad FCS 比は、FCS が正しい制御フレームの量に強く左右される。制御フレームの量は周囲の通信でばらつくので、受信感度の比較には beacon の数と信号強度を使う。

### rssi（信号強度）

| 量 | 定義 |
| --- | --- |
| `rssi_hist` | 5dB 刻み 16 bin のヒストグラム。bin i は [−100 + 5i, −95 + 5i) dBm。bin 0 は −100 dBm 未満を、bin 15 は −25 dBm 以上を含む |
| `rssi_count`、`rssi_sum`、`rssi_min`、`rssi_max` | 信号強度の付いたフレームの数、合計、最小、最大 |
| `rssi_bad_b00`〜`rssi_bad_b15`、`rssi_bad_count`、`rssi_bad_sum` | そのうち FCS 不良のフレームの分（内数）のヒストグラム、数、合計。bin は `rssi_hist` と同じ（マイグレーション 3） |

- 対象は、信号強度の付いたすべてのフレーム（FCS 不良とヘッダ不正を含む）。アンテナが複数あれば最大の値を使う。
- FCS 不良の分を分けて残すのは、FCS 不良を「強いのに壊れた」（衝突、干渉）と「弱くて壊れた」（届く範囲の端）に分けて見るため。FCS が正常などの分は、全体から引いて求める。
- TXE で FCS 不良のフレームに信号強度が付くのは、改修版の rtw89 だけ。改修版では `rssi_*` に FCS 不良のフレームが入るので、FCS 不良の多いチャンネルでは `rssi_mean` が標準のドライバより低く出る（開発時の実測では 2.4GHz で約 2 dB）。
- DB のマイグレーション 3 より前の行の `rssi_bad_*` は 0。
- 読み出し: 平均 = `rssi_sum` / `rssi_count`。パーセンタイルはヒストグラムから近似する。
- `rssi_min` と `rssi_max` は、`rssi_count` が 0 なら NULL。
- availability: 信号強度のあるフレームがあれば `supported`。解析できたフレームはあるのに信号強度がひとつもなければ `unsupported`（`no_signal_field`）。ただし、それが FCS 不良のフレームだけなら `unavailable`（`bad_fcs_only`。標準のドライバの TXE は FCS 不良のフレームに信号強度を付けない）。フレームがなければ `unavailable`（`no_frames`、または `undecodable`）。

### rx_quality（SNR と EVM）

| 量 | 定義 |
| --- | --- |
| `snr_hist`（列は `snr_b00`〜`snr_b09`） | SNR の 5dB 刻み 10 bin のヒストグラム。bin i は [5i, 5i + 5) dB。bin 9 は 45 dB 以上を含む |
| `snr_count`、`snr_sum` | SNR の付いたフレームの数と、SNR（dB）の合計 |
| `snr_bad_hist`（列は `snr_bad_b00`〜`snr_bad_b09`）、`snr_bad_count`、`snr_bad_sum` | そのうち FCS 不良のフレームの分（内数）。bin は `snr_hist` と同じ |
| `evm_count`、`evm_sum` | EVM の付いたフレームの数と、EVM の最小（0.25 dB 単位の整数）の合計 |

- SNR と EVM は、改修版の rtw89 が radiotap の vendor namespace の TLV で渡す値（形式は [drivers/README.md](../drivers/README.md)「radiotap の受信の品質」）。標準のドライバや T2U では付かず、どの列も 0 になる。
- 付くのは PPDU 状態と対応したフレームのうち、OFDM 以上（OFDM の legacy、HT、VHT、HE）のもの。2.4GHz の CCK のフレームには付かない。対象は FCS 不良とヘッダ不正を含む。
- SNR はハードウェアの値（dB、0〜63）。開発時の実測では、−90〜−75 dBm で信号強度 + 91〜92 dB、−40 dBm より強いと 40 dB 前後で頭打ちになる。
- EVM は dB の大きさ（大きいほど良い）。1 ストリームでは最大の値が意味を持たないので、最小だけを残す。
- 読み出し: SNR の平均 = `snr_sum` / `snr_count`、EVM の平均（dB）= `evm_sum` / `evm_count` / 4。どちらも count が 0 なら値なし。EVM は API の指標にしていない。
- DB のマイグレーション 4 より前の行は 0。

### bss と bss_load（20MHz のチャンネルごと）

`bss` は、主チャンネルの1項目だけの並び（古い版の 80MHz の記録では、`channels` の 20MHz のチャンネルごと）。

| 量 | 定義 |
| --- | --- |
| `visited` | BSS の一時表の TTL（10分）の間に、そのチャンネルを主チャンネルとして受信したか |
| `bss_primary` | そのチャンネルを主チャンネルとする BSS の数（一時表の中の、TTL 内のもの） |
| `bss_overlap` | 主チャンネルは別だが、帯域幅がそのチャンネルにかぶる BSS の数 |
| `ssid_count`、`hidden_count` | 主チャンネルの BSS の SSID の種類の数（hidden を除く）と、hidden の BSS の数 |
| `bss_seen` | この dwell で beacon を受信した、そのチャンネルが主チャンネルの BSS の数 |
| `bssload_reports` | この dwell で受信した、そのチャンネルが主チャンネルの BSS の BSS Load の数（BSS ごとに最後の1件） |
| `cu_sum`、`cu_max` | BSS Load のチャンネル利用率（0〜255、255 が 100%）の合計と最大 |
| `sta_sum`、`sta_max` | BSS Load の接続端末数の合計と最大 |

- BSS の主チャンネルと帯域幅は、beacon と probe response の HT / VHT / HE Operation（6GHz は HE Operation の 6 GHz Operation 情報）から求める（`ChannelSpan`）。FCS が不良のものは使わない。
- **重なり**は周波数で判定する。BSS の占有範囲（各セグメントの中心周波数 ± 幅/2）と、チャンネルの 20MHz（中心 ± 10MHz）が重なれば数える（端が接するだけなら数えない）。2.4GHz の隣のチャンネルとの重なりも、5/6GHz の広帯域の重なりも、同じ計算になる。
- 今の記録では `visited` はいつも true。古い版の 80MHz の記録には、まだ主チャンネルにしていないチャンネルの行（`visited` が false、`bss_primary` などは NULL）がある。
- `bss_load` の availability は、主チャンネルの項目の `bssload_reports` が 0 なら `unavailable`（`no_reports`）。
- 読み出し: 平均のチャンネル利用率 = `cu_sum` / `bssload_reports` / 255。

### survey（対応する driver だけ）

| 量 | 定義 |
| --- | --- |
| `survey_active_ms`、`survey_busy_ms`、`survey_rx_ms`、`survey_tx_ms` | dwell の前後で `iw dev <IF> survey dump` を読み、使用中のチャンネルの値の差を取ったもの。driver が切替のたびに測り直す場合は、後の値をそのまま使う |
| `survey_detail_active_us`、`survey_rx_cck_us`、`survey_rx_ofdm_us`、`survey_fa_cck_us`、`survey_fa_ofdm_us`、`survey_edcca_us` | busy の内訳。改修版の rtw89 の sysfs の `monitor_survey`（[drivers/README.md](../drivers/README.md)）を dwell の前後で読み、差を取ったもの（us。5GHz の誤検出は 1 dwell で 1ms に満たないことが多いので、ms に丸めない）。順に、内訳を測れた時間、CCK と OFDM の受信（CCA。誤検出を除く）、CCK と OFDM の誤検出、EDCCA（CCA なし）。内訳を返さない driver、`iw` の survey は読めたのに内訳だけが dwell の前か後で読めなかったとき、`iw` の survey と周波数が違うときは、6 つとも NULL。dwell の前に `iw` の survey も読めなかったときは、survey の値と同じく、チャンネルの設定からの累計を使う |
| `survey_ifs_active_us`、`survey_ifs_b0`〜`survey_ifs_b3`、`survey_ifs_total` | 空き時間（IFS）の長さの分布。`monitor_survey` の `ifs_count`（区間ごとの回数）と `ifs_total`（区間によらない総数）を、busy の内訳と同じく dwell の前後で読み、差を取ったもの。`survey_ifs_active_us` は数えた時間（`survey_detail_active_us` と同じ値）。区間の上端は順に 8、32、128、512us で、`survey_ifs_total` は 512us より長いものも含む。`ifs_total` を返さない driver、区間の上端がこれと違うとき、busy の内訳が NULL のときは、6 つとも NULL |
| `survey_nhm_active_us`、`survey_nhm_b00`〜`survey_nhm_b10` | 空き時間の電波の強さの分布。`monitor_survey` の `nhm_count`（NHM の区間ごとの数）を、busy の内訳と同じく dwell の前後で読み、差を取ったもの。空き時間は、CCA、誤検出、EDCCA、送信のどれでもない時間で、1 つの数が 4us（100ms の窓の単位）。区切りは −106、−103、−100、−97、−94、−91、−88、−85、−81、−75 dBm（`b00` は −106 dBm 未満、`b10` は −75 dBm 以上）。driver の 12 番目の区間（−1 dBm 以上。upstream の回避策の区間で、雑音ではない）は残さない。`survey_nhm_active_us` は測れた時間（空き時間でない時間も含む。`survey_detail_active_us` と同じ値）。`nhm_count` を返さない版の driver、雑音を測っていないとき、分布を読めなかった窓があるとき（`nhm_windows` が `windows` と違う）、区間の数が違うとき、busy の内訳が NULL のときは、12 列とも NULL |
| `survey_nhm_62_active_us`、`survey_nhm_62_count` | 空き時間に −62 dBm 以上だった数（1 つが 4us。`survey_nhm_b10` の内数）と、それを測れた時間（us）。`monitor_survey` の `nhm_over_62` の dwell の前後の差。2.4GHz だけで、5/6GHz と、この行を返さない版の driver では NULL。測れた時間を `survey_nhm_active_us` と別に持つのは、版の違う driver の observation が同じ 15 分に混ざっても割合がずれないようにするため |
| `noise_sum`、`noise_count` | noise（dBm）の合計と件数。noise を返さない driver（標準の rtw89、T2U）では 0 と 0。改修版の rtw89 は、NHM のしきい値を −106 dBm から区切り、最後の区間（−1 dBm 以上。upstream の回避策の区間）を除いて計算する。NHM の数がすべて回避策の区間に入った dwell（開発時の実測では、6GHz の一部のチャンネルで約 1%）は noise を返さない |

- 読み出し: busy 比 = `survey_busy_ms` / `survey_active_ms`。分母は `dwell_ms` ではなく `survey_active_ms` にする。改修版の rtw89 は 100ms の窓で測るため、active は dwell より 200ms ほど短い。
- 読み出し: 読めない電波の比（`unreadable_ratio`）= max(`survey_busy_ms` − `survey_rx_ms` − `survey_tx_ms`, 0) / `survey_active_ms`。busy のうち、Wi-Fi として受信していなかった時間の比。
- busy、rx、tx の意味は driver によって違う。改修版の rtw89 は、100ms の窓ごとに IFS-CLM の結果から次のように作る（`drivers/rtw89/phy.c` の `rtw89_phy_mon_survey_collect`）。どれも窓の長さで頭打ちにしてから足す。
  - rx = CCK と OFDM の CCA（誤検出を除く）。Wi-Fi のプリアンブルを検出して受信していた時間
  - busy = rx + 誤検出（CCK、OFDM）+ EDCCA（CCA を除く）+ 送信
  - tx = 送信。モニタ IF だけなので 0
  - したがって busy − rx − tx は「誤検出 + EDCCA」で、プリアンブルを正しく検出できなかった電波（弱い Wi-Fi、重なった Wi-Fi）と、Wi-Fi 以外の電波（Bluetooth、電子レンジなど）の時間になる。プリアンブルを検出できたあとで壊れたフレーム（FCS 不良）は CCA として rx に入る見込みなので、Bad FCS 比とは定義の上ではつながらない（IFS-CLM のカウンタの厳密な意味は確かめていない）。どれが多いかは、下の busy の内訳で分けられる。頭打ちのため、窓によっては busy − rx − tx が実際の「誤検出 + EDCCA」より小さくなる。
  - ほかの driver では、rx が「自分宛ての受信」だけ、busy が CCA だけ、などのことがある。そうした driver の `unreadable_ratio` は意味が変わるので、改修版の rtw89 の値とは比べない。
- rx か tx を返さない observation は `unreadable_ratio` の分子にも分母にも入れない。ただしロールアップでは列ごとに NULL を飛ばして足すので、同じ 15 分の行に rx を返す observation と返さない observation が混ざると（15 分以内に driver を替えたときなど）、その行の値は正しくない。改修版の rtw89 は active、busy、rx、tx をいつも一緒に返すので、今の構成では起きない。
- 読み出し: 誤検出比（`false_alarm_ratio`）=（`survey_fa_cck_us` + `survey_fa_ofdm_us`）/ `survey_detail_active_us`、EDCCA 比（`edcca_ratio`）= `survey_edcca_us` / `survey_detail_active_us`。
  - 分母は `survey_active_ms` ではなく、内訳を測れた時間 `survey_detail_active_us` にする。内訳の 6 列はいつも一緒に NULL になるので、ロールアップの同じ 15 分の行に内訳のある observation とない observation が混ざっても（標準の rtw89 から改修版に入れ替えた直後など）、値はずれない。
  - 内訳は窓の長さで頭打ちにせずに足す。改修版の rtw89 では、内訳と tx の合計を窓ごとに頭打ちにしたものが busy になる（開発時の実測では、全 dwell で一致した）。したがって、誤検出比 + EDCCA 比は、読めない電波の比とほぼ同じで、窓によってはそれより大きくなる。
  - 開発時の実測では、2.4GHz の busy の約 3 割が CCK の誤検出だった。
  - **EDCCA 比は強い電波の目安にならない**。接続していない rtw89 は、起動後の最初の track_work（約 2 秒）で EDCCA のしきい値を 249（+121 dBm 相当）に上げるので、その後は強い電波があっても 0 になる。しきい値は送信の判定にも使う値なので変えない。強い電波は `strong_ratio` で見る。
  - 2.4GHz の busy は誤検出を含むので、AP の申告（`channel_utilization`）より高めに出る。開発時の実測では、2.4GHz の誤検出比はチャンネルごとに 7〜27% だった。誤検出を除いた値は busy 比 − 読めない電波の比で、保存した量から求められる。
  - 受信（`survey_rx_cck_us`、`survey_rx_ofdm_us`）は保存するが、今は指標にしない（足すと survey の rx とほぼ同じ）。
- 読み出し: 空き時間の回数（`ifs_rate`）= `survey_ifs_total` / (`survey_ifs_active_us` / 1,000,000)。1 秒あたりの回数。
  - 空き時間は、IFS-CLM が 100ms の窓ごとに、CCA が空きだった区間をその長さで分けて数えたもの。8us 以下は SIFS より短く、開発時の実測ではいつも 0 だった。2.4GHz では 8〜32us（SIFS を含む）が約 7 割だった。
  - 区間ごとの回数の和は総数以下になる。512us より長い回数は、総数から区間の回数を引いて求める（`/api/series` の `ifs_hist` の最後の要素）。
  - 区間ごとの回数は 16 bit のカウンタで、窓の中で上限（65535）に達すると頭打ちになる。頭打ちになると、足りない分は「512us より長い」（総数 − 区間の和）に回る。driver は頭打ちの窓の数（`ifs_saturated`）も返すが、開発時の実測では 0 だったので保存しない。
  - 区間の上端は driver の既定のまま変えていない。上端が変わったら（`ifs_upper_us` が違えば）回数の意味が変わるので保存しない。
  - DB のマイグレーション 5 より前の行は NULL。
- 読み出し: 強い電波の比（`strong_ratio`）= `survey_nhm_b10` × 4 / `survey_nhm_active_us`。使用中と判断しなかったのに −75 dBm 以上だった時間の比。
  - 分母を空き時間ではなく測れた時間にするので、busy 比とそのまま比べられ、busy 比との和は 1 をほぼ超えない（NHM の数の誤差と、窓の頭打ちの分だけ超え得る）。
  - driver の 12 番目の区間に入った時間は、強さがわからないので数えない。その分だけ小さめに出る。
- 読み出し: −62 dBm 以上の電波の比（`strong_62_ratio`）= `survey_nhm_62_count` × 4 / `survey_nhm_62_active_us`。強い電波の比の内数（2.4GHz だけ）。
  - −62 dBm は、Wi-Fi の機器が Wi-Fi 以外の電波でも送信を控える強さ（規格の CCA-ED、20MHz 幅）の目安。観測 NIC の場所の強さなので、AP や端末が送信を控えた時間そのものではない。
  - driver は 2.4GHz だけ、しきい値の −106 dBm を −62 dBm に置き換えて測り、数は 5/6GHz と同じ区間に直して返す（`rtw89_mon_nhm_th_2ghz`）。このため、2.4GHz の `survey_nhm_b00`（−106 dBm 未満）はいつも 0 になり、その分は `b01` に入る。開発時の実測では、2.4GHz の −106 dBm 未満は空き時間の約 0.06% で、背景ノイズへの影響はないとみる。
  - DB のマイグレーション 7 より前の行は NULL。
- 読み出し: 背景ノイズ（`noise_background`）= `survey_nhm_b00`〜`b10` を足し合わせた分布の、低い側から 10% の点（dBm）。点の入る区間の中は直線で補う。両端の区間は片側が開いているので、点がそこに入れば −106 か −75 dBm にする。
  - `noise_mean` は dBm の値の平均で、背景と断続的な強い電波が混ざる 2.4GHz では、どちらでもない値になる（−74 dBm で頭打ち）。10% 点は、干渉のない時間が空き時間の 1 割を超えて残っていれば、背景の側にとどまる。−75 dBm より少し弱い干渉も背景を押し上げるので、干渉がほとんど途切れないときは上がる（開発時の実測では、混んだ昼の 2.4GHz で約 −81 dBm になったことがある）。
  - 分布が一山の 5/6GHz では、`noise_mean` より 2〜3 dB 低い。
  - driver は区切りを出力しないので、wpp は driver の表（`rtw89_mon_nhm_th`。2.4GHz は別の表で測るが、この表の区間に直して返す）と同じ値を持つ（`NHM_EDGES_DBM`。ずれは unit test で確かめる）。driver の表を変えるときは、版の違う数が混ざらないように、見分ける方法もあわせて決める。
  - DB のマイグレーション 6 より前の行は NULL。
- survey に対応しない driver（標準の rtw89、T2U）では、各値が NULL で、availability は `unsupported`（`driver_no_survey`）。
- 80MHz の幅で受信したときの busy は、主チャンネルごとに値が違うので、主チャンネルの値として扱う。
- 開発時の実測では、dwell が 500ms のときの active は 400ms、1000ms のときは 800〜900ms だった。

### airtime（推定。段階 C）

| 量 | 定義 |
| --- | --- |
| `airtime_est_us` | 受信したフレームの PPDU の所要時間の合計（µs）。レート情報から求められたものだけ |
| `airtime_rated_frames` | 推定に使えたフレームの数（A-MPDU は中の MPDU をそれぞれ数える） |
| `nav_us` | FCS が不良でなく、ヘッダを解析できた制御フレームの Duration（NAV）の合計（µs） |

- 読み出し: 推定 airtime 比 = `airtime_est_us` / (`dwell_ms` × 1000)。レート情報のカバー率 = `airtime_rated_frames` / 解析できたフレームの数。NAV 比 = `nav_us` / (`dwell_ms` × 1000)。
- 段階 C の主な値は NAV の合計とし、推定 airtime は参考値にする（[design.md](design.md)「指標と根拠の段階」）。
- 実装は `wpp/aggregate/airtime.py`。

**計算方法**（IEEE 802.11-2020 の TXTIME の式。実装は `ppdu_airtime_us`）

| PHY | 所要時間 |
| --- | --- |
| DSSS / CCK（1、2、5.5、11Mbps） | プリアンブル（長い 192µs、短い 96µs。1Mbps は常に長い）+ ⌈8L / レート⌉ |
| OFDM（6〜54Mbps） | 20 + 4 × ⌈(16 + 8L + 6) / N_DBPS⌉。2.4GHz（ERP-OFDM）は信号拡張 6µs を足す |
| HT（mixed format、MCS 0〜31） | 16 + 4 + 8 + 4 + 4 × N_LTF + データ。2.4GHz は 6µs を足す |
| VHT（MCS 0〜9） | 16 + 4 + 8 + 4 + 4 × N_LTF + 4 + データ |
| HE SU / EXT SU（MCS 0〜11） | 16 + 4 + 4 + HE-SIG-A（SU 8、EXT SU 16）+ 4 + N_LTF × (HE-LTF + GI) + N_SYM × (12.8 + GI) |

- L は FCS を含む MPDU の長さ（バイト）。radiotap に FCS がなければ 4 バイト足す。
- HT / VHT のデータ = N_SYM × 4µs。短い GI では 4 × ⌈N_SYM × 3.6 / 4⌉。N_SYM = ⌈(16 + 8L + 6) / N_DBPS⌉。
- N_DBPS は、HT は MCS の表から、VHT と HE はデータのサブキャリア数 × 変調のビット数 × 符号化率 × 空間ストリーム数で求める。
- A-MPDU（radiotap の A-MPDU の参照番号が同じもの）は1つの PPDU として扱う。PSDU の長さは、各 MPDU に delimiter の 4 バイトを足し、最後以外を 4 バイト境界まで埋めた合計。プリアンブルは1回だけ数える。
- わからない値は短くなる側に置く: PE（packet extension）は 0、N_ES（エンコーダの数）は 1、GI が不明なら 0.8µs、HE-LTF の大きさが不明なら 2x、HE-LTF の数が不明なら空間ストリーム数から決める。
- FCS が不良のフレームも、媒体を占有したので含める。

**推定しないもの**（`airtime_rated_frames` に数えない）

- レート情報のないフレーム、PBCC などの表にないレート
- HT の MCS 32 以上、帯域幅が不明な HT / VHT / HE
- HE MU と HE TB（RU ごとに長さが違うため）

**限界**

- 受信できたフレームしか含まない。復号できなかったフレーム（20MHz で受信したときの広帯域の PPDU、弱い信号、衝突したもの）や、ACK のように受信しても前後の間隔（SIFS など）は含まないので、**媒体を占有していた時間の下限**になる。
- 5/6GHz を 80MHz で受信すると広帯域のデータフレームも受信できるので、20MHz のときより過小評価は小さい。
- NAV の合計は、RTS とそれに応える CTS が同じやり取りを重ねて予約するので、占有時間より大きく出ることがある。逆に、NAV を使わない通信は含まない。
- availability: 推定できたフレームがあれば `supported`。解析できたフレームはあるのにどれも推定できなければ `unsupported`（`no_rate_info`）。フレームがなければ `unavailable`（`no_frames`、または `undecodable`）。

## availability の状態と理由コード

DB の `observation.availability` には、`supported` で理由のないグループを省いた JSON を入れる（行を小さくするため）。読むときは、ないグループを `supported`（理由なし）とみなす。

| 状態 | 意味 |
| --- | --- |
| `supported` | 実測値を取得できた（0 を含む） |
| `unsupported` | ハードウェアや driver が提供しない |
| `unavailable` | 一時的に取得できない、または対象の期間に値がない |
| `not_tested` | まだ確かめていない |

| 理由コード | 意味 |
| --- | --- |
| `capture_drops` | 取りこぼしがあった。値は下限 |
| `no_frames` | フレームを1件も受信しなかった（または分母になるフレームがない） |
| `undecodable` | 受信したフレームの radiotap をどれも解析できなかった |
| `no_signal_field` | radiotap に信号強度がない |
| `bad_fcs_only` | FCS 不良のフレームしか受信せず、信号強度がない |
| `no_rate_info` | どのフレームにも、airtime を求められるレート情報がない |
| `not_visited` | まとまりの一部のチャンネルを、TTL の間にまだ主チャンネルにしていない（古い版の 80MHz の記録だけ） |
| `no_reports` | BSS Load を受信しなかった |
| `driver_no_survey` | driver が survey を返さない |
