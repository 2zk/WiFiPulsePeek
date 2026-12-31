"""改修版の rtw89 を起動時に入れ替えるスクリプトの試験。

drivers/scripts の sh を、偽物のコマンド（rmmod、insmod、modprobe、modinfo など）と偽物の sysfs で動かす。
カーネルにも NIC にも触れない。sh、awk、sed、sha256sum などはホストのものを使う。
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import wpp

SCRIPTS = Path(__file__).resolve().parent.parent / "drivers" / "scripts"
DRIVER_UNITS = SCRIPTS.parent / "systemd"
KVER = "7.0.0-48-generic"
MODULES = ("rtw89_core", "rtw89_8852c", "rtw89_usb", "rtw89_8852cu")
BOOT_ID = "11111111-2222-3333-4444-555555555555"
# 待ちの上限（既定は 30 回と 120 回）。偽物の sleep は待たないが、偽物の ip を回数だけ起動するので短くする。
# ROUTE は test_waits_for_default_route_after_boot の FAKE_ROUTE_AFTER（5）より長くする
STOCK_WAIT = "3"
ROUTE_WAIT = "10"

# 偽物のコマンド。呼び出しを $FAKE_LOG に残し、モジュールの読み込みは $WPP_SYSFS/module/ の中で真似る
FAKES = {
    "id": 'echo 0\n',
    "uname": 'echo "$FAKE_KVER"\n',
    "sysctl": 'echo "${FAKE_PANIC:-10}"\n',
    "sleep": ':\n',
    "sync": ':\n',
    "systemctl": 'echo "systemctl $*" >> "$FAKE_LOG"\nexit "${FAKE_SYSTEMCTL_RC:-0}"\n',
    # FAKE_ROUTE_AFTER 回目の呼び出しまでは default route がない（起動直後を真似る）
    "ip": '''n=$(cat "$FAKE_LOG.ip" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$FAKE_LOG.ip"
[ "$n" -gt "${FAKE_ROUTE_AFTER:-0}" ] || exit 0
# FAKE_ROUTE_LINE があればその行だけを返す（multipath など）。
# FAKE_ROUTE_CHANGE_AFTER 回目より後は FAKE_ROUTE_DEVS_LATER に変わる（入れ替えの途中で有線が落ちた、など）
if [ -n "${FAKE_ROUTE_LINE:-}" ]; then echo "$FAKE_ROUTE_LINE"; exit 0; fi
devs=${FAKE_ROUTE_DEVS:-enp1s0}
if [ -n "${FAKE_ROUTE_CHANGE_AFTER:-}" ] && [ "$n" -gt "$FAKE_ROUTE_CHANGE_AFTER" ]; then devs=$FAKE_ROUTE_DEVS_LATER; fi
for dev in $devs; do echo "default via 192.0.2.1 dev $dev proto dhcp"; done
''',
    "modinfo": '''if [ "$1" = -k ]; then shift 2; fi
field=$2; target=$3
case $target in
    *.ko) awk -v f="$field" '$1 == f { $1 = ""; sub(/^ /, ""); print }' "$target" ;;
    *) if [ "$field" = vermagic ]; then echo "$FAKE_KVER SMP preempt"; else echo STOCKSRC; fi ;;
esac
''',
    "rmmod": '''echo "rmmod $1" >> "$FAKE_LOG"
rm -rf "$WPP_SYSFS/module/$1"
''',
    "insmod": '''name=$(basename "$1" .ko)
echo "insmod $name" >> "$FAKE_LOG"
if [ "$name" = "${FAKE_INSMOD_FAIL:-}" ]; then echo "insmod: File exists" >&2; exit 1; fi
mkdir -p "$WPP_SYSFS/module/$name"
echo OE > "$WPP_SYSFS/module/$name/taint"
echo BUILT > "$WPP_SYSFS/module/$name/srcversion"
''',
    "modprobe": '''echo "modprobe $1" >> "$FAKE_LOG"
for m in rtw89_core rtw89_8852c rtw89_usb rtw89_8852cu; do
    mkdir -p "$WPP_SYSFS/module/$m"; : > "$WPP_SYSFS/module/$m/taint"; echo STOCKSRC > "$WPP_SYSFS/module/$m/srcversion"
done
''',
}


class DriverScriptTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in FAKES.items():
            path = self.bin / name
            path.write_text("#!/bin/sh\n" + body)
            path.chmod(0o755)
        self.sysfs = self.root / "sys"
        self.base = self.root / "opt" / "rtw89"
        self.state = self.root / "var" / "wpp-rtw89"
        self.log = self.root / "calls.log"
        self.log.touch()
        self.boot_id = self.root / "boot_id"
        self.boot_id.write_text(BOOT_ID + "\n")
        (self.root / "lib-modules" / KVER).mkdir(parents=True)
        (self.root / "units").mkdir()
        self.make_nic()
        self.make_netdev("enp1s0", "r8169", "pci0000:00/0000:00:1f.6")
        self.load_stock()
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(self.log), "FAKE_KVER": KVER, "WPP_SYSFS": str(self.sysfs),
            "WPP_RTW89_BASE": str(self.base), "WPP_RTW89_STATE": str(self.state),
            "WPP_BOOT_ID_FILE": str(self.boot_id), "WPP_MODULES_ROOT": str(self.root / "lib-modules"),
            "WPP_UNIT_DIR": str(self.root / "units"), "WPP_STOCK_WAIT_S": STOCK_WAIT, "WPP_ROUTE_WAIT_S": ROUTE_WAIT,
            "WPP_RTW89_ENV": str(self.root / "etc" / "rtw89.env"),
            "LC_ALL": "C.UTF-8", "SUDO_UID": str(os.getuid()),
        }

    def make_nic(self, *, monitor: bool = False) -> None:
        driver = self.sysfs / "bus" / "usb" / "drivers" / "rtw89_8852cu"
        driver.mkdir(parents=True, exist_ok=True)
        device = self.sysfs / "devices" / "usb1" / "1-2:1.0"
        device.mkdir(parents=True, exist_ok=True)
        if not (device / "driver").exists():
            (device / "driver").symlink_to(driver)
        net = self.sysfs / "class" / "net" / ("wppmon0" if monitor else "wlan0")
        net.mkdir(parents=True, exist_ok=True)
        (net / "type").write_text("803\n" if monitor else "1\n")
        (net / "operstate").write_text("unknown\n" if monitor else "down\n")
        if not (net / "device").exists():
            (net / "device").symlink_to(device)

    def make_netdev(self, name: str, driver: str, device_path: str) -> None:
        """管理用などの netdev を偽物の sysfs に作る（driver へのリンクだけ）。"""
        drv = self.sysfs / "bus" / "fake" / "drivers" / driver
        drv.mkdir(parents=True, exist_ok=True)
        device = self.sysfs / "devices" / device_path
        device.mkdir(parents=True, exist_ok=True)
        (device / "driver").symlink_to(drv)
        net = self.sysfs / "class" / "net" / name
        net.mkdir(parents=True)
        (net / "device").symlink_to(device)

    def load_stock(self) -> None:
        for m in MODULES:
            (self.sysfs / "module" / m).mkdir(parents=True, exist_ok=True)
            (self.sysfs / "module" / m / "taint").write_text("\n")

    def make_build(self, name: str = "wpp-rtw89-build") -> Path:
        build = self.root / name
        build.mkdir()
        for m in MODULES:
            (build / f"{m}.ko").write_text(f"vermagic {KVER} SMP preempt\nsrcversion SRC_{m}\n")
        return build

    def run_script(self, script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(SCRIPTS / script), *args], env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=30)

    def run_install(self) -> Path:
        """install-rtw89.sh を本物のまま動かす。"""
        result = self.run_script("install-rtw89.sh", str(self.make_build()), "abc1234")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.log.write_text("")
        return self.base / KVER

    def install(self) -> Path:
        """install 済みの状態にする。本物の install を1回だけ動かした木を写す（1回 0.1 秒あまりかかるため）。"""
        self.copy_from(_template("installed"), "opt", "units", "etc")
        return self.base / KVER

    def copy_from(self, root: Path, *parts: str) -> None:
        for part in parts:
            shutil.copytree(root / part, self.root / part, dirs_exist_ok=True)

    def write_env(self, text: str) -> None:
        env_file = self.root / "etc" / "rtw89.env"
        env_file.parent.mkdir(exist_ok=True)
        env_file.write_text(text)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def taints(self) -> set[str]:
        return {(self.sysfs / "module" / m / "taint").read_text().strip() for m in MODULES}


_TEMPLATES: dict[str, Path] = {}


def _template(kind: str) -> Path:
    """本物のスクリプトで install（kind が loaded なら load も）を1回だけ行った木の root。試験はこれを写して使う。"""
    if kind not in _TEMPLATES:
        case = DriverScriptTestCase("run_script")
        case.setUp()
        unittest.addModuleCleanup(case.doCleanups)
        case.run_install()
        if kind == "loaded":
            result = case.run_script("boot-rtw89.sh", "load")
            if result.returncode != 0:
                raise RuntimeError(result.stderr + result.stdout)
            case.log.write_text("")
        _TEMPLATES[kind] = case.root
    return _TEMPLATES[kind]


class InstallTest(DriverScriptTestCase):
    def test_install_writes_manifest_scripts_and_units(self) -> None:
        dest = self.run_install()
        manifest = (dest / "manifest").read_text().splitlines()
        self.assertEqual(manifest[:2], [f"kernel {KVER}", "source abc1234"])
        modules = [line.split() for line in manifest if line.startswith("module ")]
        self.assertEqual([m[1] for m in modules], list(MODULES))
        self.assertEqual(modules[0][2], "SRC_rtw89_core")
        self.assertEqual(len(modules[0][3]), 64)  # sha256
        for f in ("boot-rtw89.sh", "restore-rtw89.sh", "rtw89-common.sh"):
            self.assertTrue((self.base / "bin" / f).is_file())
        for unit in ("wpp-rtw89.service", "wpp-rtw89-confirm.service", "wpp-rtw89-confirm.timer"):
            self.assertEqual((self.root / "units" / unit).read_text(), (DRIVER_UNITS / unit).read_text())
        self.assertNotIn("enable", self.log.read_text())  # 有効にはしない

    def test_install_rejects_bad_source_and_other_kernel(self) -> None:
        build = self.make_build()
        self.assertNotEqual(self.run_script("install-rtw89.sh", str(build), "bad version").returncode, 0)
        other = self.make_build("wpp-rtw89-other")
        for m in MODULES:
            (other / f"{m}.ko").write_text("vermagic 6.0.0-1-generic SMP\nsrcversion X\n")
        result = self.run_script("install-rtw89.sh", str(other), "abc1234")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.base.exists())

    def test_install_writes_management_driver_from_default_route(self) -> None:
        self.run_install()
        self.assertIn('MGMT_DRIVERS="r8169"\n', (self.root / "etc" / "rtw89.env").read_text())

    def test_install_keeps_existing_management_drivers(self) -> None:
        self.write_env("MGMT_DRIVERS=r8169 iwlwifi\n")
        self.run_install()
        self.assertEqual((self.root / "etc" / "rtw89.env").read_text(), "MGMT_DRIVERS=r8169 iwlwifi\n")

    def test_install_stops_when_management_driver_is_unclear(self) -> None:
        (self.sysfs / "class" / "net" / "tailscale0").mkdir()
        build = str(self.make_build())
        for env in ({"FAKE_ROUTE_DEVS": "wlan0"}, {"FAKE_ROUTE_DEVS": "tailscale0"}, {"FAKE_ROUTE_AFTER": "100000"}):
            with self.subTest(env=env):
                result = self.run_script("install-rtw89.sh", build, "abc1234", env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.base.exists())
                self.assertFalse((self.root / "etc" / "rtw89.env").exists())

    @unittest.skipIf(os.getuid() == 0, "root が作ったものは受け付ける")
    def test_install_rejects_build_owned_by_another_user(self) -> None:
        result = self.run_script("install-rtw89.sh", str(self.make_build()), env={"SUDO_UID": str(os.getuid() + 1)})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("持ち主", result.stderr)
        self.assertFalse(self.base.exists())

    def test_driver_name_with_hyphen(self) -> None:
        self.make_netdev("eno2", "intel-eth-pci", "pci0000:00/0000:00:1e.4")
        for _ in range(2):  # 2 回目は、1 回目に書いたファイルを読む
            result = self.run_script("install-rtw89.sh", str(self.root / "wpp-rtw89-build")
                                     if (self.root / "wpp-rtw89-build").exists() else str(self.make_build()),
                                     env={"FAKE_ROUTE_DEVS": "eno2"})
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_source_defaults_to_wpp_version(self) -> None:
        result = self.run_script("install-rtw89.sh", str(self.make_build()))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn(f"source {wpp.__version__}", (self.base / KVER / "manifest").read_text().splitlines())


class BuildTest(DriverScriptTestCase):
    def test_other_kernel_is_rejected_before_build(self) -> None:
        build = self.root / "wpp-rtw89-x"
        for kver in ("6.8.0-48-generic", "7.0.0-49-generic", "7.0.0-480-generic", "7.0.0-5-generic", "7.0.0-57-generic"):
            with self.subTest(kver=kver):
                result = self.run_script("build-rtw89.sh", str(build), env={"KVER": kver})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("版が違う", result.stderr)
                self.assertFalse(build.exists())

    def test_matching_kernel_passes_the_version_check(self) -> None:
        # 版の確認を通り、次のヘッダの確認で止まる（この名前のカーネルはない）
        for kver in ("7.0.0-48-none", "7.0.0-56-none"):
            with self.subTest(kver=kver):
                result = self.run_script("build-rtw89.sh", str(self.root / "wpp-rtw89-x"), env={"KVER": kver})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("版が違", result.stderr)
                self.assertIn("ヘッダがありません", result.stderr)


class BootLoadTest(DriverScriptTestCase):
    def test_no_build_for_this_kernel_keeps_stock(self) -> None:
        result = self.run_script("boot-rtw89.sh", "load")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("標準の rtw89 のまま", result.stdout)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "attempt").exists())

    def test_load_swaps_and_leaves_attempt_mark(self) -> None:
        self.install()
        result = self.run_script("boot-rtw89.sh", "load")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        swaps = [c for c in self.calls() if not c.startswith("systemctl")]
        self.assertEqual(swaps, [f"rmmod {m}" for m in reversed(MODULES)] + [f"insmod {m}" for m in MODULES])
        self.assertNotIn("警告", result.stdout)
        self.assertEqual(self.taints(), {"OE"})
        attempt = (self.state / "attempt").read_text()
        self.assertIn(f"boot_id={BOOT_ID}", attempt)
        self.assertIn(f"kernel={KVER}", attempt)

    def test_confirm_timer_is_restarted_after_swap(self) -> None:
        # 起動から時間がたってから入れ替えても、そこから 10 分後に印が消えるように、タイマーを起動し直す
        self.install()
        result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_SYSTEMCTL_RC": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1], "systemctl --no-block restart wpp-rtw89-confirm.timer")
        self.assertIn("wpp-rtw89-confirm.timer を起動できない", result.stdout)

    def test_leftover_attempt_keeps_stock(self) -> None:
        # 前回の起動で入れ替えの途中か直後に止まった: 入れ替えずに失敗として残す
        self.install()
        self.state.mkdir(parents=True)
        (self.state / "attempt").write_text("boot_id=old\n")
        result = self.run_script("boot-rtw89.sh", "load")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.taints(), {""})
        self.assertTrue((self.state / "attempt").exists())

    def test_tampered_module_is_not_loaded(self) -> None:
        dest = self.install()
        (dest / "rtw89_usb.ko").write_text("vermagic 7.0.0-48-generic SMP preempt\nsrcversion OTHER\n")
        result = self.run_script("boot-rtw89.sh", "load")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "attempt").exists())

    def test_insmod_failure_restores_stock_and_clears_mark(self) -> None:
        self.install()
        result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_INSMOD_FAIL": "rtw89_usb"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("modprobe rtw89_8852cu", self.calls())
        self.assertEqual(self.taints(), {""})
        self.assertFalse((self.state / "attempt").exists())  # panic ではないので、次の起動でまた試す

    def test_waits_for_default_route_after_boot(self) -> None:
        # 起動時は、管理用の IF のリンクが上がる前に unit が動くことがある。事前確認で止まらず、待つ
        self.install()
        result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_ROUTE_AFTER": "5"})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.taints(), {"OE"})

    def test_no_default_route_stops_before_the_mark(self) -> None:
        self.install()
        result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_ROUTE_AFTER": "100000"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c.startswith(("rmmod", "insmod")) for c in self.calls()))
        self.assertFalse((self.state / "attempt").exists())

    def test_preconditions_stop_before_the_mark(self) -> None:
        self.install()
        cases = [
            ({"FAKE_PANIC": "0"}, None),
            ({"FAKE_ROUTE_DEVS": "wlan0"}, None),
            ({"FAKE_ROUTE_DEVS": "enp1s0 wlan0"}, None),
            ({"FAKE_ROUTE_DEVS": "tailscale0"}, None),
            ({}, "monitor"),
        ]
        for env, nic in cases:
            with self.subTest(env=env, nic=nic):
                if nic == "monitor":
                    self.make_nic(monitor=True)
                result = self.run_script("boot-rtw89.sh", "load", env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(c.startswith(("rmmod", "insmod")) for c in self.calls()))
                self.assertFalse((self.state / "attempt").exists())

    def make_two_routes(self) -> None:
        # 管理経路が 2 つあるホスト: 有線の USB NIC（IF 名は実機では MAC アドレスを含む）と予備の内蔵 Wi-Fi
        self.make_netdev("enx0", "ax88179_178a", "pci0000:00/0000:00:14.0/usb2/2-1/2-1:1.0")
        self.make_netdev("wlp0s20f3", "iwlwifi", "pci0000:00/0000:00:14.3")

    def assert_stopped(self, result: subprocess.CompletedProcess, reason: str) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)
        self.assertFalse(any(c.startswith(("rmmod", "insmod")) for c in self.calls()))
        self.assertFalse((self.state / "attempt").exists())

    def test_undecided_management_driver_stops(self) -> None:
        self.install()
        (self.root / "etc" / "rtw89.env").unlink()
        self.assert_stopped(self.run_script("boot-rtw89.sh", "load"), "管理経路の driver が決まっていない")

    def test_management_drivers_from_host_file(self) -> None:
        self.install()
        self.make_two_routes()
        self.write_env('# 管理経路の driver\nMGMT_DRIVERS="ax88179_178a iwlwifi"\n')
        for devs in ("enx0 wlp0s20f3", "wlp0s20f3"):  # 予備の Wi-Fi だけでもよい
            with self.subTest(devs=devs):
                self.load_stock()
                (self.root / "calls.log.ip").unlink(missing_ok=True)
                result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_ROUTE_DEVS": devs})
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(self.taints(), {"OE"})
                self.assertIn(f"default route: driver {devs.replace('enx0', 'ax88179_178a').replace('wlp0s20f3', 'iwlwifi')}",
                              result.stdout)
                self.assertNotIn("警告: default route", result.stdout)
                self.assertNotIn("enx0", result.stdout + result.stderr)
                (self.state / "attempt").unlink()

    def test_host_file_formats(self) -> None:
        self.install()
        self.make_two_routes()
        accepted = ["MGMT_DRIVERS='ax88179_178a iwlwifi'\n", 'MGMT_DRIVERS="iwlwifi ax88179_178a"\r\n',
                    "MGMT_DRIVERS=r8169\nMGMT_DRIVERS=ax88179_178a iwlwifi\n"]  # 最後の行が効く
        for text in accepted:
            with self.subTest(text=text):
                self.write_env(text)
                self.load_stock()
                result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_ROUTE_DEVS": "enx0 wlp0s20f3"})
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("default route: driver ax88179_178a iwlwifi", result.stdout)
                (self.state / "attempt").unlink()
        rejected = {
            'MGMT_DRIVERS="ax88179_178a iwlwifi" # r8169 - 予備\n': "使えない文字",
            "MGMT_DRIVERS=\n": "MGMT_DRIVERS=",
            "# 何も書いていない\n": "MGMT_DRIVERS=",
            'export MGMT_DRIVERS="iwlwifi"\n': "MGMT_DRIVERS=",
            'MGMT_DRIVERS="iwlwifi -"\n': "使えない文字",
        }
        for text, reason in rejected.items():
            with self.subTest(text=text):
                self.write_env(text)
                self.log.write_text("")
                result = self.run_script("boot-rtw89.sh", "load", env={"FAKE_ROUTE_DEVS": "enx0 wlp0s20f3"})
                self.assert_stopped(result, reason)

    def test_environment_overrides_host_file(self) -> None:
        self.install()
        self.write_env("MGMT_DRIVERS=iwlwifi\n")
        result = self.run_script("boot-rtw89.sh", "load", env={"MGMT_DRIVERS": "r8169"})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_route_checks_stop_without_interface_names(self) -> None:
        self.install()
        self.make_two_routes()
        self.make_netdev("eno1", "e1000e", "pci0000:00/0000:00:1f.6x")
        (self.sysfs / "class" / "net" / "tailscale0").mkdir()  # driver のない仮想の IF
        self.make_netdev("wlx1", "rtw88_8821au", "usb1/1-3:1.0")
        cases = [
            ({"FAKE_ROUTE_DEVS": "enx0"}, "MGMT_DRIVERS=iwlwifi\n", "管理用でない IF（driver ax88179_178a）"),
            ({"FAKE_ROUTE_DEVS": "enp1s0"}, "MGMT_DRIVERS=iwlwifi\n", "管理用でない IF（driver r8169）"),
            ({"FAKE_ROUTE_DEVS": "enp1s0", "MGMT_DRIVERS": "r8169x"}, None, "管理用でない IF（driver r8169）"),
            ({"FAKE_ROUTE_DEVS": "enp1s0 eno1"}, None, "管理用でない IF（driver e1000e）"),
            ({"FAKE_ROUTE_DEVS": "wlan0", "MGMT_DRIVERS": "r8169 rtw89_8852cu"}, None, "観測 NIC の IF（driver rtw89_8852cu）"),
            ({"FAKE_ROUTE_DEVS": "wlx1", "MGMT_DRIVERS": "r8169 rtw88_8821au"}, None, "観測 NIC の IF（driver rtw88_8821au）"),
            ({"FAKE_ROUTE_DEVS": "tailscale0"}, None, "driver のない IF"),
            ({"FAKE_ROUTE_LINE": "default proto static metric 100 nexthop via 192.0.2.1 dev wlan0 weight 1 "
                                 "nexthop via 192.0.2.2 dev enp1s0 weight 1"}, None, "観測 NIC の IF"),
        ]
        for env, env_text, reason in cases:
            with self.subTest(env=env, env_text=env_text):
                self.write_env(env_text or "MGMT_DRIVERS=r8169\n")
                self.log.write_text("")
                result = self.run_script("boot-rtw89.sh", "load", env=env)
                self.assert_stopped(result, reason)
                for name in ("enx0", "eno1", "wlx1", "tailscale0", "wlan0", "enp1s0"):
                    self.assertNotIn(name, result.stdout + result.stderr)

    def test_warns_when_route_changes_during_swap(self) -> None:
        # 入れ替えの拍子に有線が落ち、予備の Wi-Fi だけになった。管理経路は残るので止めずに警告する
        self.install()
        self.make_two_routes()
        self.write_env('MGMT_DRIVERS="ax88179_178a iwlwifi"\n')
        result = self.run_script("boot-rtw89.sh", "load", env={
            "FAKE_ROUTE_DEVS": "enx0 wlp0s20f3", "FAKE_ROUTE_CHANGE_AFTER": "2", "FAKE_ROUTE_DEVS_LATER": "wlp0s20f3"})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("警告: default route の driver が入れ替えの前（ax88179_178a iwlwifi）と違う（iwlwifi）",
                      result.stdout)

    def test_no_nic_does_nothing(self) -> None:
        self.install()
        shutil.rmtree(self.sysfs / "module")
        result = self.run_script("boot-rtw89.sh", "load")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "attempt").exists())


class BootConfirmTest(DriverScriptTestCase):
    def setUp(self) -> None:
        super().setUp()
        # install して load した直後の状態（試行中の印あり、改修版を読み込み済み）を写す
        root = _template("loaded")
        self.copy_from(root, "opt", "units", "etc", "var")
        shutil.rmtree(self.sysfs / "module")
        shutil.copytree(root / "sys" / "module", self.sysfs / "module")

    def test_confirm_clears_mark_while_modified_is_loaded(self) -> None:
        result = self.run_script("boot-rtw89.sh", "confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.state / "attempt").exists())
        # 次の起動でもまた入れ替える
        self.load_stock()
        self.assertEqual(self.run_script("boot-rtw89.sh", "load").returncode, 0)

    def test_confirm_keeps_mark_if_stock_is_loaded(self) -> None:
        self.load_stock()
        self.assertNotEqual(self.run_script("boot-rtw89.sh", "confirm").returncode, 0)
        self.assertTrue((self.state / "attempt").exists())

    def test_confirm_keeps_mark_from_previous_boot(self) -> None:
        self.boot_id.write_text("99999999-0000-0000-0000-000000000000\n")
        self.assertEqual(self.run_script("boot-rtw89.sh", "confirm").returncode, 0)
        self.assertTrue((self.state / "attempt").exists())

    def test_status_and_clear(self) -> None:
        status = self.run_script("boot-rtw89.sh", "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("source abc1234", status.stdout)
        self.assertIn(f"boot_id={BOOT_ID}", status.stdout)
        self.assertEqual(self.run_script("boot-rtw89.sh", "clear").returncode, 0)
        self.assertFalse((self.state / "attempt").exists())


class ScriptStyleTest(unittest.TestCase):
    def test_default_waits_are_unchanged(self) -> None:
        # 試験では待ちの上限を環境変数で短くするので、本番が使う既定の値はここで確かめる
        script = (SCRIPTS / "boot-rtw89.sh").read_text()
        self.assertIn("STOCK_WAIT_S=${WPP_STOCK_WAIT_S:-30}", script)
        self.assertIn("ROUTE_WAIT_S=${WPP_ROUTE_WAIT_S:-120}", script)

    def test_variables_before_non_ascii_use_braces(self) -> None:
        # 「$x（」のように全角文字が続くと、シェルと locale によっては変数名の一部と読まれる（bash で unbound になった）
        root = SCRIPTS.parent.parent
        for path in [*SCRIPTS.glob("*.sh"), *(root / "scripts").glob("*.sh"), *root.glob("*.sh")]:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                with self.subTest(path=path.name, line=number):
                    self.assertIsNone(re.search(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", line), line)


class UnitFileTest(unittest.TestCase):
    def test_units_point_to_installed_scripts_and_do_not_require_sensor(self) -> None:
        service = (DRIVER_UNITS / "wpp-rtw89.service").read_text()
        self.assertIn("ExecStart=/bin/sh /opt/wifipulsepeek/rtw89/bin/boot-rtw89.sh load", service)
        self.assertIn("Before=wpp-sensor.service", service)
        self.assertNotIn("Requires=", service)
        timer = (DRIVER_UNITS / "wpp-rtw89-confirm.timer").read_text()
        self.assertIn("OnActiveSec=10min", timer)
        confirm = (DRIVER_UNITS / "wpp-rtw89-confirm.service").read_text()
        self.assertIn("boot-rtw89.sh confirm", confirm)


if __name__ == "__main__":
    unittest.main()
