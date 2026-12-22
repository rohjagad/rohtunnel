"""Command-line entry point.

    python3 -m rohtunnel initdb
    python3 -m rohtunnel migrate
    python3 -m rohtunnel serve
    python3 -m rohtunnel doctor
    python3 -m rohtunnel createadmin <username>
    python3 -m rohtunnel seed [--samples]
    python3 -m rohtunnel version
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import sqlite3
import stat
import sys
from pathlib import Path

from . import __version__
from .auth import ROLES, create_admin
from .config import Config, ConfigError
from .db import BackupError, connect, init_db, schema_version, table_count
from .logging_setup import configure_logging
from .seed import seed
from .server import serve

log = logging.getLogger("rohtunnel")


def _load_config(args: argparse.Namespace) -> Config:
    config = Config.from_env()
    if getattr(args, "db", None):
        config = config.with_overrides(db_path=Path(args.db).expanduser())
    if getattr(args, "bind", None):
        config = config.with_overrides(bind=args.bind)
    if getattr(args, "port", None) is not None:
        config = config.with_overrides(port=args.port)
    return config


def _configure_logging(config: Config) -> None:
    secrets = [config.secret_key] if config.secret_key else []
    configure_logging(config.log_level, secrets=secrets)


def cmd_initdb(args: argparse.Namespace) -> int:
    config = _load_config(args)
    _configure_logging(config)
    conn, applied = init_db(config.db_path, backup_dir=config.backup_dir)
    try:
        version = schema_version(conn)
    finally:
        conn.close()
    print(f"database: {config.db_path}")
    print(f"schema:   {version or 'none'}")
    if applied:
        print("applied:  " + ", ".join(applied))
    else:
        print("applied:  nothing (already up to date)")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    config = _load_config(args)
    _configure_logging(config)
    config.validate_for_serve()
    conn, applied = init_db(config.db_path, backup_dir=config.backup_dir)
    try:
        version = schema_version(conn)
    finally:
        conn.close()
    log.info(
        "database ready",
        extra={
            "fields": {
                "db_path": str(config.db_path),
                "schema": version,
                "applied": applied or "none",
            }
        },
    )
    serve(config)
    return 0


def _file_mode_ok(path: Path) -> bool:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return False
    return mode & 0o077 == 0


def cmd_doctor(args: argparse.Namespace) -> int:
    config = _load_config(args)
    _configure_logging(config)
    print(json.dumps(config.public_dict(), indent=2, sort_keys=True))
    print()

    failures = 0
    warnings = 0

    if not config.db_path.exists():
        print(f"FAIL database: not found at {config.db_path} (run initdb)")
        failures += 1
    else:
        try:
            conn = connect(config.db_path, create_parent=False)
            try:
                version = schema_version(conn)
                tables = table_count(conn)
                if version:
                    print(f"OK   database: schema {version}, {tables} tables")
                else:
                    print("FAIL database: schema_migrations is empty (run initdb)")
                    failures += 1
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            print(f"FAIL database: {exc}")
            failures += 1

    if not config.panel_token_file.exists():
        message = f"panel token file not found at {config.panel_token_file}"
        if config.env == "production":
            print(f"FAIL panel token: {message}")
            failures += 1
        else:
            print(f"WARN panel token: {message} (required before provisioning)")
            warnings += 1
    elif config.panel_token_file.stat().st_size == 0:
        print(f"FAIL panel token: {config.panel_token_file} is empty")
        failures += 1
    else:
        print(f"OK   panel token: {config.panel_token_file}")
        if not _file_mode_ok(config.panel_token_file):
            print("WARN panel token: file mode is not 0600")
            warnings += 1

    if config.env == "production" and not config.secret_key:
        print("FAIL secret: ROHTUNNEL_SECRET_KEY (or _FILE) is required in production")
        failures += 1
    elif not config.secret_key:
        print("WARN secret: ROHTUNNEL_SECRET_KEY is not set (development only)")
        warnings += 1
    else:
        print(f"OK   secret: configured (value not printed, source: {config.secret_key_source})")

    insecure_base = (
        config.env == "production"
        and config.base_url.startswith("http://")
        and "127.0.0.1" not in config.base_url
    )
    if insecure_base:
        print("FAIL base URL: production must use https://")
        failures += 1

    print()
    print(f"result: {failures} failure(s), {warnings} warning(s)")
    return 1 if failures else 0


def cmd_createadmin(args: argparse.Namespace) -> int:
    config = _load_config(args)
    _configure_logging(config)
    if not config.db_path.exists():
        print(f"error: database not found at {config.db_path} (run initdb first)", file=sys.stderr)
        return 1
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            print("error: empty password on stdin", file=sys.stderr)
            return 2
    elif sys.stdin.isatty():
        password = getpass.getpass("Password: ")
        confirm = getpass.getpass("Repeat password: ")
        if password != confirm:
            print("error: passwords do not match", file=sys.stderr)
            return 2
    else:
        print("error: stdin is not a TTY; pass --password-stdin", file=sys.stderr)
        return 2

    conn = connect(config.db_path, create_parent=False)
    try:
        if schema_version(conn) is None:
            print("error: database has no schema (run initdb first)", file=sys.stderr)
            return 1
        admin_id = create_admin(conn, args.username, password, role=args.role)
    finally:
        conn.close()
    print(f"created admin: {args.username.strip().lower()} (id {admin_id}, role {args.role})")
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    config = _load_config(args)
    _configure_logging(config)
    if not config.db_path.exists():
        print(f"error: database not found at {config.db_path} (run initdb first)", file=sys.stderr)
        return 1
    conn = connect(config.db_path, create_parent=False)
    try:
        if schema_version(conn) is None:
            print("error: database has no schema (run initdb first)", file=sys.stderr)
            return 1
        result = seed(
            conn,
            config,
            samples=bool(args.samples),
            panel_name=args.panel_name,
        )
    finally:
        conn.close()
    print(f"panel:    {result['panel']} (id {result['panel_id']})")
    created = ", ".join(result["products_created"]) or "none"
    skipped = ", ".join(result["products_skipped"]) or "none"
    if args.samples:
        print(f"products: created [{created}], skipped [{skipped}]")
    return 0


def cmd_version(args: argparse.Namespace) -> int:
    print(f"RohTunnel {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rohtunnel",
        description="VPN storefront and order automation for FN AutoSC",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    initdb = sub.add_parser("initdb", help="create or migrate the SQLite database")
    initdb.add_argument("--db", help="override ROHTUNNEL_DB")
    initdb.set_defaults(func=cmd_initdb)

    migrate = sub.add_parser("migrate", help="alias for initdb (forward-only migrations)")
    migrate.add_argument("--db", help="override ROHTUNNEL_DB")
    migrate.set_defaults(func=cmd_initdb)

    serve_cmd = sub.add_parser("serve", help="run the HTTP service")
    serve_cmd.add_argument("--db", help="override ROHTUNNEL_DB")
    serve_cmd.add_argument("--bind", help="override ROHTUNNEL_BIND")
    serve_cmd.add_argument("--port", type=int, help="override ROHTUNNEL_PORT")
    serve_cmd.set_defaults(func=cmd_serve)

    doctor = sub.add_parser("doctor", help="check configuration and database health")
    doctor.add_argument("--db", help="override ROHTUNNEL_DB")
    doctor.set_defaults(func=cmd_doctor)

    createadmin = sub.add_parser("createadmin", help="create an admin user")
    createadmin.add_argument("username", help="lowercase username (3-32 chars)")
    createadmin.add_argument("--role", choices=ROLES, default="admin")
    createadmin.add_argument(
        "--password-stdin", action="store_true", help="read the password from the first stdin line"
    )
    createadmin.add_argument("--db", help="override ROHTUNNEL_DB")
    createadmin.set_defaults(func=cmd_createadmin)

    seed_cmd = sub.add_parser("seed", help="seed the first panel (and optional dev samples)")
    seed_cmd.add_argument("--samples", action="store_true", help="add sample products (non-production only)")
    seed_cmd.add_argument("--panel-name", default="default", help="panel name to create/check")
    seed_cmd.add_argument("--db", help="override ROHTUNNEL_DB")
    seed_cmd.set_defaults(func=cmd_seed)

    version = sub.add_parser("version", help="print the version")
    version.set_defaults(func=cmd_version)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, BackupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
