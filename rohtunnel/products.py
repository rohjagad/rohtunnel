"""Product catalog validation and CRUD."""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Mapping

from .validation import ValidationError, parse_bool, parse_int

PROTOCOLS = ("ssh", "vmess", "vless", "trojan", "noobz")
XRAY_PROTOCOLS = ("vmess", "vless", "trojan")
SIMPLE_PROTOCOLS = ("ssh", "noobz")
CORES = ("ws", "http", "xhttp", "grpc")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

PROTOCOL_LABELS = {
    "ssh": "SSH",
    "vmess": "VMess",
    "vless": "VLESS",
    "trojan": "Trojan",
    "noobz": "NoobzVPN",
}
CORE_LABELS = {
    "ws": "WebSocket",
    "http": "HTTP",
    "xhttp": "XHTTP",
    "grpc": "gRPC",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def validate_product(
    data: Mapping[str, Any],
    *,
    conn: sqlite3.Connection | None = None,
    product_id: int | None = None,
) -> dict[str, Any]:
    errors: dict[str, str] = {}
    cleaned: dict[str, Any] = {}

    panel_raw = data.get("panel_id")
    panel_id: int | None = None
    try:
        panel_id = parse_int(panel_raw, field="Panel", minimum=1)
    except ValueError as exc:
        errors["panel_id"] = str(exc)
    if panel_id is not None and conn is not None:
        row = conn.execute("SELECT 1 FROM panels WHERE id = ?", (panel_id,)).fetchone()
        if row is None:
            errors["panel_id"] = "Selected panel does not exist"
    cleaned["panel_id"] = panel_id

    slug = _text(data.get("slug")).strip()
    if not slug:
        errors["slug"] = "Slug is required"
    elif not SLUG_RE.match(slug):
        errors["slug"] = "Slug must be 1-63 lowercase letters, digits or hyphens"
    elif conn is not None:
        existing = conn.execute(
            "SELECT id FROM products WHERE slug = ?", (slug,)
        ).fetchone()
        if existing is not None and existing["id"] != product_id:
            errors["slug"] = "Slug is already in use"
    cleaned["slug"] = slug

    name = _text(data.get("name")).strip()
    if not name:
        errors["name"] = "Name is required"
    elif len(name) > 120:
        errors["name"] = "Name must be at most 120 characters"
    cleaned["name"] = name

    description = _text(data.get("description")).strip()
    if len(description) > 2000:
        errors["description"] = "Description must be at most 2000 characters"
    cleaned["description"] = description

    protocol = _text(data.get("protocol")).strip().lower()
    if protocol not in PROTOCOLS:
        errors["protocol"] = f"Protocol must be one of: {', '.join(PROTOCOLS)}"
    cleaned["protocol"] = protocol

    core = _text(data.get("core")).strip().lower() or None
    if protocol in XRAY_PROTOCOLS:
        if core not in CORES:
            errors["core"] = f"Transport must be one of: {', '.join(CORES)}"
    elif protocol in SIMPLE_PROTOCOLS:
        if core is not None:
            errors["core"] = "SSH and NoobzVPN plans must not have a transport"
        core = None
    cleaned["core"] = core

    try:
        cleaned["duration_days"] = parse_int(
            data.get("duration_days"), field="Duration", minimum=1, maximum=3650
        )
    except ValueError as exc:
        errors["duration_days"] = str(exc)
        cleaned["duration_days"] = None

    quota_raw = data.get("quota_gb")
    quota_text = _text(quota_raw).strip()
    if protocol in XRAY_PROTOCOLS:
        try:
            cleaned["quota_gb"] = parse_int(
                quota_raw, field="Quota", minimum=1, maximum=1_000_000
            )
        except ValueError as exc:
            errors["quota_gb"] = str(exc)
            cleaned["quota_gb"] = None
    elif protocol in SIMPLE_PROTOCOLS:
        if quota_text:
            errors["quota_gb"] = "SSH and NoobzVPN plans must not have a quota"
        cleaned["quota_gb"] = None
    else:
        cleaned["quota_gb"] = None

    try:
        cleaned["ip_limit"] = parse_int(
            data.get("ip_limit", 1), field="IP limit", minimum=1, maximum=1000
        )
    except ValueError as exc:
        errors["ip_limit"] = str(exc)
        cleaned["ip_limit"] = None

    try:
        cleaned["price_idr"] = parse_int(
            data.get("price_idr"), field="Price", minimum=0, maximum=1_000_000_000
        )
    except ValueError as exc:
        errors["price_idr"] = str(exc)
        cleaned["price_idr"] = None

    try:
        cleaned["sort_order"] = parse_int(
            data.get("sort_order", 0),
            field="Sort order",
            required=False,
            default=0,
            minimum=-100_000,
            maximum=100_000,
        )
    except ValueError as exc:
        errors["sort_order"] = str(exc)
        cleaned["sort_order"] = 0

    cleaned["currency"] = "IDR"
    cleaned["active"] = parse_bool(data.get("active", False))

    if errors:
        raise ValidationError(errors)
    return cleaned


def create_product(conn: sqlite3.Connection, data: Mapping[str, Any]) -> int:
    product = validate_product(data, conn=conn)
    try:
        cursor = conn.execute(
            """
            INSERT INTO products
                (panel_id, slug, name, description, protocol, core,
                 duration_days, quota_gb, ip_limit, price_idr, currency,
                 active, sort_order)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                product["panel_id"],
                product["slug"],
                product["name"],
                product["description"],
                product["protocol"],
                product["core"],
                product["duration_days"],
                product["quota_gb"],
                product["ip_limit"],
                product["price_idr"],
                product["currency"],
                1 if product["active"] else 0,
                product["sort_order"],
            ),
        )
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "slug" in message:
            raise ValidationError({"slug": "Slug is already in use"}) from exc
        raise ValidationError({"form": "Product could not be saved"}) from exc
    return int(cursor.lastrowid)


def update_product(conn: sqlite3.Connection, product_id: int, data: Mapping[str, Any]) -> None:
    if get_product(conn, product_id) is None:
        raise LookupError(f"product {product_id} not found")
    product = validate_product(data, conn=conn, product_id=product_id)
    try:
        conn.execute(
            """
            UPDATE products
            SET panel_id = ?, slug = ?, name = ?, description = ?,
                protocol = ?, core = ?, duration_days = ?, quota_gb = ?,
                ip_limit = ?, price_idr = ?, currency = ?, active = ?,
                sort_order = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                product["panel_id"],
                product["slug"],
                product["name"],
                product["description"],
                product["protocol"],
                product["core"],
                product["duration_days"],
                product["quota_gb"],
                product["ip_limit"],
                product["price_idr"],
                product["currency"],
                1 if product["active"] else 0,
                product["sort_order"],
                product_id,
            ),
        )
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "slug" in message:
            raise ValidationError({"slug": "Slug is already in use"}) from exc
        raise ValidationError({"form": "Product could not be saved"}) from exc


def delete_product(conn: sqlite3.Connection, product_id: int) -> bool:
    if get_product(conn, product_id) is None:
        return False
    try:
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    except sqlite3.IntegrityError as exc:
        raise ValidationError(
            {"form": "Product is referenced by an order and cannot be deleted; deactivate it instead."}
        ) from exc
    return True


def get_product(conn: sqlite3.Connection, product_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()


def get_product_by_slug(
    conn: sqlite3.Connection, slug: str, *, active_only: bool = False
) -> sqlite3.Row | None:
    sql = "SELECT * FROM products WHERE slug = ?"
    if active_only:
        sql += " AND active = 1"
    return conn.execute(sql, (slug,)).fetchone()


def list_products(
    conn: sqlite3.Connection, *, active_only: bool = False, panel_id: int | None = None
) -> list[sqlite3.Row]:
    clauses: list[str] = []
    params: list[Any] = []
    if active_only:
        clauses.append("active = 1")
    if panel_id is not None:
        clauses.append("panel_id = ?")
        params.append(panel_id)
    sql = "SELECT * FROM products"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY sort_order, id"
    return list(conn.execute(sql, params))


def count_products(conn: sqlite3.Connection, *, active_only: bool = False) -> int:
    sql = "SELECT COUNT(*) AS n FROM products"
    if active_only:
        sql += " WHERE active = 1"
    return int(conn.execute(sql).fetchone()["n"])
