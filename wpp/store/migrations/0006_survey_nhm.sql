-- 空き時間の電波の強さの分布（NHM。改修版の rtw89 の sysfs の monitor_survey の nhm_count。docs/metrics.md「survey」）。
-- 空き時間は、受信、誤検出、EDCCA、送信のどれでもない時間。survey_nhm_b00〜b10 は区間ごとの数で、1 つが 4us。
-- 区切りは −106、−103、−100、−97、−94、−91、−88、−85、−81、−75 dBm（b00 は −106 dBm 未満、b10 は −75 dBm 以上）。
-- driver の最後の区間（−1 dBm 以上。upstream の回避策の区間で、雑音ではない）は残さない。
-- survey_nhm_active_us は測れた時間（空き時間でない時間も含む）。
-- 分布を返す版の driver で、すべての窓で分布を読めたときだけ値が入り、それ以外の observation は NULL。
-- 列を足すだけなので、今ある行（この版より前の sensor の行）はそのまま（NULL）。
ALTER TABLE observation ADD COLUMN survey_nhm_active_us INTEGER;  -- 測れた時間
ALTER TABLE observation ADD COLUMN survey_nhm_b00 INTEGER;  -- −106 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b01 INTEGER;  -- −106 dBm 以上 −103 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b02 INTEGER;  -- −103 dBm 以上 −100 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b03 INTEGER;  -- −100 dBm 以上 −97 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b04 INTEGER;  -- −97 dBm 以上 −94 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b05 INTEGER;  -- −94 dBm 以上 −91 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b06 INTEGER;  -- −91 dBm 以上 −88 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b07 INTEGER;  -- −88 dBm 以上 −85 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b08 INTEGER;  -- −85 dBm 以上 −81 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b09 INTEGER;  -- −81 dBm 以上 −75 dBm 未満
ALTER TABLE observation ADD COLUMN survey_nhm_b10 INTEGER;  -- −75 dBm 以上

ALTER TABLE rollup_15m ADD COLUMN survey_nhm_active_us INTEGER;  -- 分布が一度も取れなければ NULL
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b00 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b01 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b02 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b03 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b04 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b05 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b06 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b07 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b08 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b09 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_b10 INTEGER;
