"""Panel registry CRUD and the FN AutoSC panel HTTP client (ping for now)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from .config import ConfigError, read_secret_file
from .logging_setup import redact_text
from .validation import ValidationError, parse_bool

MAX_RESPONSE_BYTES = 1_048_576


class PanelError(RuntimeError):
    """A panel call that did not return a valid successful response."""

    def __init__(self, message: str, *, kind: str = "error", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def validate_panel(
    data: Mapping[str, Any],
    *,
    conn: sqlite3.Connection | None = None,
    panel_id: int | None = None,
) -> dict[str, Any]:
    errors: dict[str, str] = {}
    cleaned: dict[str, Any] = {}

    name = _text(data.get("name")).strip()
    if not name:
        errors["name"] = "Name is required"
    elif len(name) > 80:
        errors["name"] = "Name must be at most 80 characters"
    elif conn is not None:
        existing = conn.execute("SELECT id FROM panels WHERE name = ?", (name,)).fetchone()
        if existing is not None and existing["id"] != panel_id:
            errors["name"] = "Panel name is already in use"
    cleaned["name"] = name

    base_url = _text(data.get("base_url")).strip().rstrip("/")
    parts = urlsplit(base_url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        errors["base_url"] = "Base URL must be an http(s) URL without credentials, query or fragment"
    cleaned["base_url"] = base_url

    token_file = _text(data.get("token_file")).strip()
    if not token_file:
        errors["token_file"] = "Token file path is required"
    elif len(token_file) > 500:
        errors["token_file"] = "Token file path is too long"
    else:
        token_file = str(Path(token_file).expanduser())
    cleaned["token_file"] = token_file

    cleaned["active"] = parse_bool(data.get("active", False))

    if errors:
        raise ValidationError(errors)
    return cleaned


def create_panel(conn: sqlite3.Connection, data: Mapping[str, Any]) -> int:
    panel = validate_panel(data, conn=conn)
    try:
        cursor = conn.execute(
            "INSERT INTO panels (name, base_url, token_file, active) VALUES (?, ?, ?, ?)",
            (panel["name"], panel["base_url"], panel["token_file"], 1 if panel["active"] else 0),
        )
    except sqlite3.IntegrityError as exc:
        if "name" in str(exc):
            raise ValidationError({"name": "Panel name is already in use"}) from exc
        raise ValidationError({"form": "Panel could not be saved"}) from exc
    return int(cursor.lastrowid)


def update_panel(conn: sqlite3.Connection, panel_id: int, data: Mapping[str, Any]) -> None:
    if get_panel(conn, panel_id) is None:
        raise LookupError(f"panel {panel_id} not found")
    panel = validate_panel(data, conn=conn, panel_id=panel_id)
    try:
        conn.execute(
            """
            UPDATE panels
            SET name = ?, base_url = ?, token_file = ?, active = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                panel["name"],
                panel["base_url"],
                panel["token_file"],
                1 if panel["active"] else 0,
                panel_id,
            ),
        )
    except sqlite3.IntegrityError as exc:
        if "name" in str(exc):
            raise ValidationError({"name": "Panel name is already in use"}) from exc
        raise ValidationError({"form": "Panel could not be saved"}) from exc


def delete_panel(conn: sqlite3.Connection, panel_id: int) -> bool:
    if get_panel(conn, panel_id) is None:
        return False
    try:
        conn.execute("DELETE FROM panels WHERE id = ?", (panel_id,))
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            {"form": "Panel is referenced by products or orders; deactivate it instead."}
        ) from exc
    return True


def get_panel(conn: sqlite3.Connection, panel_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM panels WHERE id = ?", (panel_id,)).fetchone()


def list_panels(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM panels ORDER BY id"))


def count_panels(conn: sqlite3.Connection, *, active_only: bool = False) -> int:
    sql = "SELECT COUNT(*) AS n FROM panels"
    if active_only:
        sql += " WHERE active = 1"
    return int(conn.execute(sql).fetchone()["n"])


def token_file_status(path: str | Path) -> str:
    """Return ok/missing/empty/not_file/insecure for UI status hints."""
    path = Path(path).expanduser()
    try:
        info = path.stat()
    except OSError:
        return "missing"
    if not stat.S_ISREG(info.st_mode):
        return "not_file"
    if info.st_size == 0:
        return "empty"
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
        return "insecure"
    return "ok"


class PanelClient:
    """Minimal stdlib client for ``fn-autosc-api``.

    Phase 1 implements ``ping``; account operations land in Phase 2. The raw
    token is sent as the ``Authorization`` header (no ``Bearer`` prefix) and
    never appears in error messages or logs.
    """

    def __init__(
        self,
        base_url: str,
        token_file: str | Path | None = None,
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token_file = Path(token_file).expanduser() if token_file is not None else None
        self._token = token
        self.timeout = timeout

    def _load_token(self) -> str:
        if self._token is not None:
            return self._token
        if self.token_file is None:
            raise PanelError("panel token file is not configured", kind="config")
        try:
            self._token = read_secret_file(self.token_file, name="panel token")
        except ConfigError as exc:
            raise PanelError(str(exc), kind="config") from exc
        return self._token

    def _request(self, method: str, path: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not path.startswith("/"):
            path = "/" + path
        token = self._load_token()
        data = (
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
            if payload is not None
            else None
        )
        headers = {
            "Authorization": token,
            "Accept": "application/json",
            "User-Agent": "rohtunnel",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method.upper()
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(2048).decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                body = ""
            finally:
                exc.close()
            excerpt = redact_text(body.strip(), [token])[:200]
            if exc.code in (401, 403):
                kind = "auth"
            elif exc.code == 404:
                kind = "not_found"
            elif exc.code >= 500:
                kind = "server"
            else:
                kind = "http"
            message = f"panel returned HTTP {exc.code}"
            if excerpt:
                message += f": {excerpt}"
            raise PanelError(message, kind=kind, status=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise PanelError(
                f"panel request failed: {redact_text(str(reason), [token])}", kind="network"
            ) from None

        if len(raw) > MAX_RESPONSE_BYTES:
            raise PanelError("panel response exceeded size limit", kind="invalid_response")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PanelError("panel returned non-JSON response", kind="invalid_response") from exc
        if not isinstance(decoded, dict):
            raise PanelError("panel returned an unexpected JSON shape", kind="invalid_response")
        return decoded

    def ping(self) -> dict[str, Any]:
        response = self._request("GET", "/ping")
        if response.get("status") != "success":
            message = str(response.get("message") or "ping rejected")
            raise PanelError(
                f"panel ping failed: {redact_text(message, [self._token or ''])}", kind="domain"
            )
        return response


def ping_panel(panel: sqlite3.Row | Mapping[str, Any], *, timeout: float = 10.0) -> tuple[bool, str]:
    base_url = str(panel["base_url"])
    token_file = str(panel["token_file"])
    try:
        PanelClient(base_url, token_file, timeout=timeout).ping()
    except PanelError as exc:
        return False, str(exc)
    return True, "ok"
