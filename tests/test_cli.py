import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from wpp import __version__
from wpp.cli import EXIT_FAILURE, EXIT_OK, EXIT_USAGE, SUBCOMMANDS, main

REPO_ROOT = Path(__file__).resolve().parents[1]


class CliTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(argv)
            except SystemExit as exit_:
                code = exit_.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_help_lists_all_subcommands(self) -> None:
        code, stdout, _ = self.run_main(["--help"])
        self.assertEqual(code, EXIT_OK)
        for name, subcommand in SUBCOMMANDS.items():
            with self.subTest(command=name):
                self.assertIn(name, stdout)
                self.assertIn(subcommand.help, stdout)

    def test_subcommands_are_the_planned_ones(self) -> None:
        self.assertEqual(set(SUBCOMMANDS), {"probe", "sensor", "serve", "replay"})

    def test_version(self) -> None:
        code, stdout, _ = self.run_main(["--version"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn(__version__, stdout)

    def test_missing_command_is_usage_error(self) -> None:
        code, _, stderr = self.run_main([])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("<command>", stderr)

    def test_unknown_command_is_usage_error(self) -> None:
        code, _, _ = self.run_main(["capture-once"])
        self.assertEqual(code, EXIT_USAGE)

    def test_module_entrypoint(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "wpp", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(completed.returncode, EXIT_OK, completed.stderr)
        for name in SUBCOMMANDS:
            self.assertIn(name, completed.stdout)

    def test_module_entrypoint_propagates_exit_code(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "wpp", "serve", "--config", str(REPO_ROOT / "no-such-config.toml")],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(completed.returncode, EXIT_FAILURE)


if __name__ == "__main__":
    unittest.main()
