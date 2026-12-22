"""Structured JSON logging with secret redaction.

Logs are emitted as one JSON object per line. Message text and structured
fields pass through :func:`redact` before serialisation so credentials and
tokens never reach log output.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any, Iterable

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = (
    "authorization",
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "cookie",
    "credential",
    "session_id",
)

_TEXT_PATTERNS = (
    re.compile(r"(?i)\b(authorization\s*[:=]\s*)([^\s,;\"']+)"),
    re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]+)"),
    re.compile(
        r"(?i)\b(password|passwd|secret|token|access_token|refresh_token|"
        r"api[_-]?key|private[_-]?key|panel[_-]?token|csrf[_-]?token|cookie)"
        r"(\s*[=:]\s*)([^\s&,;\"']+)"
    ),
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Redact known secret values and password/token-looking substrings."""
    result = str(text)
    for secret in secrets:
        if secret and len(secret) >= 4:
            result = result.replace(secret, REDACTED)
    result = _TEXT_PATTERNS[0].sub(r"\1" + REDACTED, result)
    result = _TEXT_PATTERNS[1].sub(r"\1" + REDACTED, result)
    result = _TEXT_PATTERNS[2].sub(r"\1\2" + REDACTED, result)
    return result


def redact(value: Any, secrets: Iterable[str] = ()) -> Any:
    """Recursively redact mappings, lists and strings."""
    secrets = tuple(secrets)
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_sensitive_key(key_text) and item is not None and not isinstance(item, bool):
                cleaned[key_text] = REDACTED
            else:
                cleaned[key_text] = redact(item, secrets)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON with redaction."""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self.secrets = tuple(secret for secret in secrets if secret)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage(), self.secrets),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(redact(fields, self.secrets))
        if record.exc_info:
            payload["exc_info"] = redact_text(
                self.formatException(record.exc_info), self.secrets
            )
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def configure_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    """Install a single structured JSON handler on the root logger."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter(secrets=secrets))
    root.addHandler(handler)
