import unittest

from tests.support import ScriptedRunner
from wpp.commands import CommandError, CommandResult
from wpp.radio.routes import RouteChangedError, RouteGuard, RouteSnapshotError

ROUTE = ("ip", "-j", "route", "show", "default")


class RouteGuardTest(unittest.TestCase):
    def test_reordered_entries_are_treated_as_same(self) -> None:
        runner = ScriptedRunner({ROUTE: [
            CommandResult('[{"dev":"enp1s0","metric":100},{"dev":"enp2s0","metric":200}]'),
            CommandResult('[{"metric":200,"dev":"enp2s0"},{"metric":100,"dev":"enp1s0"}]'),
        ]})
        guard = RouteGuard(runner)
        before = guard.snapshot()
        self.assertEqual(before.interfaces, ("enp1s0", "enp2s0"))
        self.assertEqual(len(before.entries), 2)
        guard.assert_unchanged(before)

    def test_detects_gateway_metric_and_table_changes_without_exposing_them(self) -> None:
        before = '[{"dev":"enp1s0","gateway":"192.0.2.1","metric":100,"table":"main"}]'
        variants = {
            "gateway": '[{"dev":"enp1s0","gateway":"192.0.2.254","metric":100,"table":"main"}]',
            "metric": '[{"dev":"enp1s0","gateway":"192.0.2.1","metric":200,"table":"main"}]',
            "table": '[{"dev":"enp1s0","gateway":"192.0.2.1","metric":100,"table":100}]',
            "interface": '[{"dev":"wlan0","gateway":"192.0.2.1","metric":100,"table":"main"}]',
        }
        for field, after in variants.items():
            with self.subTest(field=field):
                guard = RouteGuard(ScriptedRunner({ROUTE: [CommandResult(before), CommandResult(after)]}))
                with self.assertRaises(RouteChangedError) as caught:
                    guard.assert_unchanged(guard.snapshot())
                message = str(caught.exception)
                for sensitive in ("192.0.2.1", "192.0.2.254", "gateway", "enp1s0", "wlan0"):
                    self.assertNotIn(sensitive, message)

    def test_command_failure_is_sanitized(self) -> None:
        runner = ScriptedRunner({ROUTE: CommandError(ROUTE, "失敗", returncode=1, stderr="default via 192.0.2.1")})
        with self.assertRaises(RouteSnapshotError) as caught:
            RouteGuard(runner).snapshot()
        self.assertEqual(str(caught.exception), "管理用の default route を判定できない")

    def test_unusable_output_is_rejected_without_echoing_it(self) -> None:
        outputs = {
            "no device": '[{"gateway":"198.51.100.1"}]',
            "empty": "[]",
            "not a list": '{"dev":"enp1s0"}',
            "not json": "default via 198.51.100.1",
        }
        for label, output in outputs.items():
            with self.subTest(case=label):
                with self.assertRaises(RouteSnapshotError) as caught:
                    RouteGuard(ScriptedRunner({ROUTE: CommandResult(output)})).snapshot()
                self.assertNotIn("198.51.100.1", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
