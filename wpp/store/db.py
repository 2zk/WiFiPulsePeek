"""SQLite への保存（docs/design.md「保存」）。

- 書き込むのは sensor だけ（単一ライター）。serve は open_readonly で読む。
- 1巡分の observation の書き込みと、ロールアップの UPSERT を1トランザクションで行う。
- ロールアップでは件数・合計を足し込み、最小・最大は比べる。survey のように NULL があり得る量は、
  NULL でない値だけを足し、一度も値がなければ NULL のままにする（0 と NULL を保つ）。
- 保持期間を過ぎた行は、1時間ごとに少しずつ（表ごとに PURGE_BATCH 行まで）削除する。
"""

import json
import os
import sqlite3
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from urllib.parse import quote

from wpp.aggregate.observation import (
    IFS_COLUMNS, NHM_62_COLUMNS, NHM_COLUMNS, RSSI_BIN_COUNT, SNR_BIN_COUNT, ChannelBss, Observation,
)
from wpp.availability import Availability
from wpp.config import StorageConfig
from wpp.radio.models import Channel

BUCKET_MS = 15 * 60 * 1000
DAY_MS = 24 * 60 * 60 * 1000
PURGE_INTERVAL_MS = 60 * 60 * 1000
PURGE_BATCH = 5000
BUSY_TIMEOUT_MS = 5000

RSSI_BINS = tuple(f"rssi_b{index:02d}" for index in range(RSSI_BIN_COUNT))
# FCS 不良のフレームの分（RSSI_BINS の内数）
RSSI_BAD_BINS = tuple(f"rssi_bad_b{index:02d}" for index in range(RSSI_BIN_COUNT))
# 受信の品質。SNR の分布と、そのうち FCS 不良のフレームの分（内数）
SNR_BINS = tuple(f"snr_b{index:02d}" for index in range(SNR_BIN_COUNT))
SNR_BAD_BINS = tuple(f"snr_bad_b{index:02d}" for index in range(SNR_BIN_COUNT))
_HIST_BINS = (*RSSI_BINS, *RSSI_BAD_BINS, *SNR_BINS, *SNR_BAD_BINS)
# observation と rollup_15m で足し込む量
SUM_COLUMNS = (
    "dwell_ms", "guard_ms", "switch_ms", "drops",
    "frames_mgmt", "frames_ctrl", "frames_data", "frames_other_primary", "bytes_total", "undecodable",
    "retry_count", "retry_eligible", "fcs_good", "fcs_bad", "fcs_unverified", "header_invalid",
    *RSSI_BINS, "rssi_count", "rssi_sum", *RSSI_BAD_BINS, "rssi_bad_count", "rssi_bad_sum",
    *SNR_BINS, "snr_count", "snr_sum", *SNR_BAD_BINS, "snr_bad_count", "snr_bad_sum", "evm_count", "evm_sum",
    "airtime_est_us", "airtime_rated_frames", "nav_us", "noise_sum", "noise_count",
)
# survey の内訳（survey_detail_*、survey_rx_cck_us など）は改修版の rtw89 の monitor_survey から
SURVEY_DETAIL_COLUMNS = (
    "survey_detail_active_us", "survey_rx_cck_us", "survey_rx_ofdm_us", "survey_fa_cck_us", "survey_fa_ofdm_us",
    "survey_edcca_us",
)
# 空き時間（IFS）の長さの分布（IFS_COLUMNS。測れた時間、区間ごとの回数、総数）と、空き時間の電波の強さの分布
# （NHM_COLUMNS。測れた時間、区間ごとの数）、そのうち −62 dBm 以上の分（NHM_62_COLUMNS）
NULLABLE_SUM_COLUMNS = (
    "survey_active_ms", "survey_busy_ms", "survey_rx_ms", "survey_tx_ms", *SURVEY_DETAIL_COLUMNS, *IFS_COLUMNS,
    *NHM_COLUMNS, *NHM_62_COLUMNS,
)
OBSERVATION_COLUMNS = (
    "started_ms", "cycle", "band", "channel", "frequency_mhz", "width_mhz", "unit_channel",
    *SUM_COLUMNS, "rssi_min", "rssi_max", *NULLABLE_SUM_COLUMNS, "availability",
)
BSS_COLUMNS = (
    "observation_id", "started_ms", "band", "channel", "visited", "bss_primary", "bss_overlap", "ssid_count",
    "hidden_count", "bss_seen", "bssload_reports", "cu_sum", "cu_max", "sta_sum", "sta_max",
)
# Observation の同名の属性から取る（ヒストグラムの bin は rssi_hist などから）
_OBSERVATION_FIELDS = tuple(name for name in SUM_COLUMNS if name not in _HIST_BINS)
_OBSERVATION_SQL = (f"INSERT INTO observation ({', '.join(OBSERVATION_COLUMNS)}) "
                    f"VALUES ({', '.join('?' * len(OBSERVATION_COLUMNS))})")
_BSS_SQL = f"INSERT INTO observation_bss ({', '.join(BSS_COLUMNS)}) VALUES ({', '.join('?' * len(BSS_COLUMNS))})"
# 保持期間を過ぎた行を消す表: (表, 時刻の列, 主キーの列, observation の保持期間で消すか)。
# WITHOUT ROWID の表には rowid がないので、主キーの列で消す
_PURGE_TABLES = (
    ("observation", "started_ms", ("id",), True),
    ("observation_bss", "started_ms", ("observation_id", "channel"), True),
    ("rollup_15m", "bucket_start_ms", ("bucket_start_ms", "band", "unit_channel", "width_mhz"), False),
    ("rollup_bss_15m", "bucket_start_ms", ("bucket_start_ms", "band", "channel"), False),
    ("event", "at_ms", ("id",), False),
)


class StoreError(RuntimeError):
    pass


def _min_or_max(function: str, column: str) -> str:
    # SQLite の min()/max() は引数に NULL があると NULL を返すので、NULL でない方を残す
    return f"{column} = coalesce({function}({column}, excluded.{column}), {column}, excluded.{column})"


def _nullable_sum(column: str) -> str:
    return (f"{column} = CASE WHEN excluded.{column} IS NULL THEN {column} "
            f"ELSE coalesce({column}, 0) + excluded.{column} END")


_ROLLUP_COLUMNS = ("bucket_start_ms", "band", "unit_channel", "width_mhz", "observations", *SUM_COLUMNS,
                   "rssi_min", "rssi_max", "survey_dwells", *NULLABLE_SUM_COLUMNS)
_ROLLUP_SQL = (
    f"INSERT INTO rollup_15m ({', '.join(_ROLLUP_COLUMNS)}) VALUES ({', '.join('?' * len(_ROLLUP_COLUMNS))}) "
    "ON CONFLICT (bucket_start_ms, band, unit_channel, width_mhz) DO UPDATE SET "
    + ", ".join(
        [f"{c} = {c} + excluded.{c}" for c in ("observations", *SUM_COLUMNS, "survey_dwells")]
        + [_min_or_max("min", "rssi_min"), _min_or_max("max", "rssi_max")]
        + [_nullable_sum(c) for c in NULLABLE_SUM_COLUMNS]
    )
)
_ROLLUP_BSS_COLUMNS = (
    "bucket_start_ms", "band", "channel", "observations", "samples", "bss_primary_sum", "bss_primary_max",
    "bss_overlap_sum", "bss_overlap_max", "ssid_count_max", "hidden_count_max", "bss_seen", "bssload_reports",
    "cu_sum", "cu_max", "sta_sum", "sta_max",
)
_ROLLUP_BSS_SQL = (
    f"INSERT INTO rollup_bss_15m ({', '.join(_ROLLUP_BSS_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(_ROLLUP_BSS_COLUMNS))}) "
    "ON CONFLICT (bucket_start_ms, band, channel) DO UPDATE SET "
    + ", ".join(
        [f"{c} = {c} + excluded.{c}" for c in ("observations", "samples", "bss_primary_sum", "bss_overlap_sum",
                                                "bss_seen", "bssload_reports", "cu_sum", "sta_sum")]
        + [_min_or_max("max", c) for c in ("bss_primary_max", "bss_overlap_max", "ssid_count_max",
                                            "hidden_count_max", "cu_max", "sta_max")]
    )
)


# DB のファイルの権限。SQLite は -wal と -shm を DB と同じ権限（にプロセスの umask をかけたもの）で作る。
# sensor が止まっている間に serve が DB を開くと、-wal と -shm の持ち主は serve になる。
# group（wpp-data）が書けないと、次に起動した sensor が「readonly database」で書けなくなる
DB_FILE_MODE = 0o660


def connect(path: Path) -> sqlite3.Connection:
    """書き込み用の接続を開き、WAL にしてマイグレーションを適用する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, isolation_level=None)  # トランザクションは明示的に BEGIN する
    if path.stat().st_mode & 0o777 != DB_FILE_MODE:
        os.chmod(path, DB_FILE_MODE)
    connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    if connection.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower() != "wal":
        connection.close()
        raise StoreError("DB を WAL にできない")
    try:
        connection.execute("PRAGMA synchronous = NORMAL")
        migrate(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def open_readonly(path: Path) -> sqlite3.Connection:
    """serve 用の読み取り専用の接続。書き込もうとするとエラーになる。"""
    connection = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, isolation_level=None)
    connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    connection.execute("PRAGMA query_only = ON")
    return connection


def migrations() -> list[tuple[int, str]]:
    """(番号, SQL) の並び。ファイル名は「4桁の番号_説明.sql」。"""
    items = []
    for entry in resources.files("wpp.store").joinpath("migrations").iterdir():
        name = entry.name
        if name.endswith(".sql"):
            items.append((int(name.split("_", 1)[0]), entry.read_text(encoding="utf-8")))
    items.sort()
    if [number for number, _ in items] != list(range(1, len(items) + 1)):
        raise StoreError("マイグレーションの番号が連番でない")
    return items


def migrate(connection: sqlite3.Connection) -> int:
    """まだ適用していないマイグレーションを順に適用し、適用後の版を返す。"""
    current = connection.execute("PRAGMA user_version").fetchone()[0]
    available = migrations()
    if current > len(available):
        raise StoreError("DB の版がこのプログラムより新しい")
    for number, sql in available[current:]:
        connection.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;")
    return connection.execute("PRAGMA user_version").fetchone()[0]


def encode_availability(observation: Observation) -> str:
    """supported で理由のないグループは省く（行を小さくするため）。読むときは、ないグループを supported とみなす。"""
    return json.dumps(
        {
            group: {"state": value.state.value, "reason": value.reason}
            for group, value in observation.availability.items()
            if value.state is not Availability.SUPPORTED or value.reason is not None
        },
        sort_keys=True, separators=(",", ":"),
    )


def bucket_start(ms: int) -> int:
    return ms - ms % BUCKET_MS


class Store:
    def __init__(self, connection: sqlite3.Connection, retention: StorageConfig) -> None:
        self._db = connection
        self._retention = retention
        self._last_purge_ms: int | None = None
        self._purge_pending = False

    @classmethod
    def open(cls, retention: StorageConfig) -> "Store":
        return cls(connect(retention.path), retention)

    def close(self) -> None:
        self._db.close()

    def write_cycle(self, observations: Sequence[Observation]) -> None:
        """1巡分の observation とロールアップの更新を、1トランザクションで書く。"""
        if not observations:
            return
        with self._transaction():
            for observation in observations:
                self._insert(observation)

    def write_catalog(self, channels: Sequence[Channel], at_ms: int) -> None:
        with self._transaction():
            for item in channels:
                self._db.execute(
                    "INSERT INTO channel_catalog (band, channel, frequency_mhz, disabled, no_ir, radar, dfs, updated_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (band, channel) DO UPDATE SET "
                    "frequency_mhz = excluded.frequency_mhz, disabled = excluded.disabled, no_ir = excluded.no_ir, "
                    "radar = excluded.radar, dfs = excluded.dfs, updated_ms = excluded.updated_ms",
                    (item.band, item.channel, item.frequency_mhz, item.disabled, item.no_ir, item.radar, item.dfs, at_ms),
                )

    def write_event(self, code: str, at_ms: int, detail: dict[str, object]) -> None:
        with self._transaction():
            self._db.execute("INSERT INTO event (at_ms, code, detail) VALUES (?, ?, ?)",
                             (at_ms, code, json.dumps(detail, ensure_ascii=False, sort_keys=True)))
            self._db.execute(
                "UPDATE sensor_status SET last_event_code = ?, last_event_ms = ?, heartbeat_ms = ?, "
                "state = ? WHERE id = 1",
                (code, at_ms, at_ms, "retrying" if code in ("device_lost", "device_unavailable") else "running"),
            )

    def write_status(self, *, at_ms: int, state: str, driver: str | None = None, started_ms: int | None = None,
                     cycle: int | None = None, planned_ms: int | None = None, actual_ms: float | None = None) -> None:
        with self._transaction():
            self._db.execute(
                "INSERT INTO sensor_status (id, state, driver, started_ms, heartbeat_ms, cycle, cycle_planned_ms, "
                "cycle_actual_ms) VALUES (1, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                "state = excluded.state, heartbeat_ms = excluded.heartbeat_ms, "
                "driver = coalesce(excluded.driver, driver), started_ms = coalesce(?, started_ms), "
                "cycle = coalesce(excluded.cycle, cycle), cycle_planned_ms = coalesce(excluded.cycle_planned_ms, cycle_planned_ms), "
                "cycle_actual_ms = coalesce(excluded.cycle_actual_ms, cycle_actual_ms)",
                (state, driver, started_ms if started_ms is not None else at_ms, at_ms, cycle, planned_ms,
                 None if actual_ms is None else round(actual_ms), started_ms),
            )

    def purge(self, now_ms: int) -> int:
        """保持期間を過ぎた行を削除する。1時間ごとに始め、表ごとに PURGE_BATCH 行まで消す。消しきれなければ次の呼び出しで続ける。"""
        if not self._purge_pending and self._last_purge_ms is not None and now_ms - self._last_purge_ms < PURGE_INTERVAL_MS:
            return 0
        self._last_purge_ms = now_ms
        observation_before = now_ms - self._retention.observation_retention_days * DAY_MS
        rollup_before = now_ms - self._retention.rollup_retention_days * DAY_MS
        deleted = 0
        pending = False
        with self._transaction():
            for table, column, keys, observation in _PURGE_TABLES:
                count = self._delete_batch(table, column, keys, observation_before if observation else rollup_before)
                deleted += count
                pending = pending or count >= PURGE_BATCH
        self._purge_pending = pending
        return deleted

    def _delete_batch(self, table: str, column: str, keys: tuple[str, ...], before: int) -> int:
        key = ", ".join(keys)
        cursor = self._db.execute(
            f"DELETE FROM {table} WHERE ({key}) IN (SELECT {key} FROM {table} WHERE {column} < ? LIMIT ?)",
            (before, PURGE_BATCH),
        )
        return cursor.rowcount

    def _insert(self, observation: Observation) -> None:
        # 観測は主チャンネルのもの。古い版の 80MHz の記録は、まとまりの中心チャンネル（42 など）を単位にしていた。
        # 中心チャンネルは 20MHz のチャンネル番号と重ならないので、同じ表のまま分けて残せる
        unit = observation.channel
        values = {
            "started_ms": observation.started_ms, "cycle": observation.cycle, "band": observation.band,
            "channel": observation.channel, "frequency_mhz": observation.frequency_mhz,
            "width_mhz": observation.width_mhz, "unit_channel": unit,
            **{name: getattr(observation, name) for name in _OBSERVATION_FIELDS},
            **dict(zip(RSSI_BINS, observation.rssi_hist, strict=True)),
            **dict(zip(RSSI_BAD_BINS, observation.rssi_bad_hist, strict=True)),
            **dict(zip(SNR_BINS, observation.snr_hist, strict=True)),
            **dict(zip(SNR_BAD_BINS, observation.snr_bad_hist, strict=True)),
            "rssi_min": observation.rssi_min, "rssi_max": observation.rssi_max,
            **{name: getattr(observation, name) for name in NULLABLE_SUM_COLUMNS if name not in NHM_COLUMNS},
            **dict(zip(NHM_COLUMNS, observation.survey_nhm, strict=True)),
            "availability": encode_availability(observation),
        }
        cursor = self._db.execute(_OBSERVATION_SQL, [values[name] for name in OBSERVATION_COLUMNS])
        observation_id = cursor.lastrowid
        bucket = bucket_start(observation.started_ms)
        survey = observation.survey_active_ms is not None
        self._db.execute(_ROLLUP_SQL, [
            bucket, observation.band, unit, observation.width_mhz, 1,
            *[values[name] for name in SUM_COLUMNS], observation.rssi_min, observation.rssi_max,
            1 if survey else 0, *[values[name] for name in NULLABLE_SUM_COLUMNS],
        ])
        for item in observation.bss:
            self._insert_bss(observation_id, observation, bucket, item)
        self._db.execute(
            "UPDATE channel_catalog SET last_observed_ms = ? WHERE band = ? AND channel = ?",
            (observation.started_ms, observation.band, observation.channel),
        )

    def _insert_bss(self, observation_id: int, observation: Observation, bucket: int, item: ChannelBss) -> None:
        self._db.execute(
            _BSS_SQL,
            (observation_id, observation.started_ms, observation.band, item.channel, item.visited, item.bss_primary,
             item.bss_overlap, item.ssid_count, item.hidden_count, item.bss_seen, item.bssload_reports, item.cu_sum,
             item.cu_max, item.sta_sum, item.sta_max),
        )
        visited = 1 if item.visited else 0
        self._db.execute(_ROLLUP_BSS_SQL, (
            bucket, observation.band, item.channel, 1, visited, item.bss_primary or 0, item.bss_primary,
            item.bss_overlap or 0, item.bss_overlap, item.ssid_count, item.hidden_count, item.bss_seen,
            item.bssload_reports, item.cu_sum, item.cu_max, item.sta_sum, item.sta_max,
        ))

    def _transaction(self) -> "_Transaction":
        return _Transaction(self._db)


class _Transaction:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def __enter__(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self._db.execute("COMMIT" if exc_type is None else "ROLLBACK")
