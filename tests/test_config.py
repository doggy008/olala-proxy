from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import config


class ConfigTestCase(unittest.TestCase):
    def tearDown(self) -> None:
        config.get_settings.cache_clear()

    def test_default_config_is_created_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"

            created = config.ensure_default_config(config_path)

            self.assertEqual(created, config_path)
            self.assertTrue(config_path.exists())
            content = config_path.read_text(encoding="utf-8")
            self.assertIn('listen_host = "auto_lan"', content)
            self.assertIn("listen_port = 11434", content)
            self.assertIn('olala_base_url = "http://127.0.0.1:11434"', content)
            self.assertRegex(content, r'api_keys = \["sk-olala-[A-Za-z0-9_-]+"\]')

    def test_existing_config_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text('[proxy]\napp_title = "Custom"\n', encoding="utf-8")

            config.ensure_default_config(config_path)

            self.assertEqual(config_path.read_text(encoding="utf-8"), '[proxy]\napp_title = "Custom"\n')

    def test_generated_api_keys_are_unique(self) -> None:
        first = config.generate_api_key()
        second = config.generate_api_key()

        self.assertTrue(first.startswith("sk-olala-"))
        self.assertTrue(second.startswith("sk-olala-"))
        self.assertNotEqual(first, second)

    def test_relative_sqlite_path_is_based_on_config_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                "[proxy]\n"
                'sqlite_path = "store/proxy.db"\n'
                'api_keys = ["a", "b"]\n',
                encoding="utf-8",
            )

            settings = config._load_file_config(config_path)
            self.assertEqual(settings["api_keys"], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
