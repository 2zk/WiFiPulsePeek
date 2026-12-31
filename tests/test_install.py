"""install.sh と uninstall.sh の試験。

偽物のコマンド（systemctl、useradd、iw など）と一時ディレクトリの root（WPP_ROOT）で動かす。
このホストの user、unit、/opt、/etc には触れない。
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import wpp

REPO = Path(__file__).resolve().parent.parent

FAKES = {
    "id": 'echo "${FAKE_UID:-0}"\n',
    "uname": 'echo Linux\n',
    "chown": ':\n',
    "iw": 'printf "global\\ncountry %s: DFS-JP\\n\\nphy#0 (self-managed)\\ncountry JP: DFS-UNSET\\n" "${FAKE_COUNTRY:-JP}"\n',
    "ip": 'echo "default via 192.0.2.1 dev ${FAKE_ROUTE_DEV:-eth0} proto dhcp"\n',
    "nmcli": 'echo "${FAKE_NM_STATE:-10 (unmanaged)}"\n',
    # disable は unit を止める。is-active は FAKE_ACTIVE があるときだけ成功する
    "systemctl": '''echo "systemctl $*" >> "$FAKE_LOG"
case $1 in is-active) [ -n "${FAKE_ACTIVE:-}" ] ;; esac
''',
    "getent": 'grep -qx "$1 $2" "$FAKE_ACCOUNTS"\n',
    "groupadd": 'shift; echo "group $1" >> "$FAKE_ACCOUNTS"\n',
    "useradd": 'for n in "$@"; do :; done; echo "passwd $n" >> "$FAKE_ACCOUNTS"\n',
    "usermod": ':\n',
    "userdel": 'sed -i.bak "/^passwd $1\\$/d" "$FAKE_ACCOUNTS"\n',
    "groupdel": 'sed -i.bak "/^group $1\\$/d" "$FAKE_ACCOUNTS"\n',
    # 持ち主の指定（-o、-g）だけを読み飛ばして、本物の install に渡す
    "install": '''args=
while [ $# -gt 0 ]; do
    case $1 in -o|-g) shift 2 ;; *) args="$args '$1'"; shift ;; esac
done
eval "exec /usr/bin/install $args"
''',
}


class InstallTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "root"
        (self.root / "etc/systemd/system").mkdir(parents=True)
        (self.root / "opt").mkdir()
        (self.root / "var/lib").mkdir(parents=True)
        fake_bin = base / "bin"
        fake_bin.mkdir()
        for name, body in FAKES.items():
            path = fake_bin / name
            path.write_text("#!/bin/sh\n" + body)
            path.chmod(0o755)
        self.log = base / "calls.log"
        self.log.touch()
        self.accounts = base / "accounts"
        self.accounts.touch()
        self.app = self.root / "opt/wifipulsepeek"
        self.etc = self.root / "etc/wifipulsepeek"
        self.data = self.root / "var/lib/wifipulsepeek"
        self.units = self.root / "etc/systemd/system"
        self.env = {
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}", "WPP_ROOT": str(self.root),
            "WPP_PYTHON": sys.executable, "FAKE_LOG": str(self.log), "FAKE_ACCOUNTS": str(self.accounts),
            "LC_ALL": "C.UTF-8",
        }
        self.make_nic("wlan0", "1-2")

    def make_nic(self, name: str, usb_path: str) -> None:
        driver = self.root / "sys/bus/usb/drivers/rtw89_8852cu"
        driver.mkdir(parents=True, exist_ok=True)
        device = self.root / f"sys/devices/usb1/{usb_path}:1.0"
        device.mkdir(parents=True)
        (device / "driver").symlink_to(driver)
        net = self.root / "sys/class/net" / name
        net.mkdir(parents=True)
        (net / "type").write_text("1\n")
        (net / "device").symlink_to(device)

    def run_script(self, script: str, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(REPO / script), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=30)

    def install(self, **env: str) -> str:
        result = self.run_script("install.sh", **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout


class InstallTest(InstallTestCase):
    def test_check_changes_nothing(self) -> None:
        result = self.run_script("install.sh", "--check", FAKE_UID="1000")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("注意 0 件", result.stdout)
        self.assertFalse(self.app.exists() or self.etc.exists() or self.data.exists())
        self.assertEqual(self.accounts.read_text(), "")

    def test_install_puts_everything_without_starting(self) -> None:
        output = self.install()
        self.assertEqual(os.readlink(self.app / "current"), f"releases/{wpp.__version__}")
        self.assertTrue((self.app / "current/wpp/web/static/index.html").is_file())
        self.assertTrue((self.app / "current/LICENSE").is_file())
        self.assertEqual(list(self.app.rglob("__pycache__")), [])
        self.assertEqual((self.etc / "config.toml").read_text(), (REPO / "config/config.example.toml").read_text())
        self.assertEqual((self.etc / "config.toml").stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.data.stat().st_mode & 0o777, 0o770)
        self.assertEqual(sorted(p.name for p in self.units.iterdir()), ["wpp-sensor.service", "wpp-serve.service"])
        self.assertEqual(sorted(self.accounts.read_text().splitlines()),
                         ["group wpp-data", "group wpp-serve", "passwd wpp-sensor", "passwd wpp-serve"])
        calls = self.log.read_text()
        self.assertIn("systemctl daemon-reload", calls)
        for word in ("enable", "restart", " start"):
            self.assertNotIn(word, calls)
        self.assertIn("enable --now", output)  # 方法は表示する

    def test_installed_app_runs(self) -> None:
        self.install()
        result = subprocess.run([sys.executable, "-B", "-m", "wpp", "--help"], cwd=self.app / "current",
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_update_keeps_config_and_old_release(self) -> None:
        self.install()
        (self.etc / "config.toml").write_text('[radio]\nusb_path = "1-2"\n')
        output = self.install(WPP_RELEASE="abc123", FAKE_ACTIVE="1")
        self.assertEqual((self.etc / "config.toml").read_text(), '[radio]\nusb_path = "1-2"\n')
        self.assertEqual(os.readlink(self.app / "current"), "releases/abc123")
        self.assertEqual(sorted(p.name for p in (self.app / "releases").iterdir()), sorted([wpp.__version__, "abc123"]))
        self.assertLess(output.index("restart wpp-sensor"), output.index("restart wpp-serve"))  # DB を移すのは sensor

    def test_same_version_is_replaced(self) -> None:
        self.install()
        (self.app / "current/wpp/extra.py").write_text("")
        self.install()
        self.assertFalse((self.app / "current/wpp/extra.py").exists())
        self.assertEqual([p.name for p in (self.app / "releases").iterdir()], [wpp.__version__])

    def test_problems_that_stop(self) -> None:
        old = self.root / "old-python"
        old.write_text('#!/bin/sh\n[ "$1" = --version ] && echo "Python 3.10.0"\nexit 1\n')
        old.chmod(0o755)
        self.etc.mkdir()
        cases = [
            ({"WPP_PYTHON": str(old)}, None, "Python 3.12 以上"),
            ({"WPP_PYTHON": str(self.root / "none")}, None, "がない"),
            ({"FAKE_ROUTE_DEV": "wlan0"}, None, "default route"),
            ({"FAKE_UID": "1000"}, None, "root で実行"),
            ({"WPP_RELEASE": "../x"}, None, "版の名前"),
            ({}, '[radio]\ndriver = "a"\ntypo = 1\n', "設定が正しくない"),
        ]
        for env, config, reason in cases:
            with self.subTest(reason=reason):
                if config:
                    (self.etc / "config.toml").write_text(config)
                result = self.run_script("install.sh", **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stdout + result.stderr)
                self.assertFalse(self.app.exists())

    def test_problems_that_warn(self) -> None:
        cases = [
            ({"FAKE_COUNTRY": "00"}, "規制ドメインが JP になっていない"),
            ({"FAKE_NM_STATE": "30 (disconnected)"}, "NetworkManager"),
            ({"FAKE_NM_STATE": "100 (connected)"}, "NetworkManager"),
        ]
        for env, reason in cases:
            with self.subTest(reason=reason):
                result = self.run_script("install.sh", "--check", **env)
                self.assertEqual(result.returncode, 0)
                self.assertIn(reason, result.stdout)
                self.assertIn("注意 1 件", result.stdout)

    @unittest.skipIf(os.getuid() == 0, "root には権限の制限が効かない")
    def test_check_without_root_does_not_fall_back_to_example(self) -> None:
        self.install()
        self.etc.chmod(0o600)
        self.addCleanup(self.etc.chmod, 0o700)
        output = self.run_script("install.sh", "--check", FAKE_UID="1000").stdout
        self.assertIn("sudo を付けると調べる", output)
        self.assertNotIn("観測 NIC:", output)

    def test_nic_count_and_usb_path(self) -> None:
        self.make_nic("wlan1", "1-3")
        self.assertIn("2 個ある", self.run_script("install.sh", "--check").stdout)
        self.etc.mkdir()
        for path, expected in (("1-3", "観測 NIC: USB path 1-3"), ("1-4", "見つからない")):
            (self.etc / "config.toml").write_text(f'[radio]\nusb_path = "{path}"\n')
            output = self.run_script("install.sh", "--check").stdout
            self.assertIn(expected, output)
            self.assertNotIn("wlan1", output)  # IF 名は MAC アドレスを含むことがある


class UninstallTest(InstallTestCase):
    def test_keeps_data_without_purge(self) -> None:
        self.install()
        (self.data / "wpp.db").write_text("db")
        result = self.run_script("uninstall.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.app.exists())
        self.assertEqual(list(self.units.iterdir()), [])
        self.assertTrue((self.data / "wpp.db").exists() and (self.etc / "config.toml").exists())
        self.assertIn("passwd wpp-sensor", self.accounts.read_text())
        self.assertIn("systemctl disable --now wpp-sensor.service", self.log.read_text())

    def test_purge_removes_data_and_accounts(self) -> None:
        self.install()
        result = self.run_script("uninstall.sh", "--purge")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.etc.exists() or self.data.exists())
        self.assertEqual(self.accounts.read_text(), "")

    def test_restores_stock_driver(self) -> None:
        self.install()
        module = self.root / "sys/module/rtw89_core"
        module.mkdir(parents=True)
        (module / "taint").write_text("OE\n")
        self.assertIn("再起動すると標準に戻る", self.run_script("uninstall.sh").stdout)
        self.install()
        script = self.app / "rtw89/bin/restore-rtw89.sh"
        script.parent.mkdir(parents=True)
        script.write_text("exit 0\n")
        self.assertIn("標準の rtw89 に戻した", self.run_script("uninstall.sh").stdout)

    def test_requires_root(self) -> None:
        self.install()
        self.assertNotEqual(self.run_script("uninstall.sh", FAKE_UID="1000").returncode, 0)
        self.assertTrue(self.app.exists())


if __name__ == "__main__":
    unittest.main()
