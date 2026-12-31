import unittest

from tests.support import ScriptedRunner
from wpp.commands import CommandError, CommandResult


class ScriptedRunnerTest(unittest.TestCase):
    def test_returns_response_and_records_calls(self) -> None:
        runner = ScriptedRunner({("iw", "dev"): CommandResult("output")})
        self.assertEqual(runner.run(["iw", "dev"]).stdout, "output")
        self.assertEqual(runner.calls, [("iw", "dev")])

    def test_list_responses_are_returned_in_order(self) -> None:
        error = CommandError(["iw", "dev"], "失敗", returncode=1)
        runner = ScriptedRunner({("iw", "dev"): [CommandResult("first"), error]})
        self.assertEqual(runner.run(["iw", "dev"]).stdout, "first")
        with self.assertRaises(CommandError):
            runner.run(["iw", "dev"])
        with self.assertRaises(AssertionError):
            runner.run(["iw", "dev"])

    def test_does_not_mutate_caller_list(self) -> None:
        responses = [CommandResult("first")]
        runner = ScriptedRunner({("ip", "route"): responses})
        runner.run(["ip", "route"])
        self.assertEqual(len(responses), 1)

    def test_unexpected_command_fails_the_test(self) -> None:
        runner = ScriptedRunner()
        with self.assertRaises(AssertionError):
            runner.run(["iw", "reg", "set", "JP"])
        self.assertEqual(runner.calls, [("iw", "reg", "set", "JP")])


if __name__ == "__main__":
    unittest.main()
