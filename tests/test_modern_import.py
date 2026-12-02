import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from rs_emulator import Session


class ModernImportTests(unittest.TestCase):
    def test_modern_name_is_opt_in_and_restored(self):
        first, second = Session.synthetic(), Session.synthetic()
        previous = sys.modules.get("raystation")
        with first.activate():
            self.assertIs(sys.modules.get("raystation"), previous)
        with first.activate(modern_import=True):
            from raystation import get_current
            first_module = sys.modules["raystation"]
            first_case = get_current("Case")
            with second.activate(modern_import=True):
                self.assertIsNot(get_current("Case"), first_case)
                self.assertIsNot(sys.modules["raystation"], first_module)
            self.assertIs(get_current("Case"), first_case)
            self.assertIs(sys.modules["raystation"], first_module)
        self.assertIs(sys.modules.get("raystation"), previous)

    def test_existing_real_module_is_not_shadowed(self):
        actual = ModuleType("raystation")
        with patch.dict(sys.modules, {"raystation": actual}):
            previous = sys.modules.get("connect")
            with self.assertRaisesRegex(RuntimeError, "real raystation"), \
                    Session.synthetic().activate(modern_import=True):
                self.fail("real module was shadowed")
            self.assertIs(sys.modules["raystation"], actual)
            self.assertIs(sys.modules.get("connect"), previous)

    def test_cli_supports_unmodified_modern_import_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "modern_example.py"
            script.write_text("from raystation import get_current\nprint(get_current('Case').CaseName)\n",
                              encoding="utf-8")
            cmd = [sys.executable, "-m", "rs_emulator.cli", "run", str(script)]
            env = dict(os.environ)
            result = subprocess.run(cmd + ["--modern-import", "--output", str(root / "run")],
                                    env=env, capture_output=True, text=True, timeout=20, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

