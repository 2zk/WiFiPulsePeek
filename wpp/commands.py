"""外部コマンド（iw、ip など）の実行境界。

テストでは CommandRunner と同じ形の偽物に差し替え、実際のコマンドを起動しない。
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

DEFAULT_TIMEOUT_SECONDS = 10.0
STDERR_LIMIT = 8192


@dataclass(frozen=True)
class CommandResult:
    stdout: str
    stderr: str = ""


class CommandError(RuntimeError):
    """コマンドが失敗した。

    出力には MAC アドレスなどの識別子が含まれ得るため、メッセージには入れない。
    原因の判定に使えるよう、stderr は上限付きで属性に残す。
    """

    def __init__(
        self,
        argv: Sequence[str],
        message: str,
        *,
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(f"{message}: {_summary(argv)}")
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr = stderr[:STDERR_LIMIT]


class CommandNotFoundError(CommandError):
    """コマンドが存在しない（例: Mac には iw がない）。"""


class CommandTimeoutError(CommandError):
    """コマンドが時間内に終わらなかった。"""


class CommandRunner(Protocol):
    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> CommandResult: ...


class SubprocessRunner:
    """subprocess で実際にコマンドを実行する。shell は使わない。

    出力の解析を安定させるため、子プロセスは常に LC_ALL=C で起動する。
    """

    def __init__(
        self,
        *,
        default_timeout: float = DEFAULT_TIMEOUT_SECONDS,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._default_timeout = default_timeout
        self._environ = environ

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> CommandResult:
        if not argv:
            raise ValueError("実行するコマンドが空")
        deadline = self._default_timeout if timeout is None else timeout
        env = dict(os.environ if self._environ is None else self._environ)
        env["LC_ALL"] = "C"
        try:
            completed = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=deadline,
                check=False,
                env=env,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError as error:
            raise CommandNotFoundError(argv, "コマンドが見つからない") from error
        except PermissionError as error:
            raise CommandError(argv, "コマンドを実行する権限がない") from error
        except subprocess.TimeoutExpired as error:
            raise CommandTimeoutError(argv, "コマンドが時間内に終わらなかった") from error
        if completed.returncode != 0:
            raise CommandError(
                argv,
                "コマンドが失敗した",
                returncode=completed.returncode,
                stderr=completed.stderr,
            )
        return CommandResult(completed.stdout, completed.stderr[:STDERR_LIMIT])


def _summary(argv: Sequence[str]) -> str:
    # 先頭2語だけを示す（例: "iw dev"）。引数の値はメッセージに出さない。
    return " ".join(argv[:2])
