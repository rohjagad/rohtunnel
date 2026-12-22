"""Explicit seed for the first panel and (non-production) sample products."""

from __future__ import annotations

import sqlite3
from typing import Any

from .config import Config
from .panels import create_panel
from .products import create_product, get_product_by_slug

_XRAY_PROTOCOLS = (
    ("vless", "Vless"),
    ("vmess", "Vmess"),
    ("trojan", "Trojan"),
)
_XRAY_LOCATIONS = (
    ("sg", "SG", "Singapore"),
    ("id", "ID", "Indonesia"),
    ("mix", "MIX", "mixed SG/ID"),
)
_XRAY_PRICES = {
    100: {"sg": 5000, "id": 6000, "mix": 9000},
    200: {"sg": 8000, "id": 9000, "mix": 12000},
}
_XRAY_TIERS = {100: "Hemat", 200: "Standard"}


def _xray_products() -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    sort_order = 10
    for protocol, protocol_label in _XRAY_PROTOCOLS:
        for quota in (100, 200):
            tier = _XRAY_TIERS[quota]
            for loc_slug, loc_label, loc_name in _XRAY_LOCATIONS:
                addons = (
                    "+100 GB IDR 2.000, +200 GB IDR 4.000, +1 IP IDR 2.000, +2 IP IDR 4.000"
                    if quota == 200
                    else "+1 IP IDR 2.000, +2 IP IDR 4.000"
                )
                if loc_slug == "mix":
                    half = quota // 2
                    quota_text = (
                        f"{quota} GB total quota split evenly between Indonesia (ID) and "
                        f"Singapore (SG) ({half} GB ID + {half} GB SG), 2 IP limit"
                    )
                else:
                    quota_text = f"{quota} GB quota, 2 IP limit, {loc_name} location"
                products.append(
                    {
                        "slug": f"{protocol}-{quota}gb-{loc_slug}",
                        "name": f"{protocol_label} {tier} {loc_label}",
                        "description": (
                            f"{protocol_label} {tier} over WebSocket (XRAY), "
                            f"{quota_text}. 30 days. "
                            f"Eligible add-ons: {addons}."
                        ),
                        "protocol": protocol,
                        "core": "ws",
                        "duration_days": 30,
                        "quota_gb": quota,
                        "ip_limit": 2,
                        "price_idr": _XRAY_PRICES[quota][loc_slug],
                        "active": True,
                        "sort_order": sort_order,
                    }
                )
                sort_order += 10
    return products


SAMPLE_PRODUCTS: tuple[dict[str, Any], ...] = tuple(
    _xray_products()
    + [
        {
            "slug": "ssh-2ip-sg",
            "name": "SSH Standard SG",
            "description": (
                "SSH Standard account, 2 IP limit, Singapore (SG) location. 30 days. "
                "Eligible add-ons: +1 IP IDR 2.000, +2 IP IDR 4.000."
            ),
            "protocol": "ssh",
            "core": "",
            "duration_days": 30,
            "quota_gb": "",
            "ip_limit": 2,
            "price_idr": 6000,
            "active": True,
            "sort_order": 190,
        },
        {
            "slug": "ssh-2ip-id",
            "name": "SSH Standard ID",
            "description": (
                "SSH Standard account, 2 IP limit, Indonesia (ID) location. 30 days. "
                "Eligible add-ons: +1 IP IDR 2.000, +2 IP IDR 4.000."
            ),
            "protocol": "ssh",
            "core": "",
            "duration_days": 30,
            "quota_gb": "",
            "ip_limit": 2,
            "price_idr": 7000,
            "active": True,
            "sort_order": 200,
        },
    ]
)


class SeedError(ValueError):
    pass


def seed(
    conn: sqlite3.Connection,
    config: Config,
    *,
    samples: bool = False,
    panel_name: str = "default",
) -> dict[str, Any]:
    """Seed the configured panel and optionally development sample products.

    The seed is explicit (never run by ``serve``). Sample products carry
    sample prices and are refused in production.
    """
    if samples and config.env == "production":
        raise SeedError("sample products cannot be seeded in production; create real plans in admin")

    result: dict[str, Any] = {
        "panel": "exists",
        "panel_id": None,
        "products_created": [],
        "products_skipped": [],
    }
    panel_name = panel_name.strip()
    if not panel_name:
        raise SeedError("panel name must not be empty")

    existing = conn.execute("SELECT id FROM panels WHERE name = ?", (panel_name,)).fetchone()
    if existing is not None:
        panel_id = int(existing["id"])
    else:
        panel_id = create_panel(
            conn,
            {
                "name": panel_name,
                "base_url": config.panel_base_url,
                "token_file": str(config.panel_token_file),
                "active": True,
            },
        )
        result["panel"] = "created"
    result["panel_id"] = panel_id

    if samples:
        for sample in SAMPLE_PRODUCTS:
            if get_product_by_slug(conn, sample["slug"]) is not None:
                result["products_skipped"].append(sample["slug"])
                continue
            payload = dict(sample)
            payload["panel_id"] = panel_id
            create_product(conn, payload)
            result["products_created"].append(sample["slug"])
    return result
