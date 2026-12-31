-- 最初のスキーマ（docs/design.md「保存」）。時刻はすべて UTC の epoch ミリ秒。
-- 識別子（MAC、SSID、BSSID、IF 名）を入れる列は作らない。

-- 1 dwell = 1行。フレームの量は受信の単位（20MHz のチャンネル、または 80MHz のまとまり）の観測
CREATE TABLE observation (
    id INTEGER PRIMARY KEY,
    started_ms INTEGER NOT NULL,
    cycle INTEGER NOT NULL,
    band TEXT NOT NULL,
    channel INTEGER NOT NULL,           -- 主チャンネル
    frequency_mhz INTEGER NOT NULL,
    width_mhz INTEGER NOT NULL,
    unit_channel INTEGER NOT NULL,      -- 受信の単位の中心チャンネル（20MHz なら channel と同じ）
    dwell_ms INTEGER NOT NULL,
    guard_ms INTEGER NOT NULL,
    switch_ms INTEGER NOT NULL,
    drops INTEGER NOT NULL,
    frames_mgmt INTEGER NOT NULL,
    frames_ctrl INTEGER NOT NULL,
    frames_data INTEGER NOT NULL,
    frames_other_primary INTEGER NOT NULL,
    bytes_total INTEGER NOT NULL,
    undecodable INTEGER NOT NULL,
    retry_count INTEGER NOT NULL,
    retry_eligible INTEGER NOT NULL,
    fcs_good INTEGER NOT NULL,
    fcs_bad INTEGER NOT NULL,
    fcs_unverified INTEGER NOT NULL,
    header_invalid INTEGER NOT NULL,
    rssi_b00 INTEGER NOT NULL,
    rssi_b01 INTEGER NOT NULL,
    rssi_b02 INTEGER NOT NULL,
    rssi_b03 INTEGER NOT NULL,
    rssi_b04 INTEGER NOT NULL,
    rssi_b05 INTEGER NOT NULL,
    rssi_b06 INTEGER NOT NULL,
    rssi_b07 INTEGER NOT NULL,
    rssi_b08 INTEGER NOT NULL,
    rssi_b09 INTEGER NOT NULL,
    rssi_b10 INTEGER NOT NULL,
    rssi_b11 INTEGER NOT NULL,
    rssi_b12 INTEGER NOT NULL,
    rssi_b13 INTEGER NOT NULL,
    rssi_b14 INTEGER NOT NULL,
    rssi_b15 INTEGER NOT NULL,
    rssi_count INTEGER NOT NULL,
    rssi_sum INTEGER NOT NULL,
    rssi_min INTEGER,
    rssi_max INTEGER,
    airtime_est_us INTEGER NOT NULL,
    airtime_rated_frames INTEGER NOT NULL,
    nav_us INTEGER NOT NULL,
    survey_active_ms INTEGER,
    survey_busy_ms INTEGER,
    survey_rx_ms INTEGER,
    survey_tx_ms INTEGER,
    noise_sum INTEGER NOT NULL,
    noise_count INTEGER NOT NULL,
    availability TEXT NOT NULL          -- 指標グループ → {state, reason} の JSON。supported で理由のないグループは省く
);
CREATE INDEX observation_started ON observation (started_ms);
CREATE INDEX observation_unit ON observation (band, unit_channel, width_mhz, started_ms);

-- observation ごとの、20MHz のチャンネルごとの BSS の量。visited が 0 なら bss_* は NULL
CREATE TABLE observation_bss (
    observation_id INTEGER NOT NULL,
    started_ms INTEGER NOT NULL,
    band TEXT NOT NULL,
    channel INTEGER NOT NULL,
    visited INTEGER NOT NULL,
    bss_primary INTEGER,
    bss_overlap INTEGER,
    ssid_count INTEGER,
    hidden_count INTEGER,
    bss_seen INTEGER NOT NULL,
    bssload_reports INTEGER NOT NULL,
    cu_sum INTEGER NOT NULL,
    cu_max INTEGER,
    sta_sum INTEGER NOT NULL,
    sta_max INTEGER,
    PRIMARY KEY (observation_id, channel)
) WITHOUT ROWID;
CREATE INDEX observation_bss_started ON observation_bss (started_ms);
CREATE INDEX observation_bss_channel ON observation_bss (band, channel, started_ms);

-- 15分ごと × 受信の単位。observation の量を足し込む（最小・最大はそのまま比べる）
CREATE TABLE rollup_15m (
    bucket_start_ms INTEGER NOT NULL,
    band TEXT NOT NULL,
    unit_channel INTEGER NOT NULL,
    width_mhz INTEGER NOT NULL,
    observations INTEGER NOT NULL DEFAULT 0,
    dwell_ms INTEGER NOT NULL DEFAULT 0,
    guard_ms INTEGER NOT NULL DEFAULT 0,
    switch_ms INTEGER NOT NULL DEFAULT 0,
    drops INTEGER NOT NULL DEFAULT 0,
    frames_mgmt INTEGER NOT NULL DEFAULT 0,
    frames_ctrl INTEGER NOT NULL DEFAULT 0,
    frames_data INTEGER NOT NULL DEFAULT 0,
    frames_other_primary INTEGER NOT NULL DEFAULT 0,
    bytes_total INTEGER NOT NULL DEFAULT 0,
    undecodable INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    retry_eligible INTEGER NOT NULL DEFAULT 0,
    fcs_good INTEGER NOT NULL DEFAULT 0,
    fcs_bad INTEGER NOT NULL DEFAULT 0,
    fcs_unverified INTEGER NOT NULL DEFAULT 0,
    header_invalid INTEGER NOT NULL DEFAULT 0,
    rssi_b00 INTEGER NOT NULL DEFAULT 0,
    rssi_b01 INTEGER NOT NULL DEFAULT 0,
    rssi_b02 INTEGER NOT NULL DEFAULT 0,
    rssi_b03 INTEGER NOT NULL DEFAULT 0,
    rssi_b04 INTEGER NOT NULL DEFAULT 0,
    rssi_b05 INTEGER NOT NULL DEFAULT 0,
    rssi_b06 INTEGER NOT NULL DEFAULT 0,
    rssi_b07 INTEGER NOT NULL DEFAULT 0,
    rssi_b08 INTEGER NOT NULL DEFAULT 0,
    rssi_b09 INTEGER NOT NULL DEFAULT 0,
    rssi_b10 INTEGER NOT NULL DEFAULT 0,
    rssi_b11 INTEGER NOT NULL DEFAULT 0,
    rssi_b12 INTEGER NOT NULL DEFAULT 0,
    rssi_b13 INTEGER NOT NULL DEFAULT 0,
    rssi_b14 INTEGER NOT NULL DEFAULT 0,
    rssi_b15 INTEGER NOT NULL DEFAULT 0,
    rssi_count INTEGER NOT NULL DEFAULT 0,
    rssi_sum INTEGER NOT NULL DEFAULT 0,
    rssi_min INTEGER,
    rssi_max INTEGER,
    airtime_est_us INTEGER NOT NULL DEFAULT 0,
    airtime_rated_frames INTEGER NOT NULL DEFAULT 0,
    nav_us INTEGER NOT NULL DEFAULT 0,
    survey_dwells INTEGER NOT NULL DEFAULT 0,   -- survey が取れた observation の数
    survey_active_ms INTEGER,                   -- survey が一度も取れなければ NULL
    survey_busy_ms INTEGER,
    survey_rx_ms INTEGER,
    survey_tx_ms INTEGER,
    noise_sum INTEGER NOT NULL DEFAULT 0,
    noise_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (bucket_start_ms, band, unit_channel, width_mhz)
) WITHOUT ROWID;

-- 15分ごと × 20MHz のチャンネル。BSS の数は合計と最大を持つ（平均は合計 / samples）
CREATE TABLE rollup_bss_15m (
    bucket_start_ms INTEGER NOT NULL,
    band TEXT NOT NULL,
    channel INTEGER NOT NULL,
    observations INTEGER NOT NULL DEFAULT 0,
    samples INTEGER NOT NULL DEFAULT 0,         -- visited の observation の数
    bss_primary_sum INTEGER NOT NULL DEFAULT 0,
    bss_primary_max INTEGER,
    bss_overlap_sum INTEGER NOT NULL DEFAULT 0,
    bss_overlap_max INTEGER,
    ssid_count_max INTEGER,
    hidden_count_max INTEGER,
    bss_seen INTEGER NOT NULL DEFAULT 0,
    bssload_reports INTEGER NOT NULL DEFAULT 0,
    cu_sum INTEGER NOT NULL DEFAULT 0,
    cu_max INTEGER,
    sta_sum INTEGER NOT NULL DEFAULT 0,
    sta_max INTEGER,
    PRIMARY KEY (bucket_start_ms, band, channel)
) WITHOUT ROWID;

-- iw phy から得たチャンネルの一覧（generation ごとに書き直す）
CREATE TABLE channel_catalog (
    band TEXT NOT NULL,
    channel INTEGER NOT NULL,
    frequency_mhz INTEGER NOT NULL,
    disabled INTEGER NOT NULL,
    no_ir INTEGER NOT NULL,
    radar INTEGER NOT NULL,
    dfs INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    last_observed_ms INTEGER,                   -- 主チャンネルとして最後に受信した時刻
    PRIMARY KEY (band, channel)
) WITHOUT ROWID;

-- sensor の状態（1行だけ）
CREATE TABLE sensor_status (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL,                        -- running / retrying
    driver TEXT,
    started_ms INTEGER NOT NULL,
    heartbeat_ms INTEGER NOT NULL,
    cycle INTEGER,
    cycle_planned_ms INTEGER,
    cycle_actual_ms INTEGER,
    last_event_code TEXT,
    last_event_ms INTEGER
);

-- 起動、NIC の喪失と復帰などの状態の変化。detail に識別子は入れない
CREATE TABLE event (
    id INTEGER PRIMARY KEY,
    at_ms INTEGER NOT NULL,
    code TEXT NOT NULL,
    detail TEXT NOT NULL                        -- JSON
);
CREATE INDEX event_at ON event (at_ms);
