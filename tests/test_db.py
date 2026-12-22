from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rohtunnel.db import (
    BackupError,
    Database,
    backup_database,
    connect,
    foreign_key_violations,
    init_db,
    migrate,
    schema_version,
    table_count,
    transaction,
)


def _write_migration(directory: Path, name: str, sql: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(sql, encoding="utf-8")


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.db_path = self.root / "store.sqlite3"
        self.conn, self.applied = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tempdir.cleanup()

    def test_initial_migration(self) -> None:
        self.assertEqual(self.applied, ["0001"])
        self.assertEqual(schema_version(self.conn), "0001")
        self.assertGreaterEqual(table_count(self.conn), 10)
        self.assertEqual(foreign_key_violations(self.conn), [])

    def test_connection_policy(self) -> None:
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        self.assertEqual(stat.S_IMODE(self.db_path.stat().st_mode), 0o600)

    def test_migrate_is_idempotent(self) -> None:
        self.assertEqual(migrate(self.conn), [])
        self.assertEqual(migrate(self.conn), [])

    def test_product_constraints(self) -> None:
        self.conn.execute(
            "INSERT INTO panels (name, base_url, token_file) VALUES (?, ?, ?)",
            ("local", "http://127.0.0.1:9000", "/etc/rohtunnel/panel-token"),
        )
        self.conn.execute(
            """
            INSERT INTO products
                (panel_id, slug, name, protocol, core, duration_days, quota_gb, ip_limit, price_idr)
            VALUES (1, 'vless-ws-30', 'VLESS WS 30d', 'vless', 'ws', 30, 50, 2, 15000)
            """
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """
                INSERT INTO products
                    (panel_id, slug, name, protocol, core,
                     duration_days, quota_gb, ip_limit, price_idr)
                VALUES (1, 'ssh-ws', 'Bad SSH', 'ssh', 'ws', 30, NULL, 1, 10000)
                """
            )

    def test_transaction_rolls_back(self) -> None:
        with self.assertRaises(RuntimeError):
            with transaction(self.conn):
                self.conn.execute("INSERT INTO settings (key, value) VALUES ('x', 'y')")
                raise RuntimeError("boom")
        row = self.conn.execute("SELECT COUNT(*) AS n FROM settings").fetchone()
        self.assertEqual(row["n"], 0)

    def test_database_session_closes_connection(self) -> None:
        db = Database(self.db_path)
        with db.session() as conn:
            self.assertEqual(schema_version(conn), "0001")
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_failed_migration_rolls_back_and_is_not_recorded(self) -> None:
        migrations = self.root / "migrations"
        _write_migration(migrations, "0001_ok.sql", "CREATE TABLE a (id INTEGER PRIMARY KEY);")
        _write_migration(
            migrations,
            "0002_bad.sql",
            "CREATE TABLE b (id INTEGER PRIMARY KEY);\nTHIS IS NOT SQL;",
        )
        conn = connect(self.root / "extra.sqlite3")
        try:
            with self.assertRaises(sqlite3.Error):
                migrate(conn, migrations)
            versions = [row["version"] for row in conn.execute("SELECT version FROM schema_migrations")]
            self.assertEqual(versions, ["0001"])
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            self.assertIn("a", tables)
            self.assertNotIn("b", tables)
            self.assertFalse(conn.in_transaction)
        finally:
            conn.close()

    def test_backup_before_pending_migration(self) -> None:
        migrations = self.root / "migrations"
        _write_migration(migrations, "0001_ok.sql", "CREATE TABLE a (id INTEGER PRIMARY KEY);")
        db_path = self.root / "backup-test.sqlite3"
        conn, applied = init_db(db_path, migrations)
        self.assertEqual(applied, ["0001"])
        conn.execute("INSERT INTO a (id) VALUES (42)")
        conn.close()

        _write_migration(migrations, "0002_next.sql", "CREATE TABLE b (id INTEGER PRIMARY KEY);")
        conn = connect(db_path)
        backup_dir = self.root / "backups"
        try:
            applied = migrate(conn, migrations, backup_dir=backup_dir)
            self.assertEqual(applied, ["0002"])
            self.assertIsNotNone(schema_version(conn))
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            self.assertIn("b", tables)
        finally:
            conn.close()

        backups = list(backup_dir.glob("backup-test-pre-0002-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        backup = backups[0]
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(backup_dir.stat().st_mode), 0o700)
        snapshot = sqlite3.connect(str(backup))
        try:
            self.assertEqual(snapshot.execute("SELECT id FROM a").fetchall(), [(42,)])
            snapshot_tables = {
                row[0] for row in snapshot.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            self.assertNotIn("b", snapshot_tables)
        finally:
            snapshot.close()

    def test_backup_failure_aborts_migration(self) -> None:
        migrations = self.root / "migrations"
        _write_migration(migrations, "0001_ok.sql", "CREATE TABLE a (id INTEGER PRIMARY KEY);")
        db_path = self.root / "abort.sqlite3"
        conn, _ = init_db(db_path, migrations)
        _write_migration(migrations, "0002_next.sql", "CREATE TABLE b (id INTEGER PRIMARY KEY);")
        try:
            with patch("rohtunnel.db.backup_database", side_effect=BackupError("disk full")):
                with self.assertRaises(BackupError):
                    migrate(conn, migrations, backup_dir=self.root / "backups")
            versions = [row["version"] for row in conn.execute("SELECT version FROM schema_migrations")]
            self.assertEqual(versions, ["0001"])
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            self.assertNotIn("b", tables)
        finally:
            conn.close()

    def test_backup_database_snapshot_is_independent(self) -> None:
        self.conn.execute("INSERT INTO settings (key, value) VALUES ('k', 'before')")
        backup = backup_database(self.conn, self.root / "snap.sqlite3")
        self.conn.execute("UPDATE settings SET value = 'after' WHERE key = 'k'")
        snapshot = sqlite3.connect(str(backup))
        try:
            row = snapshot.execute("SELECT value FROM settings WHERE key = 'k'").fetchone()
            self.assertEqual(row[0], "before")
        finally:
            snapshot.close()

    def test_backup_in_memory_database_refused(self) -> None:
        conn = connect(":memory:")
        try:
            _write_migration(
                self.root / "mem-migrations", "0001_x.sql", "CREATE TABLE x (id INTEGER);"
            )
            with self.assertRaises(BackupError):
                migrate(conn, self.root / "mem-migrations", backup_dir=self.root / "backups")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
