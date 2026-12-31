"""規制ドメインの検証。読み取るだけで、変更はしない（iw reg set は実行しない）。"""

import re

from wpp.commands import CommandError, CommandRunner


class RegulatoryDomainError(RuntimeError):
    """規制ドメインが期待値と一致しない、または確認できない（停止の対象）。"""


_PHY = re.compile(r"^\s*phy#(?P<number>\d+)\b")
# 00 は国を設定していない状態（world）。起動の直後などの値で、JP とは一致しないものとして扱う。
_COUNTRY = re.compile(r"^\s*country\s+(?P<country>[A-Za-z]{2}|00):")


def expected_country(value: str) -> str:
    country = value.upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("国コードは2文字で指定する")
    return country


class RegulatoryDomainVerifier:
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def verify(self, phy: str, expected: str) -> None:
        """phy 固有の値があればそれを、なければ global の値を期待値と比べる。"""
        country = expected_country(expected)
        try:
            output = self._runner.run(("iw", "reg", "get")).stdout
        except CommandError as error:
            raise RegulatoryDomainError("規制ドメインを確認できない") from error
        observed = self._countries_by_scope(output)
        actual = observed.get(phy, observed.get("global"))
        if actual is None:
            raise RegulatoryDomainError("規制ドメインを確認できない")
        if actual != country:
            # 実際の国コードはメッセージに出さない
            raise RegulatoryDomainError("規制ドメインが期待値と一致しない")

    @staticmethod
    def _countries_by_scope(output: str) -> dict[str, str]:
        countries: dict[str, str] = {}
        scope = "global"
        for line in output.splitlines():
            phy_match = _PHY.match(line)
            if phy_match is not None:
                scope = "phy" + phy_match["number"]
                continue
            country_match = _COUNTRY.match(line)
            if country_match is None:
                continue
            country = country_match["country"].upper()
            previous = countries.get(scope)
            if previous is not None and previous != country:
                # 同じ範囲に異なる値があれば判断しない（fail-closed）
                raise RegulatoryDomainError("規制ドメインを確認できない")
            countries[scope] = country
        return countries
