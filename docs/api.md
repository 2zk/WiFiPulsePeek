# API

`wpp serve` が提供する読み取り専用の API です（[design.md](design.md)「Web」）。実装は `wpp/web/api.py` と `wpp/web/server.py` です。指標の定義は [metrics.md](metrics.md) にあります。

## 共通

- `GET` と `HEAD` だけを受け付ける。ほかのメソッドは 405。
- 待ち受けは loopback だけ（`serve.listen`、既定 `127.0.0.1:8081`）。外へ出す方法は [operations.md](operations.md)。
- DB は要求ごとに読み取り専用（`mode=ro`、`query_only`）で開く。API に書き込みやコマンドの実行の経路はない。
- 時刻はすべて UTC の epoch ミリ秒（整数）。
- 応答は JSON（`Cache-Control: no-store`）。識別子（MAC、SSID、BSSID、IF 名）は含まない。
- 静的ファイル（UI）は、`wpp/web/server.py` の `STATIC_FILES` に書いたパスだけを返す（`Cache-Control: no-cache`）。それ以外は 404。画面は [ui.md](ui.md)。
- アクセスログは出さない（接続元のアドレスを残さないため）。

### エラー

失敗したときは `{"error": "<コード>"}` を返す。入力の値は応答に含めない。引数は DB を開く前に検証するので、引数の誤りと DB の障害が重なったら 400 になる。

| 状態 | コード | 意味 |
| --- | --- | --- |
| 400 | `missing_parameter` | 必須の引数がない |
| 400 | `unknown_parameter` | その API が受け付けない引数がある |
| 400 | `invalid_parameter` | 引数の書式が正しくない、同じ引数が2つある、クエリが長すぎる（1024 文字まで） |
| 400 | `invalid_band` | `band` が `2ghz`、`5ghz`、`6ghz` のどれでもない |
| 400 | `invalid_channel` | `channel` が、その帯域のチャンネル番号の並びにない（2.4GHz の 15 など） |
| 400 | `invalid_metric` | `metric` が下の指標の一覧にない |
| 400 | `invalid_range` | `from` / `to` が 0 以上の整数でない、または `from` ≥ `to` |
| 400 | `range_too_long` | 範囲が 3650 日を超える、または列を1日ごとにしても点が多すぎる |
| 404 | `not_found` | そのパスはない |
| 405 | `method_not_allowed` | GET と HEAD 以外 |
| 500 | `internal_error` | 想定外の失敗（詳細は返さない） |
| 503 | `db_unavailable` | DB がない、開けない、読めない（スキーマがない場合を含む） |

### 範囲と粒度

`from` と `to` を省くと、`to` は今、`from` は `to` の 24 時間前になる。列（時間の区切り）の長さは範囲から決める（[design.md](design.md)「保存」）。

| 範囲 | 読む表 | 列の長さ |
| --- | --- | --- |
| 24 時間まで（observation の保持期間の内） | `observation`、`observation_bss` | 5 分 |
| 24 時間を超え 30 日まで、または保持期間より前を含む | `rollup_15m`、`rollup_bss_15m` | 15 分 |
| 30 日を超える | 同上 | 1 時間 |

- 1応答の点（行 × 列）が 100,000 を超えるときは、列の長さを 15分 → 1時間 → 3時間 → 6時間 → 1日 の順に延ばす。
- 列の始まりは UTC で列の長さの倍数にそろえる。応答の `from` は、要求の `from` を列の長さに切り下げたもの。
- 5 分より短くしないのは、1巡（約 45 秒）が何回か入らないと、巡の合間が欠測に見えるため。

## 指標

| `metric` | 段階 | 単位の種類 | 値 | 計算 |
| --- | --- | --- | --- | --- |
| `busy_ratio` | A | unit | 比（0〜1） | `survey_busy_ms` / `survey_active_ms` |
| `unreadable_ratio` | A | unit | 比（0〜1。ふつうは `busy_ratio` 以下） | max(`survey_busy_ms` − `survey_rx_ms` − `survey_tx_ms`, 0) / `survey_active_ms`。busy のうち Wi-Fi として受信していなかった時間（[metrics.md](metrics.md)「survey」） |
| `false_alarm_ratio` | A | unit | 比（ふつうは 0〜1。内訳は窓で頭打ちにしないので、まれに 1 を超え得る） | (`survey_fa_cck_us` + `survey_fa_ofdm_us`) / `survey_detail_active_us`。プリアンブルらしいものを検出したが読めなかった時間（[metrics.md](metrics.md)「survey」） |
| `edcca_ratio` | A | unit | 比（ふつうは 0〜1） | `survey_edcca_us` / `survey_detail_active_us`。プリアンブルなしで強い電波を検知していた時間。今の driver では、観測の開始の直後を除いて 0 になり、強い電波の有無を表さない（[metrics.md](metrics.md)「survey」） |
| `strong_ratio` | A | unit | 比（0〜1） | `survey_nhm_b10` × 4 / `survey_nhm_active_us`。使用中と判断しなかったのに −75 dBm 以上だった時間（改修版の rtw89 だけ） |
| `strong_62_ratio` | A | unit | 比（0〜1） | `survey_nhm_62_count` × 4 / `survey_nhm_62_active_us`。そのうち −62 dBm 以上だった時間（改修版の rtw89 の 2.4GHz だけ） |
| `ifs_rate` | A | unit | 回/秒 | `survey_ifs_total` / (`survey_ifs_active_us` / 1,000,000)。CCA が空きだった区間（空き時間）の数（改修版の rtw89 だけ） |
| `noise_mean` | A | unit | dBm | `noise_sum` / `noise_count` |
| `noise_background` | A | unit | dBm（−106〜−75） | `survey_nhm_b00`〜`b10` を足し合わせた分布の、低い側から 10% の点（改修版の rtw89 だけ） |
| `channel_utilization` | B | channel | 比（0〜1） | `cu_sum` / `bssload_reports` / 255 |
| `station_mean` | B | channel | 台 | `sta_sum` / `bssload_reports` |
| `nav_ratio` | C | unit | 比（1 を超えることがある） | `nav_us` / (`dwell_ms` × 1000) |
| `airtime_ratio` | C（参考値） | unit | 比 | `airtime_est_us` / (`dwell_ms` × 1000) |
| `frame_rate` | D | unit | 件/秒 | (`frames_mgmt` + `frames_ctrl` + `frames_data`) / (`dwell_ms` / 1000) |
| `retry_ratio` | D | unit | 比 | `retry_count` / `retry_eligible` |
| `bad_fcs_ratio` | D | unit | 比 | `fcs_bad` / (`fcs_good` + `fcs_bad`) |
| `rssi_mean` | D | unit | dBm | `rssi_sum` / `rssi_count` |
| `snr_mean` | D | unit | dB | `snr_sum` / `snr_count`（改修版の rtw89 だけ） |
| `bss_primary` | D | channel | 件（平均） | 主チャンネルにしている BSS の数の、visited の observation での平均 |
| `bss_overlap` | D | channel | 件（平均） | 帯域幅がかぶる BSS の数の、同じ平均 |

- **unit** の指標は受信の量（フレームと survey）から、**channel** の指標は BSS の量から計算する。どちらも 20MHz のチャンネル（主チャンネル）ごとの値（[metrics.md](metrics.md)「受信の単位」）。
- 比や平均は、列の中の量を**足し合わせてから**割る（比の平均ではない）。
- 分母が 0 か NULL なら値は `null`。たとえば survey に対応しない driver では `busy_ratio` が `null` になり、0 にはならない。
- `unreadable_ratio` は、負になった分を 0 にしてから足す。0 にするのは observation から読むときは observation ごと、ロールアップから読むときは 15 分の行ごとなので、両者の値はわずかに違うことがある。`survey_rx_ms` か `survey_tx_ms` が NULL の observation は、分子にも分母にも入れない。ロールアップでは、同じ 15 分の行に rx のある observation とない observation が混ざると値が正しくなくなる（[metrics.md](metrics.md)「survey」。改修版の rtw89 では起きない）。
- `false_alarm_ratio` と `edcca_ratio` は、改修版の rtw89 でだけ値が出る。内訳のない observation は分子にも分母にも入れないので、ロールアップで内訳の有無が混ざっても値はずれない。
- `ifs_rate` は、改修版の rtw89 でだけ値が出る。数えていない observation は分子にも分母にも入れない（`survey_ifs_*` の 6 列はいつも一緒に NULL になる）。
- `strong_ratio` と `noise_background` は、改修版の rtw89 でだけ値が出る（`survey_nhm_*` の 12 列はいつも一緒に NULL になる）。`noise_background` は比ではないが、ほかの指標と同じく、列の中の区間の数を足し合わせてから計算する（dwell ごとの値の平均ではない）。
- `strong_62_ratio` は、改修版の rtw89 の 2.4GHz でだけ値が出る。

## GET /api/status

sensor の状態。引数なし。

```json
{
  "now_ms": 1796000000000,
  "stale": false,
  "stale_after_ms": 180000,
  "sensor": {
    "state": "running", "driver": "rtw89_8852cu", "started_ms": 1795990000000, "heartbeat_ms": 1795999990000,
    "cycle": 120, "cycle_planned_ms": 35000, "cycle_actual_ms": 45000, "cycle_ratio": 1.286,
    "last_event_code": "generation_started", "last_event_ms": 1795990000000,
    "driver_module": {"srcversion": "…", "taint": "OE", "modified": true}
  },
  "schema_version": 7
}
```

- `sensor` は、sensor が一度も書いていなければ `null`。
- `stale` は、heartbeat が 3 分（`stale_after_ms`）より古いか、`sensor` がないとき `true`。
- `cycle_ratio` は 1巡の実長 / dwell の合計（目標は 1.30 以下）。
- `driver_module` は、最後の `generation_started` に sensor が残したドライバのモジュールの版（`srcversion`、`taint`、`modified`）。`modified` は taint に O（out-of-tree）があるとき `true`（改修版の rtw89 など）。版を残す前の sensor の記録しかなければ `null`。
- probe の結果は DB に保存していないので返さない。

## GET /api/channels

帯域ごとのチャンネルの一覧と、直近 5 分（`window_ms`）の値。引数なし。

```json
{
  "now_ms": 1796000000000, "window_ms": 300000, "stale": false,
  "metrics": [{"name": "busy_ratio", "stage": "A", "level": "unit", "unit": "ratio", "reference": false}],
  "bands": {
    "5ghz": [{
      "channel": 40, "frequency_mhz": 5200, "disabled": false, "no_ir": false, "radar": false, "dfs": false,
      "last_primary_ms": 1795999970000, "state": "ok",
      "unit": {"unit_channel": 40, "width_mhz": 80, "channels": [40], "observed_ms": 1795999970000, "observations": 6},
      "stage": "A",
      "values": {"busy_ratio": 0.08, "channel_utilization": 0.5, "nav_ratio": 0.004, "bss_overlap": 5.0},
      "availability": {"survey": {"state": "supported", "reason": null}, "bss": {"state": "supported", "reason": null}}
    }]
  }
}
```

- チャンネルの並びは `channel_catalog`（sensor が `iw phy` から得たもの）から作る。
- 巡回しないチャンネル（2.4GHz の ch14）は、`/api/channels` にもヒートマップにも出さない。
- `state`: `disabled`（規制で使えない）、`stale`（sensor の heartbeat が古い）、`unavailable`（sensor は動いているが、直近 5 分にこのチャンネルを主チャンネルにして受信していない）、`ok`。
- `unit` は、このチャンネルを主チャンネルにした受信のうち、直近 5 分で最後のもの（`width_mhz` は受信した幅）。なければ `null`。
- `values` にはすべての指標が入る（上の例は一部）。値がなければ `null`。
- `stage` は、値のある最も上位の根拠の段階（[design.md](design.md)「指標と根拠の段階」）。参考値（`airtime_ratio`）は数えない。値がひとつもなければ `null`。
- `availability` は指標グループごとの状態と理由コード（[metrics.md](metrics.md)）。単位の最後の observation のものを使い、`bss` と `bss_load` だけはこのチャンネルの量から決める。受信していなければすべて `unavailable`。
- `last_primary_ms` は、主チャンネルとして最後に受信した時刻。

## GET /api/heatmap?band&metric&from&to

時間 × チャンネルの行列。`band` と `metric` は必須。

```json
{
  "band": "5ghz",
  "metric": {"name": "nav_ratio", "stage": "C", "level": "unit", "unit": "ratio", "reference": false},
  "from": 1795996800000, "to": 1796000400000, "step_ms": 300000, "source": "observation",
  "times": [1795996800000, 1795997100000],
  "coverage": [0.998, 0.0],
  "rows": [
    {"unit_channel": 40, "width_mhz": 80, "channels": [40], "dfs": false,
     "values": [0.2, null], "n": [6, 0]}
  ]
}
```

- `times` は列の始まり。`values`、`n`、`coverage` は `times` と同じ長さ。
- 行: 20MHz のチャンネルごと（`channels` は1つ。`width_mhz` は、unit の指標では受信した幅、channel の指標では 20）。カタログの有効なチャンネルと、範囲内に値のある行を合わせて、チャンネルの順に並べる。古い版の 80MHz の記録は、まとまりの行（`unit_channel` が 42 など、`channels` が4つ）にして最後に並べる。
- `n` はセルの observation の数。**`n` が 0 なら欠測**（受信していない）。`n` が 1 以上で値が `null` なら、受信したが値を出せなかった（survey に対応しない、BSS Load がない、まだ主チャンネルにしていない など）。
- `coverage` は列ごとに sensor が観測していた時間の割合（全帯域の dwell と切替の合計 / 列の長さ。1 で頭打ち）。今の列は、今までの長さで割る。sensor が止まっていた時間がわかる。
- `dfs` は、行のチャンネルのどれかが DFS なら `true`。

## GET /api/series?band&channel&metric&from&to

1つの 20MHz のチャンネルの時系列。`band`、`channel`、`metric` は必須。

```json
{
  "band": "5ghz", "channel": 44, "metric": {"name": "nav_ratio", "stage": "C", "level": "unit", "unit": "ratio", "reference": false},
  "from": 1795996800000, "to": 1796000400000, "step_ms": 300000, "source": "observation",
  "times": [1795996800000], "values": [0.1], "n": [1],
  "rssi_hist": [0, 0, 0, 0, 0, 0, 12, 30, 8, 0, 0, 0, 0, 0, 0, 0],
  "rssi_bad_hist": [0, 0, 0, 0, 0, 0, 5, 3, 0, 0, 0, 0, 0, 0, 0, 0],
  "snr_hist": [4, 1, 6, 10, 2, 0, 1, 9, 12, 0],
  "snr_bad_hist": [3, 0, 0, 0, 0, 0, 0, 1, 0, 0],
  "ifs_upper_us": [8, 32, 128, 512],
  "ifs_hist": [0, 120, 48, 30, 75],
  "nhm_edges_dbm": [-106, -103, -100, -97, -94, -91, -88, -85, -81, -75],
  "nhm_hist_us": [0, 7600, 91200, 220000, 77200, 4000, 0, 0, 0, 0, 0]
}
```

- unit の指標は、このチャンネルを主チャンネルにした受信（20MHz と 80MHz の幅のどちらも）の量を使う。古い版の 80MHz のまとまりの記録は、チャンネルごとの値ではないので含めない。
- `rssi_hist` は、範囲全体の信号強度のヒストグラム（5dB 刻み 16 bin。bin i は [−100 + 5i, −95 + 5i) dBm）。このチャンネルを主チャンネルにした受信の量。
- `rssi_bad_hist` は、`rssi_hist` のうち FCS 不良のフレームの分（内数。bin は同じ）。DB のマイグレーション 3 より前の期間は 0（[metrics.md](metrics.md) の「rssi」）。
- `snr_hist` は、範囲全体の SNR のヒストグラム（5dB 刻み 10 bin。bin i は [5i, 5i + 5) dB、bin 9 は 45 dB 以上）、`snr_bad_hist` はそのうち FCS 不良のフレームの分。改修版の rtw89 だけで、それ以外は 0（[metrics.md](metrics.md) の「rx_quality」）。
- `ifs_hist` は、範囲全体の空き時間（IFS）の長さのヒストグラム。要素 i（i < 4）は上端が `ifs_upper_us[i]` us の区間（下端は前の区間の上端で、最初は 0）の回数、最後の要素は 512us より長いもの（総数から区間の回数を引いた残り。負なら 0）。区間の幅は等しくない。改修版の rtw89 だけで、それ以外は 0（[metrics.md](metrics.md) の「survey」）。
- `nhm_hist_us` は、範囲全体の空き時間（受信、誤検出、EDCCA、送信のどれでもない時間）の電波の強さのヒストグラムで、値は時間（us）。要素 0 は `nhm_edges_dbm[0]` 未満、要素 i は `nhm_edges_dbm[i-1]` 以上 `nhm_edges_dbm[i]` 未満、最後の要素は最後の区切り以上。区間の幅は等しくない。driver の 12 番目の区間（強さがわからない）は含めないので、合計は空き時間より短いことがある。分布がなければ 0。

## GET /api/events?from&to

sensor の状態の変化（起動、NIC の喪失と復帰、チャンネルの失敗など）。古い順に最大 1000 件。

```json
{
  "from": 1795913600000, "to": 1796000000000, "truncated": false,
  "events": [{
    "at_ms": 1795990000000, "code": "generation_started",
    "detail": {"driver": "rtw89_8852cu", "units": 24, "steps": 57, "module_srcversion": "…", "module_taint": "OE",
               "dwell_ms": {"2ghz": 1000, "5ghz": 500, "6ghz": 500}, "width_mhz": 80},
    "changes": [{"key": "dwell_ms_5ghz", "before": 1500, "after": 500}]
  }]
}
```

- `truncated` は、範囲に 1000 件より多くあって切り詰めたとき `true`。
- `detail` には識別子を入れていない（sensor が書くときに除いている）。
- `generation_started` の `detail` は、sensor の起動と NIC の見つけ直しのときの計測の条件。`units` は受信の単位（20MHz のチャンネルか 80MHz のまとまり）の数、`steps` は1巡の受信の回数（80MHz のまとまりは主チャンネルごとに数える）、`module_*` はドライバのモジュールの版、`dwell_ms` は巡回する帯域ごとの dwell、`width_mhz` は 5/6GHz の受信幅。古い sensor の記録には、`units` と `driver` しかないものがある。
- `changes` は `generation_started` にだけ付く。1つ前の `generation_started`（範囲より前のものを含む）から変わった計測の条件を、`driver`、`driver_modified`（taint に O があるか）、`units`、`steps`、`width_mhz`、`dwell_ms_2ghz`、`dwell_ms_5ghz`、`dwell_ms_6ghz` の順に並べる。前と今のどちらかに記録のない項目は比べない。変わっていなければ空の配列。

## 性能

30 日分の合成 DB（`python3 -m wpp.store.synthetic`、observation 約 330 万行、約 890MB）で、Mac（Python 3.14）で測った最も遅い応答。Core i3-7100T のホストでは、この 4〜5 倍かかった。

| API | 時間 | 大きさ |
| --- | --- | --- |
| heatmap 24 時間 | 32 ms | 68 KiB |
| heatmap 7 日 | 14 ms | 156 KiB |
| heatmap 30 日 | 59 ms | 721 KiB |
| series 30 日 | 17 ms | 67 KiB |
| channels | 1 ms | 53 KiB |

- 最も遅いのは 6GHz（24 行）。目標は 7 日 / 30 日で 300ms 以下。
- 時間の大半は SQL の `GROUP BY` の並べ替えなので、観測率は列ごとに索引の範囲を読み、15 分の列のロールアップは GROUP BY をしないで読む。
- SQLite は統計（ANALYZE）がないと、時刻の範囲で読むときにも band で始まる索引を選び、30 日分を読んでしまう（24 時間の BSS のヒートマップで 0.5 秒、`/api/channels` で 1.5 秒かかった）。observation の表を時刻の範囲で読むときは、時刻の索引を指定している（`INDEXED BY`）。
