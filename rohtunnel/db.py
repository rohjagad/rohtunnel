"""SQLite connections, forward-only migrations and backups."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
MIGRATION_RE = re.compile(r"^(?P<version>\d+)_[A-Za-z0-9_.-]+\.sql$")

log = logging.getLogger("rohtunnel.db")


class BackupError(RuntimeError):
    """Raised when a pre-migration snapshot cannot be created or verified."""


def connect(path: str | Path, *, create_parent: bool = True) -> sqlite3.Connection:
    """Open a connection with the settings every store process expects."""
    path = Path(path)
    if str(path) != ":memory:" and create_parent:
        path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return conn


class Database:
    """Open a fresh connection per unit of work (one request or job)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._local = threading.local()

    def connect(self) -> sqlite3.Connection:
        return connect(self.path)

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()


def _applied_versions(conn: sqlite3.Connection) -> set[str]:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )
    return {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}


def _migration_files(migrations_dir: Path) -> list[tuple[str, Path]]:
    if not migrations_dir.is_dir():
        raise FileNotFoundError(f"migrations directory not found: {migrations_dir}")

    files: list[tuple[str, Path]] = []
    for path in sorted(migrations_dir.iterdir()):
        match = MIGRATION_RE.match(path.name)
        if match:
            files.append((match.group("version"), path))
    if not files:
        raise FileNotFoundError(f"no migrations found in {migrations_dir}")
    return files


def _pending_migrations(
    conn: sqlite3.Connection, migrations_dir: Path
) -> list[tuple[str, Path]]:
    applied = _applied_versions(conn)
    return [(version, path) for version, path in _migration_files(migrations_dir) if version not in applied]


def _database_file(conn: sqlite3.Connection) -> Path | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None:
        return None
    file_value = row["file"] if isinstance(row, sqlite3.Row) else row[2]
    if not file_value:
        return None
    return Path(file_value)


def backup_database(conn: sqlite3.Connection, backup_path: str | Path) -> Path:
    """Snapshot the live SQLite database using the online backup API.

    The snapshot is written to a temporary file, integrity-checked, chmodded
    0600 and atomically renamed into place. Any failure raises BackupError.
    """
    backup_path = Path(backup_path)
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backup_path.parent, 0o700)
    except OSError:
        pass
    temp_path = backup_path.with_name(backup_path.name + ".tmp")
    if temp_path.exists():
        temp_path.unlink()
    dest: sqlite3.Connection | None = None
    try:
        dest = sqlite3.connect(str(temp_path))
        conn.backup(dest)
        result = dest.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise BackupError(f"snapshot integrity check failed: {result!r}")
        dest.close()
        dest = None
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, backup_path)
    except BackupError:
        if dest is not None:
            dest.close()
        temp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001 - convert to one operational error
        if dest is not None:
            dest.close()
        temp_path.unlink(missing_ok=True)
        raise BackupError(f"could not write backup {backup_path}: {exc}") from exc
    return backup_path


def _pre_migration_backup_path(conn: sqlite3.Connection, backup_dir: Path, next_version: str) -> Path:
    db_file = _database_file(conn)
    if db_file is None:
        raise BackupError("cannot back up an in-memory database before migrating")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(backup_dir) / f"{db_file.stem}-pre-{next_version}-{stamp}.sqlite3"


def migrate(
    conn: sqlite3.Connection,
    migrations_dir: str | Path = DEFAULT_MIGRATIONS_DIR,
    *,
    backup_dir: str | Path | None = None,
) -> list[str]:
    """Apply pending migrations in order and return the versions applied.

    Each migration runs inside one transaction together with its bookkeeping
    row. A failure rolls the whole migration back, so a version is either
    fully applied or not recorded at all. When ``backup_dir`` is supplied and
    there is pending work, a verified snapshot is taken first and migration
    refuses to proceed if the snapshot fails.
    """
    migrations_dir = Path(migrations_dir)
    pending = _pending_migrations(conn, migrations_dir)
    if not pending:
        return []

    backup_path: Path | None = None
    if backup_dir is not None:
        backup_path = _pre_migration_backup_path(conn, Path(backup_dir), pending[-1][0])
        backup_path = backup_database(conn, backup_path)
        log.info(
            "pre-migration backup written",
            extra={"fields": {"backup_path": str(backup_path), "next_version": pending[-1][0]}},
        )

    newly_applied: list[str] = []
    for version, path in pending:
        sql = path.read_text(encoding="utf-8")
        escaped = version.replace("'", "''")
        try:
            # The bookkeeping row is committed with the migration itself, so
            # a version is never recorded without its schema (or vice versa).
            conn.executescript(
                "BEGIN IMMEDIATE;\n"
                f"{sql}\n"
                f"INSERT INTO schema_migrations (version) VALUES ('{escaped}');\n"
                "COMMIT;"
            )
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        newly_applied.append(version)

    if backup_path is not None:
        log.info(
            "migrations applied after backup",
            extra={"fields": {"backup_path": str(backup_path), "applied": newly_applied}},
        )
    return newly_applied


def init_db(
    path: str | Path,
    migrations_dir: str | Path = DEFAULT_MIGRATIONS_DIR,
    *,
    backup_dir: str | Path | None = None,
) -> tuple[sqlite3.Connection, list[str]]:
    conn = connect(path)
    try:
        applied = migrate(conn, migrations_dir, backup_dir=backup_dir)
    except Exception:
        conn.close()
        raise
    return conn, applied


def schema_version(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return row["version"] if row else None


def table_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()
    return int(row["n"])


def foreign_key_violations(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("PRAGMA foreign_key_check"))


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Short write transaction with the store's claim semantics."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
