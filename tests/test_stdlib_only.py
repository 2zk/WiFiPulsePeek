"""wpp パッケージが標準ライブラリだけを使っていることを確かめる。"""

import ast
import sys
import unittest
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "wpp"


def imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


class StdlibOnlyTest(unittest.TestCase):
    def test_package_imports_only_stdlib_or_itself(self) -> None:
        allowed = set(sys.stdlib_module_names) | {"wpp"}
        files = sorted(PACKAGE_DIR.rglob("*.py"))
        self.assertTrue(files)
        for path in files:
            for module in imported_modules(path):
                with self.subTest(file=str(path.relative_to(PACKAGE_DIR.parent)), module=module):
                    self.assertIn(module.split(".")[0], allowed)


if __name__ == "__main__":
    unittest.main()
