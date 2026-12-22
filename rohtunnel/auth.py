"""Admin password hashing, sessions, CSRF and login rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import re
import secrets
import sqlite3
import threading
import time
from datetime import timedelta
from typing import Callable

from .util import random_token, sha256_hex, utc_iso, utcnow

SESSION_COOKIE = "rt_admin_session"

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
ROLES = ("owner", "admin", "support")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256


def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    if not isinstance(password, str) or not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )
    return f"scrypt${n}${r}${p}${_b64encode(salt)}${_b64encode(derived)}"


def verify_password(password: str, stored: str) -> bool:
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        return False
    if n < 2 or n > 2**16 or n & (n - 1) != 0:
        return False
    if not (1 <= r <= 32 and 1 <= p <= 16):
        return False
    try:
        salt = _b64decode(parts[4])
        expected = _b64decode(parts[5])
    except (ValueError, UnicodeEncodeError):
        return False
    if len(salt) < 8 or len(expected) == 0 or len(expected) > 128:
        return False
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=SCRYPT_MAXMEM,
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(derived, expected)


def create_admin(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    role: str = "admin",
    active: bool = True,
) -> int:
    normalized = username.strip().lower()
    if not USERNAME_RE.match(normalized):
        raise ValueError(
            "username must be 3-32 chars of lowercase letters, digits, '.', '_' or '-'"
        )
    if role not in ROLES:
        raise ValueError(f"role must be one of: {', '.join(ROLES)}")
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
    try:
        cursor = conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, active) VALUES (?, ?, ?, ?)",
            (normalized, hash_password(password), role, 1 if active else 0),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"admin username already exists: {normalized}") from exc
    return int(cursor.lastrowid)


def create_session(
    conn: sqlite3.Connection,
    admin_id: int,
    *,
    ttl_hours: int = 12,
    ip: str = "",
    user_agent: str = "",
) -> tuple[str, str]:
    """Create a session and return ``(raw_token, csrf_token)``."""
    token = random_token(32)
    csrf_token = random_token(32)
    now = utcnow()
    expires_at = utc_iso(now + timedelta(hours=ttl_hours))
    conn.execute(
        """
        INSERT INTO admin_sessions
            (admin_id, token_hash, csrf_token, expires_at, last_seen_at, ip, user_agent)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            admin_id,
            sha256_hex(token),
            csrf_token,
            expires_at,
            utc_iso(now),
            ip[:64],
            user_agent[:255],
        ),
    )
    return token, csrf_token


def get_session(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not token:
        return None
    return conn.execute(
        """
        SELECT s.id AS session_id, s.csrf_token, s.expires_at,
               u.id AS admin_id, u.username, u.role, u.active
        FROM admin_sessions s
        JOIN admin_users u ON u.id = s.admin_id
        WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1
        """,
        (sha256_hex(token), utc_iso()),
    ).fetchone()


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    if token:
        conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (sha256_hex(token),))


def cleanup_expired_sessions(conn: sqlite3.Connection) -> int:
    cursor = conn.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (utc_iso(),))
    return int(cursor.rowcount or 0)


def mark_login(conn: sqlite3.Connection, admin_id: int) -> None:
    conn.execute("UPDATE admin_users SET last_login_at = ? WHERE id = ?", (utc_iso(), admin_id))


def verify_csrf(session: sqlite3.Row, provided: str | None) -> bool:
    expected = session["csrf_token"]
    if not provided or not isinstance(provided, str):
        return False
    return hmac.compare_digest(str(expected), provided)


class LoginRateLimiter:
    """In-memory fixed-window limiter for failed admin logins."""

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: int = 900,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def is_limited(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, self._clock())) >= self.max_attempts

    def retry_after(self, key: str) -> int:
        with self._lock:
            now = self._clock()
            recent = self._prune(key, now)
            if len(recent) < self.max_attempts:
                return 0
            earliest = min(recent[: self.max_attempts])
            return max(1, math.ceil(earliest + self.window_seconds - now))

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            recent = self._prune(key, now)
            recent.append(now)
            self._failures[key] = recent

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
