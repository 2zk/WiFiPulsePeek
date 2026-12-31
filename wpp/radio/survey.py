"""survey（チャンネルの busy time など）の読み取り。読むだけで、何も変更しない。

対応するのは改修版の rtw89 など、`iw dev <IF> survey dump` に channel active time を返す driver だけ。
最初に読んだときに値がなければ、その generation の間は非対応として読まない（docs/design.md「チャンネル巡回」）。

改修版の rtw89 は、busy の内訳と空き時間（IFS）の分布を sysfs の `monitor_survey` でも返す
（drivers/README.md）。survey と同じく、チャンネルを設定するたびに 0 に戻る累計。空き時間の総数（`ifs_total`）は、
回数を正しく数えられる driver だけが返す。
空き時間の電波の強さの分布（`nhm_count`）は、雑音を測っている dwell でだけ返る。−62 dBm 以上の数（`nhm_over_62`）は、
2.4GHz でだけ返る。
"""

import re
from dataclasses import dataclass, replace
from pathlib import Path

from wpp.commands import CommandError, CommandRunner
from wpp.radio.devices import SYSFS_ROOT

_FREQUENCY = re.compile(r"^\s*frequency:\s*(\d+)\s*MHz(.*)$")
_FIELDS = {
    "noise": "noise_dbm",
    "channel active time": "active_ms",
    "channel busy time": "busy_ms",
    "channel receive time": "rx_ms",
    "channel transmit time": "tx_ms",
}
_VALUE = re.compile(r"^\s*([a-z ]+):\s*(-?\d+)\s*(?:dBm|ms)\s*$")


@dataclass(frozen=True)
class SurveyDetail:
    """sysfs の monitor_survey の値。時間は us、ifs_count は区間ごとの空き時間の回数。"""

    frequency_mhz: int
    active_us: int
    rx_cck_us: int
    rx_ofdm_us: int
    fa_cck_us: int
    fa_ofdm_us: int
    edcca_us: int
    ifs_upper_us: tuple[int, ...]  # 区間の上端
    ifs_count: tuple[int, ...]
    ifs_saturated: int  # どこかの区間の回数が上限に達した窓の数
    ifs_total: int | None = None  # 空き時間の総数（区間によらない）。返さない版の driver では None
    # 空き時間の電波の強さの区間ごとの数（NHM の 12 区間）。測っていないか、読めなかった窓があれば None
    nhm_count: tuple[int, ...] | None = None
    # nhm_count のうち −62 dBm 以上の数（2.4GHz だけ）。返さない版の driver や、nhm_count がないときは None
    nhm_over_62: int | None = None

    def since(self, before: "SurveyDetail | None") -> "SurveyDetail":
        """before からの増分。同じ周波数と区間で値が増えているときだけ引き、そうでなければ自分を返す。"""
        if (before is None or before.frequency_mhz != self.frequency_mhz or self.active_us < before.active_us
                or before.ifs_upper_us != self.ifs_upper_us):
            return self
        return replace(
            self,
            active_us=self.active_us - before.active_us,
            rx_cck_us=max(self.rx_cck_us - before.rx_cck_us, 0),
            rx_ofdm_us=max(self.rx_ofdm_us - before.rx_ofdm_us, 0),
            fa_cck_us=max(self.fa_cck_us - before.fa_cck_us, 0),
            fa_ofdm_us=max(self.fa_ofdm_us - before.fa_ofdm_us, 0),
            edcca_us=max(self.edcca_us - before.edcca_us, 0),
            ifs_count=tuple(max(a - b, 0) for a, b in zip(self.ifs_count, before.ifs_count, strict=True)),
            ifs_saturated=max(self.ifs_saturated - before.ifs_saturated, 0),
            # 前に総数がなければ、ほかの値と同じ期間の総数は求められない
            ifs_total=(max(self.ifs_total - before.ifs_total, 0)
                       if self.ifs_total is not None and before.ifs_total is not None else None),
            nhm_count=(tuple(max(a - b, 0) for a, b in zip(self.nhm_count, before.nhm_count, strict=True))
                       if self.nhm_count is not None and before.nhm_count is not None else None),
            nhm_over_62=(max(self.nhm_over_62 - before.nhm_over_62, 0)
                         if self.nhm_over_62 is not None and before.nhm_over_62 is not None else None),
        )


_DETAIL_FIELDS = {
    "active_us": "active_us",
    "cck_rx_us": "rx_cck_us",
    "ofdm_rx_us": "rx_ofdm_us",
    "cck_fa_us": "fa_cck_us",
    "ofdm_fa_us": "fa_ofdm_us",
    "edcca_us": "edcca_us",
    "ifs_saturated": "ifs_saturated",
}
NHM_REPORT_BINS = 12  # NHM の区間の数。最後の区間は upstream の回避策の区間（drivers/README.md）


def parse_survey_detail(text: str) -> SurveyDetail | None:
    """monitor_survey の「名前 値」の行を読む。空（測っていない）か、要る項目が欠けていれば None。"""
    values: dict[str, list[int]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, *numbers = line.split()
        if name in values or not all(n.isascii() and n.isdigit() for n in numbers):
            return None  # 同じ名前が2回、または 0 以上の整数でない
        values[name] = [int(number) for number in numbers]
    try:
        frequency = values["frequency"]
        ifs_upper, ifs_count = values["ifs_upper_us"], values["ifs_count"]
        fields = {field: values[key] for key, field in _DETAIL_FIELDS.items()}
    except KeyError:
        return None
    ifs_total = values.get("ifs_total")  # 返さない版の driver もある
    if (len(frequency) != 1 or any(len(v) != 1 for v in fields.values()) or not ifs_upper
            or len(ifs_upper) != len(ifs_count) or (ifs_total is not None and len(ifs_total) != 1)):
        return None
    nhm_count = _nhm_count(values)
    over_62 = values.get("nhm_over_62")
    return SurveyDetail(frequency_mhz=frequency[0], **{field: v[0] for field, v in fields.items()},
                        ifs_upper_us=tuple(ifs_upper), ifs_count=tuple(ifs_count),
                        ifs_total=ifs_total[0] if ifs_total is not None else None, nhm_count=nhm_count,
                        nhm_over_62=(over_62[0] if nhm_count is not None and over_62 is not None and len(over_62) == 1
                                     else None))


def _nhm_count(values: dict[str, list[int]]) -> tuple[int, ...] | None:
    """NHM の区間ごとの数。分布を読めなかった窓があると、測れた時間（active_us）と合わないので None にする。"""
    count = values.get("nhm_count")
    if count is None or len(count) != NHM_REPORT_BINS or values.get("nhm_windows") != values.get("windows"):
        return None
    return tuple(count)


@dataclass(frozen=True)
class SurveySample:
    frequency_mhz: int
    active_ms: int
    busy_ms: int | None = None
    rx_ms: int | None = None
    tx_ms: int | None = None
    noise_dbm: int | None = None
    detail: SurveyDetail | None = None  # 同じ周波数の monitor_survey（読めたときだけ）

    def since(self, before: "SurveySample | None") -> "SurveySample":
        """before からの増分。同じ周波数で値が増えているときだけ引き、そうでなければ（測り直されたら）自分を返す。"""
        if before is None or before.frequency_mhz != self.frequency_mhz or self.active_ms < before.active_ms:
            return self

        def delta(after: int | None, earlier: int | None) -> int | None:
            if after is None:
                return None
            return max(after - (earlier or 0), 0)

        return replace(
            self,
            active_ms=self.active_ms - before.active_ms,
            busy_ms=delta(self.busy_ms, before.busy_ms),
            rx_ms=delta(self.rx_ms, before.rx_ms),
            tx_ms=delta(self.tx_ms, before.tx_ms),
            # dwell の前に読めなかったら、チャンネルの設定からの累計になってしまうので使わない
            detail=self.detail.since(before.detail) if self.detail is not None and before.detail is not None else None,
        )


def parse_survey_dump(output: str) -> SurveySample | None:
    """使用中（in use）のチャンネルの項目を返す。active time がなければ None。"""
    in_use = False
    frequency: int | None = None
    values: dict[str, int] = {}
    for line in output.splitlines():
        match = _FREQUENCY.match(line)
        if match is not None:
            if in_use:
                break
            in_use = "in use" in match[2]
            frequency = int(match[1])
            values = {}
            continue
        if not in_use:
            continue
        value = _VALUE.match(line)
        if value is not None and value[1].strip() in _FIELDS:
            values[_FIELDS[value[1].strip()]] = int(value[2])
    if not in_use or frequency is None or "active_ms" not in values:
        return None
    return SurveySample(frequency_mhz=frequency, **values)


class SurveyReader:
    def __init__(self, runner: CommandRunner, interface: str, sysfs_root: Path = SYSFS_ROOT) -> None:
        self._runner = runner
        self._interface = interface
        self._detail_path = sysfs_root / "class" / "net" / interface / "device" / "monitor_survey"
        self.supported: bool | None = None  # None はまだ読んでいない
        self.detail_supported: bool | None = None  # monitor_survey のファイルがあるか

    def read(self) -> SurveySample | None:
        if self.supported is False:
            return None
        try:
            sample = parse_survey_dump(self._runner.run(("iw", "dev", self._interface, "survey", "dump")).stdout)
        except CommandError:
            sample = None
        if self.supported is None:
            self.supported = sample is not None
        if sample is None:
            return None
        detail = self._read_detail()
        if detail is None or detail.frequency_mhz != sample.frequency_mhz:
            return sample
        return replace(sample, detail=detail)

    def _read_detail(self) -> SurveyDetail | None:
        """monitor_survey を読む。ファイルがなければ（標準のドライバ）、この generation の間は読まない。

        iw の survey と別に読むので、間に 100ms の窓が終わると、値が 1 窓分ずれることがある。
        """
        if self.detail_supported is False:
            return None
        try:
            text = self._detail_path.read_text()
        except FileNotFoundError:
            self.detail_supported = False
            return None
        except OSError:
            return None
        self.detail_supported = True
        return parse_survey_detail(text)
