-- 空き時間（IFS）の長さの分布（改修版の rtw89 の sysfs の monitor_survey。docs/metrics.md「survey」）。
-- survey_ifs_b0〜b3 は区間ごとの回数（区間の上端は 8、32、128、512us）、survey_ifs_total は区間によらない総数
-- （512us より長いものも含む）、survey_ifs_active_us は測れた時間。
-- 総数を返す版の driver（それより前の版では 8852C の回数が常に 0 だった）で、区間が上のとおりのときだけ値が入り、
-- それ以外の observation は NULL。列を足すだけなので、今ある行（この版より前の sensor の行）はそのまま（NULL）。
ALTER TABLE observation ADD COLUMN survey_ifs_active_us INTEGER;  -- 空き時間を測れた時間
ALTER TABLE observation ADD COLUMN survey_ifs_b0 INTEGER;         -- 8us 以下の空き時間の回数
ALTER TABLE observation ADD COLUMN survey_ifs_b1 INTEGER;         -- 8us より長く 32us 以下
ALTER TABLE observation ADD COLUMN survey_ifs_b2 INTEGER;         -- 32us より長く 128us 以下
ALTER TABLE observation ADD COLUMN survey_ifs_b3 INTEGER;         -- 128us より長く 512us 以下
ALTER TABLE observation ADD COLUMN survey_ifs_total INTEGER;      -- 空き時間の総数

ALTER TABLE rollup_15m ADD COLUMN survey_ifs_active_us INTEGER;   -- 空き時間が一度も取れなければ NULL
ALTER TABLE rollup_15m ADD COLUMN survey_ifs_b0 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_ifs_b1 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_ifs_b2 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_ifs_b3 INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_ifs_total INTEGER;
