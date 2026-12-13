"""project_env 的單元測試——只用暫存檔，不碰專案根目錄的真實 .env。"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from src.main.python.services import project_env


class TestLoadProjectEnv(unittest.TestCase):
    def test_project_root_points_at_repo(self):
        self.assertTrue((project_env.PROJECT_ROOT / "pyproject.toml").is_file())

    def test_missing_file_is_noop(self):
        with TemporaryDirectory() as tmp:
            self.assertFalse(project_env.load_project_env(Path(tmp) / ".env"))

    def test_loads_values_without_overriding_shell(self):
        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("RC_TEST_FROM_FILE=file\nRC_TEST_BOTH=file\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"RC_TEST_BOTH": "shell"}, clear=False):
                os.environ.pop("RC_TEST_FROM_FILE", None)
                self.assertTrue(project_env.load_project_env(env_file))
                self.assertEqual(os.environ["RC_TEST_FROM_FILE"], "file")
                self.assertEqual(os.environ["RC_TEST_BOTH"], "shell")
            os.environ.pop("RC_TEST_FROM_FILE", None)


if __name__ == "__main__":
    unittest.main()
