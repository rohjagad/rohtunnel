from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rohtunnel.config import Config, ConfigError, read_secret_file


class ConfigTests(unittest.TestCase):
    def test_defaults(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            config = Config.from_env()
        self.assertEqual(config.env, "development")
        self.assertEqual(config.bind, "127.0.0.1")
        self.assertEqual(config.port, 8088)
        self.assertEqual(config.panel_timeout, 200.0)
        self.assertEqual(config.db_path, Path("var/rohtunnel.sqlite3"))
        self.assertEqual(config.backup_dir, Path("var/backups"))
        self.assertEqual(config.session_hours, 12)
        self.assertEqual(config.max_body_bytes, 1_048_576)
        self.assertEqual(config.login_max_attempts, 5)
        self.assertEqual(config.login_window_seconds, 900)
        self.assertFalse(config.secret_key)
        self.assertEqual(config.secret_key_source, "none")

    def test_overrides_from_env(self) -> None:
        values = {
            "ROHTUNNEL_ENV": "production",
            "ROHTUNNEL_BASE_URL": "https://store.example.com",
            "ROHTUNNEL_BIND": "127.0.0.1",
            "ROHTUNNEL_PORT": "9001",
            "ROHTUNNEL_DB": "/tmp/rohtunnel-test.sqlite3",
            "ROHTUNNEL_BACKUP_DIR": "/tmp/rohtunnel-backups",
            "ROHTUNNEL_PANEL_BASE_URL": "http://127.0.0.1:9000/",
            "ROHTUNNEL_PANEL_TIMEOUT": "180",
            "ROHTUNNEL_SECRET_KEY": "x" * 32,
            "ROHTUNNEL_SESSION_HOURS": "24",
            "ROHTUNNEL_MAX_BODY_BYTES": "2048",
            "ROHTUNNEL_LOGIN_MAX_ATTEMPTS": "3",
            "ROHTUNNEL_LOGIN_WINDOW_SECONDS": "120",
        }
        with patch.dict(os.environ, values, clear=True):
            config = Config.from_env()
        self.assertEqual(config.env, "production")
        self.assertEqual(config.base_url, "https://store.example.com")
        self.assertEqual(config.port, 9001)
        self.assertEqual(config.db_path, Path("/tmp/rohtunnel-test.sqlite3"))
        self.assertEqual(config.backup_dir, Path("/tmp/rohtunnel-backups"))
        self.assertEqual(config.panel_base_url, "http://127.0.0.1:9000")
        self.assertEqual(config.panel_timeout, 180.0)
        self.assertEqual(config.session_hours, 24)
        self.assertEqual(config.max_body_bytes, 2048)
        self.assertEqual(config.login_max_attempts, 3)
        self.assertEqual(config.login_window_seconds, 120)
        self.assertEqual(config.secret_key_source, "env")

    def test_secret_key_file_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret.key"
            path.write_text("file-secret-value\n", encoding="utf-8")
            os.chmod(path, 0o600)
            with patch.dict(
                os.environ, {"ROHTUNNEL_SECRET_KEY_FILE": str(path)}, clear=True
            ):
                config = Config.from_env()
        self.assertEqual(config.secret_key, "file-secret-value")
        self.assertEqual(config.secret_key_file, path)
        self.assertEqual(config.secret_key_source, "file")
        public = config.public_dict()
        self.assertTrue(public["secret_key_configured"])
        self.assertEqual(public["secret_key_source"], "file")
        self.assertNotIn("file-secret-value", str(public))

    def test_secret_key_file_rejects_group_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret.key"
            path.write_text("value\n", encoding="utf-8")
            os.chmod(path, 0o644)
            with patch.dict(os.environ, {"ROHTUNNEL_SECRET_KEY_FILE": str(path)}, clear=True):
                with self.assertRaises(ConfigError):
                    Config.from_env()

    def test_secret_key_env_and_file_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret.key"
            path.write_text("value\n", encoding="utf-8")
            os.chmod(path, 0o600)
            values = {
                "ROHTUNNEL_SECRET_KEY": "env-secret",
                "ROHTUNNEL_SECRET_KEY_FILE": str(path),
            }
            with patch.dict(os.environ, values, clear=True):
                with self.assertRaises(ConfigError):
                    Config.from_env()

    def test_secret_key_file_missing_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing"
            with patch.dict(os.environ, {"ROHTUNNEL_SECRET_KEY_FILE": str(missing)}, clear=True):
                with self.assertRaises(ConfigError):
                    Config.from_env()
            empty = Path(tmp) / "empty"
            empty.write_text("\n", encoding="utf-8")
            os.chmod(empty, 0o600)
            with patch.dict(os.environ, {"ROHTUNNEL_SECRET_KEY_FILE": str(empty)}, clear=True):
                with self.assertRaises(ConfigError):
                    Config.from_env()

    def test_read_secret_file_rejects_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                read_secret_file(tmp)

    def test_invalid_url(self) -> None:
        with patch.dict(os.environ, {"ROHTUNNEL_BASE_URL": "store.example.com"}, clear=True):
            with self.assertRaises(ConfigError):
                Config.from_env()

    def test_invalid_port(self) -> None:
        with patch.dict(os.environ, {"ROHTUNNEL_PORT": "70000"}, clear=True):
            with self.assertRaises(ConfigError):
                Config.from_env()

    def test_invalid_limits(self) -> None:
        for env in (
            {"ROHTUNNEL_SESSION_HOURS": "0"},
            {"ROHTUNNEL_MAX_BODY_BYTES": "10"},
            {"ROHTUNNEL_LOGIN_MAX_ATTEMPTS": "0"},
            {"ROHTUNNEL_LOGIN_WINDOW_SECONDS": "0"},
        ):
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ConfigError):
                    Config.from_env()

    def test_production_requires_secret(self) -> None:
        config = Config(env="production", base_url="https://store.example.com")
        with self.assertRaises(ConfigError):
            config.validate_for_serve()

    def test_public_dict_redacts_secret(self) -> None:
        config = Config(secret_key="super-secret-value")
        public = config.public_dict()
        self.assertTrue(public["secret_key_configured"])
        self.assertEqual(public["secret_key_source"], "env")
        self.assertNotIn("super-secret-value", str(public))

    def test_secure_cookies_flag(self) -> None:
        self.assertFalse(Config().secure_cookies)
        self.assertTrue(Config(base_url="https://store.example.com").secure_cookies)
        self.assertTrue(Config(env="production", base_url="http://127.0.0.1:8088").secure_cookies)


if __name__ == "__main__":
    unittest.main()
