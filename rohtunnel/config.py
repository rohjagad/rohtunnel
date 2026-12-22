"""Environment-based configuration.

Secrets are read from environment variables or from ``0600`` files. The panel
token is never stored in the database, and config reprs never print secret
values.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

MAX_SECRET_FILE_BYTES = 4096


class ConfigError(ValueError):
    """Raised when the environment configuration is invalid."""


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name)
    if value is None or value == "":
        if default is None:
            raise ConfigError(f"missing required environment variable: {name}")
        return default
    return value


def _env_int(name: str, default: int) -> int:
    raw = _env(name, str(default))
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name, str(default))
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _path(name: str, default: str) -> Path:
    raw = _env(name, default)
    return Path(raw).expanduser()


def _validate_url(name: str, value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{name} must be an http(s) URL, got {value!r}")
    return value.rstrip("/")


def read_secret_file(path: str | Path, *, name: str = "secret") -> str:
    """Read a non-empty secret from a private (no group/other) regular file."""
    path = Path(path).expanduser()
    try:
        info = path.stat()
    except OSError as exc:
        raise ConfigError(f"{name}: cannot read {path}: {exc.strerror or exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"{name}: {path} is not a regular file")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ConfigError(f"{name}: {path} must be mode 0600 (no group/other access)")
    if info.st_size == 0:
        raise ConfigError(f"{name}: {path} is empty")
    if info.st_size > MAX_SECRET_FILE_BYTES:
        raise ConfigError(f"{name}: {path} is too large (max {MAX_SECRET_FILE_BYTES} bytes)")
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{name}: cannot read {path}: {exc}") from exc
    if not value:
        raise ConfigError(f"{name}: {path} is empty")
    return value


def _read_secret(
    name: str, file_var: str, *, path_var_name: str, default: str = ""
) -> tuple[str, Path | None]:
    raw = _env(name, default)
    raw_file = os.environ.get(file_var, "")
    if raw and raw_file:
        raise ConfigError(f"set either {name} or {file_var}, not both")
    if raw_file:
        path = Path(raw_file).expanduser()
        return read_secret_file(path, name=path_var_name), path
    return raw, None


@dataclass(frozen=True)
class Config:
    env: str = "development"
    base_url: str = "http://127.0.0.1:8088"
    bind: str = "127.0.0.1"
    port: int = 8088
    db_path: Path = Path("var/rohtunnel.sqlite3")
    backup_dir: Path = Path("var/backups")
    log_level: str = "INFO"
    timezone: str = "Asia/Jakarta"

    panel_base_url: str = "http://127.0.0.1:9000"
    panel_token_file: Path = Path("var/panel-token")
    panel_timeout: float = 200.0

    payment_provider: str = "manual"
    secret_key: str = field(default="", repr=False)
    secret_key_file: Path | None = None

    session_hours: int = 12
    max_body_bytes: int = 1_048_576
    login_max_attempts: int = 5
    login_window_seconds: int = 900

    @classmethod
    def from_env(cls) -> "Config":
        env = _env("ROHTUNNEL_ENV", "development").strip() or "development"
        port = _env_int("ROHTUNNEL_PORT", 8088)
        if not 0 <= port <= 65535:
            raise ConfigError("ROHTUNNEL_PORT must be between 0 and 65535")

        timeout = _env_float("ROHTUNNEL_PANEL_TIMEOUT", 200.0)
        if timeout <= 0:
            raise ConfigError("ROHTUNNEL_PANEL_TIMEOUT must be greater than zero")

        session_hours = _env_int("ROHTUNNEL_SESSION_HOURS", 12)
        if not 1 <= session_hours <= 168:
            raise ConfigError("ROHTUNNEL_SESSION_HOURS must be between 1 and 168")

        max_body = _env_int("ROHTUNNEL_MAX_BODY_BYTES", 1_048_576)
        if not 1_024 <= max_body <= 10_485_760:
            raise ConfigError("ROHTUNNEL_MAX_BODY_BYTES must be between 1024 and 10485760")

        login_max_attempts = _env_int("ROHTUNNEL_LOGIN_MAX_ATTEMPTS", 5)
        if login_max_attempts < 1:
            raise ConfigError("ROHTUNNEL_LOGIN_MAX_ATTEMPTS must be at least 1")

        login_window = _env_int("ROHTUNNEL_LOGIN_WINDOW_SECONDS", 900)
        if login_window < 1:
            raise ConfigError("ROHTUNNEL_LOGIN_WINDOW_SECONDS must be at least 1")

        secret_key, secret_key_file = _read_secret(
            "ROHTUNNEL_SECRET_KEY",
            "ROHTUNNEL_SECRET_KEY_FILE",
            path_var_name="ROHTUNNEL_SECRET_KEY_FILE",
        )

        config = cls(
            env=env,
            base_url=_validate_url(
                "ROHTUNNEL_BASE_URL", _env("ROHTUNNEL_BASE_URL", "http://127.0.0.1:8088")
            ),
            bind=_env("ROHTUNNEL_BIND", "127.0.0.1"),
            port=port,
            db_path=_path("ROHTUNNEL_DB", "var/rohtunnel.sqlite3"),
            backup_dir=_path("ROHTUNNEL_BACKUP_DIR", "var/backups"),
            log_level=_env("ROHTUNNEL_LOG_LEVEL", "INFO").upper(),
            timezone=_env("ROHTUNNEL_TIMEZONE", "Asia/Jakarta"),
            panel_base_url=_validate_url(
                "ROHTUNNEL_PANEL_BASE_URL",
                _env("ROHTUNNEL_PANEL_BASE_URL", "http://127.0.0.1:9000"),
            ),
            panel_token_file=_path("ROHTUNNEL_PANEL_TOKEN_FILE", "var/panel-token"),
            panel_timeout=timeout,
            payment_provider=_env("ROHTUNNEL_PAYMENT_PROVIDER", "manual"),
            secret_key=secret_key,
            secret_key_file=secret_key_file,
            session_hours=session_hours,
            max_body_bytes=max_body,
            login_max_attempts=login_max_attempts,
            login_window_seconds=login_window,
        )
        if config.log_level not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ConfigError("ROHTUNNEL_LOG_LEVEL is not a valid Python log level")
        return config

    def with_overrides(self, **kwargs: object) -> "Config":
        """Return a copy with explicit command-line overrides."""
        return replace(self, **kwargs)

    @property
    def secret_key_source(self) -> str:
        if self.secret_key_file is not None:
            return "file"
        if self.secret_key:
            return "env"
        return "none"

    @property
    def secure_cookies(self) -> bool:
        return self.env == "production" or self.base_url.startswith("https://")

    def public_dict(self) -> dict[str, object]:
        """A doctor/status view with no secret values."""
        return {
            "env": self.env,
            "base_url": self.base_url,
            "bind": f"{self.bind}:{self.port}",
            "db_path": str(self.db_path),
            "backup_dir": str(self.backup_dir),
            "log_level": self.log_level,
            "timezone": self.timezone,
            "panel_base_url": self.panel_base_url,
            "panel_token_file": str(self.panel_token_file),
            "panel_timeout": self.panel_timeout,
            "payment_provider": self.payment_provider,
            "secret_key_configured": bool(self.secret_key),
            "secret_key_source": self.secret_key_source,
            "session_hours": self.session_hours,
            "max_body_bytes": self.max_body_bytes,
        }

    def validate_for_serve(self) -> None:
        """Fail closed on obviously unsafe production configuration."""
        if self.env == "production":
            if not self.secret_key:
                raise ConfigError(
                    "ROHTUNNEL_SECRET_KEY is required when ROHTUNNEL_ENV=production"
                )
            if self.base_url.startswith("http://") and "127.0.0.1" not in self.base_url:
                raise ConfigError(
                    "ROHTUNNEL_BASE_URL must be https:// in production (except localhost)"
                )
