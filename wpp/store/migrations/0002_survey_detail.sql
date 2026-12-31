-- busy の内訳（改修版の rtw89 の sysfs の monitor_survey。docs/metrics.md「survey」）。
-- 内訳を読めなかった observation（標準の driver、dwell の前に読めなかったなど）は NULL。
-- 割合の分母は survey_active_ms ではなく survey_detail_active_us にする（ロールアップの行の中で内訳の有無が混ざってもずれない）。
-- 単位は us（5GHz の誤検出は 1 dwell で 1ms に満たないことが多く、ms に丸めると消える）。
-- 列を足すだけなので、今ある行はそのまま（NULL）。
ALTER TABLE observation ADD COLUMN survey_detail_active_us INTEGER;  -- 内訳を測れた時間
ALTER TABLE observation ADD COLUMN survey_rx_cck_us INTEGER;         -- CCK の受信（CCA。誤検出を除く）
ALTER TABLE observation ADD COLUMN survey_rx_ofdm_us INTEGER;        -- OFDM の受信
ALTER TABLE observation ADD COLUMN survey_fa_cck_us INTEGER;         -- CCK の誤検出
ALTER TABLE observation ADD COLUMN survey_fa_ofdm_us INTEGER;        -- OFDM の誤検出
ALTER TABLE observation ADD COLUMN survey_edcca_us INTEGER;          -- EDCCA（CCA なし）

ALTER TABLE rollup_15m ADD COLUMN survey_detail_active_us INTEGER;   -- 内訳が一度も取れなければ NULL
ALTER TABLE rollup_15m ADD COLUMN survey_rx_cck_us INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_rx_ofdm_us INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_fa_cck_us INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_fa_ofdm_us INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_edcca_us INTEGER;
