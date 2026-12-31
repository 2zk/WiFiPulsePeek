import unittest

from tests.support import ScriptedRunner
from wpp.commands import CommandError, CommandResult
from wpp.radio.regulatory import RegulatoryDomainError, RegulatoryDomainVerifier, expected_country

REG_GET = ("iw", "reg", "get")


def verifier(output: str) -> RegulatoryDomainVerifier:
    return RegulatoryDomainVerifier(ScriptedRunner({REG_GET: CommandResult(output)}))


class RegulatoryDomainVerifierTest(unittest.TestCase):
    def test_global_country_matches(self) -> None:
        verifier("global\ncountry JP: DFS-JP\n\t(2402 - 2482 @ 40), (N/A, 20), (N/A)\n").verify("phy1", "jp")

    def test_phy_specific_country_takes_precedence(self) -> None:
        output = "global\ncountry 00: DFS-UNSET\n\nphy#1 (self-managed)\ncountry JP: DFS-JP\n"
        verifier(output).verify("phy1", "JP")

    def test_global_is_used_when_other_phy_has_its_own_value(self) -> None:
        output = "global\ncountry JP: DFS-JP\n\nphy#0 (self-managed)\ncountry US: DFS-FCC\n"
        verifier(output).verify("phy1", "JP")

    def test_mismatch_does_not_expose_country_codes(self) -> None:
        for output in ("global\ncountry 00: DFS-UNSET\n", "global\ncountry US: DFS-FCC\n"):
            with self.subTest(output=output):
                with self.assertRaises(RegulatoryDomainError) as caught:
                    verifier(output).verify("phy1", "JP")
                message = str(caught.exception)
                self.assertEqual(message, "規制ドメインが期待値と一致しない")
                for code in ("00", "US", "JP"):
                    self.assertNotIn(code, message)

    def test_ambiguous_values_fail_closed(self) -> None:
        outputs = (
            "global\ncountry JP: DFS-JP\ncountry US: DFS-FCC\n",
            "phy#1\ncountry JP: DFS-JP\ncountry US: DFS-FCC\n",
        )
        for output in outputs:
            with self.subTest(output=output), self.assertRaisesRegex(RegulatoryDomainError, "確認できない"):
                verifier(output).verify("phy1", "JP")

    def test_empty_output_and_failure_are_sanitized(self) -> None:
        secret = "SSID=private-network gateway=192.0.2.1"
        runners = (
            ScriptedRunner({REG_GET: CommandResult("")}),
            ScriptedRunner({REG_GET: CommandError(REG_GET, "失敗", returncode=1, stderr=secret)}),
        )
        for runner in runners:
            with self.subTest(runner=runner), self.assertRaises(RegulatoryDomainError) as caught:
                RegulatoryDomainVerifier(runner).verify("phy1", "JP")
            self.assertEqual(str(caught.exception), "規制ドメインを確認できない")

    def test_only_reads_and_never_sets(self) -> None:
        runner = ScriptedRunner({REG_GET: CommandResult("global\ncountry JP: DFS-JP\n")})
        RegulatoryDomainVerifier(runner).verify("phy1", "JP")
        self.assertEqual(runner.calls, [REG_GET])

    def test_invalid_expected_country_is_rejected_before_running_commands(self) -> None:
        runner = ScriptedRunner()
        with self.assertRaises(ValueError):
            RegulatoryDomainVerifier(runner).verify("phy1", "JPN")
        self.assertEqual(runner.calls, [])


class ExpectedCountryTest(unittest.TestCase):
    def test_normalizes_two_letter_code(self) -> None:
        self.assertEqual(expected_country("jp"), "JP")
        for invalid in ("", "J", "JPN", "J1", "日本"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                expected_country(invalid)


if __name__ == "__main__":
    unittest.main()
