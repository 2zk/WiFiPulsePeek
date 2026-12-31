import sys
import unittest

from wpp.commands import (
    STDERR_LIMIT,
    CommandError,
    CommandNotFoundError,
    CommandResult,
    CommandTimeoutError,
    SubprocessRunner,
)


def python(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


class SubprocessRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = SubprocessRunner()

    def test_returns_stdout_and_stderr(self) -> None:
        result = self.runner.run(python("import sys; print('out'); print('err', file=sys.stderr)"))
        self.assertEqual(result, CommandResult("out\n", "err\n"))

    def test_child_runs_with_c_locale(self) -> None:
        result = self.runner.run(python("import os; print(os.environ['LC_ALL'])"))
        self.assertEqual(result.stdout, "C\n")

    def test_c_locale_overrides_injected_environment(self) -> None:
        runner = SubprocessRunner(environ={"LC_ALL": "ja_JP.UTF-8", "WPP_TEST": "1"})
        result = runner.run(python("import os; print(os.environ['LC_ALL'], os.environ['WPP_TEST'])"))
        self.assertEqual(result.stdout, "C 1\n")

    def test_arguments_are_not_interpreted_by_a_shell(self) -> None:
        result = self.runner.run(python("import sys; print(sys.argv[1])", "a; echo injected $HOME"))
        self.assertEqual(result.stdout, "a; echo injected $HOME\n")

    def test_nonzero_exit_raises_without_exposing_output(self) -> None:
        argv = python("import sys; print('aa:bb:cc:dd:ee:ff'); print('detail', file=sys.stderr); sys.exit(3)")
        with self.assertRaises(CommandError) as caught:
            self.runner.run(argv)
        error = caught.exception
        self.assertEqual(error.returncode, 3)
        self.assertEqual(error.stderr, "detail\n")
        self.assertEqual(error.argv, tuple(argv))
        self.assertNotIn("aa:bb:cc:dd:ee:ff", str(error))
        self.assertNotIn("detail", str(error))

    def test_message_shows_only_first_two_words(self) -> None:
        argv = python("import sys; sys.exit(1)", "wlan-secret")
        with self.assertRaises(CommandError) as caught:
            self.runner.run(argv)
        self.assertNotIn("wlan-secret", str(caught.exception))

    def test_stderr_is_truncated(self) -> None:
        with self.assertRaises(CommandError) as caught:
            self.runner.run(python("import sys; sys.stderr.write('x' * 20000); sys.exit(1)"))
        self.assertEqual(len(caught.exception.stderr), STDERR_LIMIT)

    def test_missing_command_raises_not_found(self) -> None:
        with self.assertRaises(CommandNotFoundError) as caught:
            self.runner.run(["wpp-command-that-does-not-exist"])
        self.assertIsNone(caught.exception.returncode)

    def test_timeout_raises(self) -> None:
        with self.assertRaises(CommandTimeoutError):
            self.runner.run(python("import time; time.sleep(30)"), timeout=0.2)

    def test_default_timeout_is_used(self) -> None:
        runner = SubprocessRunner(default_timeout=0.2)
        with self.assertRaises(CommandTimeoutError):
            runner.run(python("import time; time.sleep(30)"))

    def test_empty_argv_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.runner.run([])

    def test_undecodable_output_is_replaced(self) -> None:
        result = self.runner.run(python("import sys; sys.stdout.buffer.write(b'ok\\xff\\n')"))
        self.assertEqual(result.stdout, "ok�\n")


if __name__ == "__main__":
    unittest.main()
