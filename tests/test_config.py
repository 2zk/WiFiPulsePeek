import tempfile
import unittest
from pathlib import Path

from wpp.config import (
    Config,
    ConfigError,
    RadioConfig,
    SamplingConfig,
    ServeConfig,
    StorageConfig,
    load_config,
)
from wpp.radio.devices import DeviceSelector

EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "config.example.toml"


class LoadConfigTest(unittest.TestCase):
    def load(self, text: str) -> Config:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(text, encoding="utf-8")
            return load_config(path)

    def assert_error(self, text: str, pattern: str) -> None:
        with self.assertRaisesRegex(ConfigError, pattern):
            self.load(text)

    def test_example_file(self) -> None:
        self.assertEqual(load_config(EXAMPLE), Config(
            radio=RadioConfig(DeviceSelector(driver="rtw89_8852cu"), "JP"),
            sampling=SamplingConfig(1000, 500, 500, 80),
            storage=StorageConfig(Path("/var/lib/wifipulsepeek/wpp.db"), 30, 730),
            serve=ServeConfig("127.0.0.1", 8081),
        ))

    def test_defaults(self) -> None:
        config = self.load('[radio]\nusb_path = "2-1.4"\n')
        self.assertEqual(config.radio, RadioConfig(DeviceSelector(usb_path="2-1.4"), "JP"))
        self.assertEqual(config.sampling, SamplingConfig())
        self.assertEqual(config.sampling.width_mhz, 20)
        self.assertEqual(config.storage, StorageConfig())
        self.assertEqual(config.serve, ServeConfig())

    def test_values(self) -> None:
        config = self.load(
            '[radio]\ndriver = "rtw88_8821au"\nexpected_country = "jp"\n'
            '[sampling]\ndwell_ms_2g = 100\ndwell_ms_5g = 60000\n'
            '[storage]\npath = "/tmp/wpp/test.db"\nobservation_retention_days = 7\nrollup_retention_days = 7\n'
            '[serve]\nlisten = "[::1]:9000"\n'
        )
        self.assertEqual(config.radio.expected_country, "JP")
        self.assertEqual((config.sampling.dwell_ms_2g, config.sampling.dwell_ms_5g), (100, 60000))
        self.assertEqual(config.storage, StorageConfig(Path("/tmp/wpp/test.db"), 7, 7))
        self.assertEqual(config.serve, ServeConfig("::1", 9000))

    def test_radio_errors(self) -> None:
        for text, pattern in (
            ("", "radio: 必須"),
            ("[radio]\n", "どちらか1つ"),
            ('[radio]\ndriver = "a"\nusb_path = "1-2"\n', "どちらか1つ"),
            ('[radio]\ndriver = ""\n', r"radio\.driver: 空でない文字列"),
            ("[radio]\ndriver = 1\n", r"radio\.driver"),
            ('[radio]\nusb_path = "usb1"\n', r"radio\.usb_path"),
            ('[radio]\ndriver = "a"\nexpected_country = "JPN"\n', r"radio\.expected_country"),
            ('radio = "rtw89_8852cu"\n', r"radio: 表"),
        ):
            with self.subTest(text=text):
                self.assert_error(text, pattern)

    def test_unknown_keys(self) -> None:
        radio = '[radio]\ndriver = "a"\n'
        for text, pattern in (
            (radio + "[sensor]\nx = 1\n", "不明なキー: sensor"),
            ('[radio]\ndriver = "a"\nchannel = 6\n', r"radio: 不明なキー: channel"),
            (radio + "[sampling]\ndwell_ms_24g = 2000\n", r"sampling: 不明なキー: dwell_ms_24g"),
            (radio + '[storage]\nretention = "30d"\n', r"storage: 不明なキー"),
            (radio + '[serve]\nport = 8081\n', r"serve: 不明なキー: port"),
        ):
            with self.subTest(text=text):
                self.assert_error(text, pattern)

    def test_sampling_errors(self) -> None:
        radio = '[radio]\ndriver = "a"\n'
        for body, pattern in (
            ("dwell_ms_2g = 99", r"sampling\.dwell_ms_2g: 100〜60000"),
            ("dwell_ms_5g = 60001", r"sampling\.dwell_ms_5g"),
            ('dwell_ms_6g = "1500"', r"sampling\.dwell_ms_6g"),
            ("dwell_ms_2g = 2000.0", r"sampling\.dwell_ms_2g"),
            ("dwell_ms_2g = true", r"sampling\.dwell_ms_2g"),
            ("width_mhz = 40", r"sampling\.width_mhz: 20 か 80"),
            ("width_mhz = 160", r"sampling\.width_mhz"),
        ):
            with self.subTest(body=body):
                self.assert_error(radio + "[sampling]\n" + body + "\n", pattern)

    def test_storage_errors(self) -> None:
        radio = '[radio]\ndriver = "a"\n'
        for body, pattern in (
            ('path = "wpp.db"', r"storage\.path: DB ファイルの絶対パス"),
            ('path = "/var/lib/wifipulsepeek/"', r"storage\.path"),
            ("observation_retention_days = 0", r"storage\.observation_retention_days: 1〜3650"),
            ("rollup_retention_days = 3651", r"storage\.rollup_retention_days: 1〜3650"),
            ("observation_retention_days = 30\nrollup_retention_days = 29", r"observation_retention_days 以上"),
        ):
            with self.subTest(body=body):
                self.assert_error(radio + "[storage]\n" + body + "\n", pattern)

    def test_serve_errors(self) -> None:
        radio = '[radio]\ndriver = "a"\n'
        for listen, pattern in (
            ("0.0.0.0:8081", "loopback"),
            ("192.0.2.10:8081", "loopback"),
            ("[2001:db8::1]:8081", "loopback"),
            ("localhost:8081", "IP アドレス"),
            ("127.0.0.1", "アドレス:ポート"),
            ("::1:8081", "アドレス:ポート"),
            ("127.0.0.1:0", "1〜65535"),
            ("127.0.0.1:70000", "1〜65535"),
        ):
            with self.subTest(listen=listen):
                self.assert_error(radio + f'[serve]\nlisten = "{listen}"\n', pattern)

    def test_file_errors(self) -> None:
        with self.assertRaisesRegex(ConfigError, "読めない"):
            load_config(Path("/nonexistent/wifipulsepeek/config.toml"))
        self.assert_error("[radio\n", "書式が正しくない")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_bytes(b"\xff\xfe")
            with self.assertRaisesRegex(ConfigError, "読めない"):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
