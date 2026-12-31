-- 空き時間に −62 dBm 以上だった時間（改修版の rtw89 の sysfs の monitor_survey の nhm_over_62。2.4GHz だけ。
-- docs/metrics.md「survey」）。survey_nhm_62_count は数（1 つが 4us）で、survey_nhm_b10（−75 dBm 以上）の内数。
-- survey_nhm_62_active_us は測れた時間（空き時間でない時間も含む）。survey_nhm_active_us と別に持つのは、この行を
-- 返さない版の driver の observation が同じ 15 分に混ざっても、割合がずれないようにするため。
-- 5/6GHz と、この行を返さない版の driver では NULL。列を足すだけなので、今ある行はそのまま（NULL）。
ALTER TABLE observation ADD COLUMN survey_nhm_62_active_us INTEGER;
ALTER TABLE observation ADD COLUMN survey_nhm_62_count INTEGER;

ALTER TABLE rollup_15m ADD COLUMN survey_nhm_62_active_us INTEGER;
ALTER TABLE rollup_15m ADD COLUMN survey_nhm_62_count INTEGER;
