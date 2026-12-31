"""チャンネルの検出と切替。"""

import re

from wpp.commands import CommandError, CommandRunner
from wpp.radio.models import Channel


class ChannelError(RuntimeError):
    def __init__(self, message: str, *, unsupported: bool = False) -> None:
        super().__init__(message)
        self.unsupported = unsupported  # driver が非対応と明示した場合だけ True


_FREQUENCY = re.compile(r"^\*\s+(\d+)(?:\.0+)?\s+MHz\s+\[(\d+)](.*)$")
_READBACK = re.compile(r"channel\s+\d+\s+\((\d+)\s+MHz\)(?:,\s*width:\s*(\d+)\s+MHz)?(?:[^,\n]*,\s*center1:\s*(\d+)\s+MHz)?")
WIDTHS_MHZ = (20, 40, 80, 160)


def band_of(frequency_mhz: int) -> str | None:
    """周波数（20MHz チャンネルの中心）から帯域名を返す。対象外なら None。"""
    if 2400 <= frequency_mhz < 2500:
        return "2ghz"
    if 4900 <= frequency_mhz < 5900:
        return "5ghz"
    if 5925 <= frequency_mhz <= 7125:
        return "6ghz"
    return None


def center_frequency_mhz(band: str, channel: int) -> int:
    """帯域とチャンネル番号から中心周波数を返す。帯域幅の中心チャンネル（CCFS）にも使える。

    6GHz は 5950 + 5 × n MHz（2 だけは例外で 5935MHz）。チャンネル番号は帯域ごとに重なるので、帯域を必ず添える。
    """
    if channel <= 0:
        raise ValueError("チャンネル番号は正の整数")
    if band == "2ghz":
        return 2484 if channel == 14 else 2407 + 5 * channel
    if band == "5ghz":
        return 5000 + 5 * channel
    if band == "6ghz":
        return 5935 if channel == 2 else 5950 + 5 * channel
    raise ValueError(f"未知の帯域: {band}")


def channel_of(band: str, frequency_mhz: int) -> int | None:
    """center_frequency_mhz の逆。20MHz のチャンネルの中心周波数でなければ None。"""
    if band == "2ghz":
        if frequency_mhz == 2484:
            return 14
        base, low, high = 2407, 1, 13
    elif band == "5ghz":
        base, low, high = 5000, 1, 196
    elif band == "6ghz":
        if frequency_mhz == 5935:
            return 2
        base, low, high = 5950, 1, 233
    else:
        return None
    offset = frequency_mhz - base
    if offset % 5:
        return None
    channel = offset // 5
    return channel if low <= channel <= high else None


def bonded_center_channel(band: str, channel: int, width_mhz: int) -> int | None:
    """主チャンネルと幅から、そのチャンネルを含む標準のまとまりの中心チャンネル番号を返す。

    5GHz は 36 と 149 から、6GHz は 1 から、幅ごとに区切る（例: 5GHz の 80MHz は 36〜48 の中心 42）。
    2.4GHz は 40MHz だけで、上に広げられれば上（HT40+）、だめなら下（HT40-）にする。まとまりがなければ None。
    """
    if width_mhz == 20:
        return channel
    if width_mhz not in WIDTHS_MHZ:
        return None
    if band == "2ghz":
        if width_mhz != 40 or not 1 <= channel <= 13:
            return None
        return channel + 2 if channel + 4 <= 13 else channel - 2
    if band == "5ghz":
        base = 36 if channel < 149 else 149
    elif band == "6ghz":
        base = 1
    else:
        return None
    if channel < base or (channel - base) % 4:
        return None
    block = width_mhz // 5  # まとまりのチャンネル番号の幅（20MHz は 4）
    return base + (channel - base) // block * block + (block - 4) // 2


def bonded_channels(center_channel: int, width_mhz: int) -> list[int]:
    """まとまりに含まれる 20MHz のチャンネル番号。"""
    first = center_channel - (width_mhz // 5 - 4) // 2
    return [first + 4 * index for index in range(width_mhz // 20)]


def parse_iw_phy_info(output: str) -> list[Channel]:
    """`iw phy <phy> info` から 2.4GHz / 5GHz / 6GHz のチャンネルを取り出す。

    使えるかどうかは、規制ドメインを反映した disabled で判断する（6GHz も同じ）。
    """
    channels: list[Channel] = []
    for raw_line in output.splitlines():
        match = _FREQUENCY.match(raw_line.strip())
        if match is None:
            continue
        frequency, number, flags = int(match[1]), int(match[2]), match[3].lower()
        band = band_of(frequency)
        if band is None:
            continue
        disabled = "disabled" in flags
        radar = "radar detection" in flags
        channels.append(Channel(
            band=band,
            channel=number,
            frequency_mhz=frequency,
            disabled=disabled,
            no_ir="no ir" in flags or "no- ir" in flags,
            radar=radar,
            dfs=radar or "dfs" in flags,
        ))
    return channels


class ChannelDiscoverer:
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def discover(self, phy: str) -> list[Channel]:
        try:
            return parse_iw_phy_info(self._runner.run(("iw", "phy", phy, "info")).stdout)
        except CommandError as error:
            raise ChannelError("利用できるチャンネルを取得できない") from error


def _is_explicitly_unsupported(error: CommandError) -> bool:
    stderr = error.stderr.lower()
    return "operation not supported" in stderr or "eopnotsupp" in stderr


class ChannelSetter:
    """モニタ IF のチャンネルを切り替え、読み戻して確かめる。

    route の確認はチャンネルごとには行わない。呼び出し側がサイクルごとに確認する（docs/design.md「安全装置」）。
    """

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def set_and_verify(self, interface: str, channel: Channel, width_mhz: int = 20, center_mhz: int | None = None) -> None:
        """20MHz 以外では、幅とまとまりの中心周波数も指定し、読み戻しで確かめる。"""
        command = ["iw", "dev", interface, "set", "freq", str(channel.frequency_mhz)]
        if width_mhz != 20:
            if center_mhz is None:
                raise ValueError("20MHz 以外では中心周波数が要る")
            command += [str(width_mhz), str(center_mhz)]
        try:
            self._runner.run(tuple(command))
            output = self._runner.run(("iw", "dev", interface, "info")).stdout
        except CommandError as error:
            raise ChannelError(
                "チャンネルを設定できない",
                unsupported=_is_explicitly_unsupported(error),
            ) from error
        match = _READBACK.search(output)
        if match is None or int(match[1]) != channel.frequency_mhz:
            raise ChannelError("設定したチャンネルを読み戻しで確認できない")
        if width_mhz != 20 and (
            match[2] is None or int(match[2]) != width_mhz or match[3] is None or int(match[3]) != center_mhz
        ):
            raise ChannelError("設定した幅を読み戻しで確認できない")
