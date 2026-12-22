from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from rohtunnel.db import init_db
from rohtunnel.panels import (
    PanelClient,
    PanelError,
    create_panel,
    delete_panel,
    get_panel,
    list_panels,
    ping_panel,
    token_file_status,
    update_panel,
)
from rohtunnel.products import (
    create_product,
    delete_product,
    get_product,
    get_product_by_slug,
    list_products,
    update_product,
)
from rohtunnel.validation import ValidationError


def _product(panel_id: int = 1, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "panel_id": panel_id,
        "name": "SSH 30 Days",
        "slug": "ssh-30d",
        "description": "SSH plan",
        "protocol": "ssh",
        "core": "",
        "duration_days": "30",
        "quota_gb": "",
        "ip_limit": "1",
        "price_idr": "15000",
        "sort_order": "10",
        "active": "1",
    }
    data.update(overrides)
    return data


def _panel(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "primary",
        "base_url": "http://127.0.0.1:9000/",
        "token_file": "~/panel-token",
        "active": "1",
    }
    data.update(overrides)
    return data


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.db_path = self.root / "store.sqlite3"
        self.conn, _ = init_db(self.db_path)
        self.panel_id = create_panel(self.conn, _panel())

    def tearDown(self) -> None:
        self.conn.close()
        self.tempdir.cleanup()

    def test_panel_validation_and_crud(self) -> None:
        row = get_panel(self.conn, self.panel_id)
        self.assertEqual(row["name"], "primary")
        self.assertEqual(row["base_url"], "http://127.0.0.1:9000")
        self.assertTrue(str(row["token_file"]).endswith("panel-token"))
        self.assertEqual([p["id"] for p in list_panels(self.conn)], [self.panel_id])

        cases = [
            ({"name": ""}, "name"),
            ({"name": "primary"}, "name"),
            ({"base_url": "ftp://example.com"}, "base_url"),
            ({"base_url": "http://user:pass@example.com"}, "base_url"),
            ({"base_url": "http://example.com?x=1"}, "base_url"),
            ({"token_file": ""}, "token_file"),
        ]
        for overrides, field in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValidationError) as ctx:
                    create_panel(self.conn, _panel(**overrides))
                self.assertIn(field, ctx.exception.errors)

        update_panel(
            self.conn,
            self.panel_id,
            _panel(name="renamed", base_url="https://vpn.example.com/api"),
        )
        row = get_panel(self.conn, self.panel_id)
        self.assertEqual(row["name"], "renamed")
        self.assertEqual(row["base_url"], "https://vpn.example.com/api")

        other_id = create_panel(self.conn, _panel(name="other", active=""))
        self.assertFalse(get_panel(self.conn, other_id)["active"])
        self.assertTrue(delete_panel(self.conn, other_id))
        self.assertIsNone(get_panel(self.conn, other_id))
        self.assertFalse(delete_panel(self.conn, other_id))

    def test_token_file_status(self) -> None:
        self.assertEqual(token_file_status(self.root / "missing"), "missing")
        path = self.root / "token"
        path.write_text("tok\n", encoding="utf-8")
        os.chmod(path, 0o644)
        self.assertEqual(token_file_status(path), "insecure")
        os.chmod(path, 0o600)
        self.assertEqual(token_file_status(path), "ok")
        path.write_text("", encoding="utf-8")
        self.assertEqual(token_file_status(path), "empty")
        self.assertEqual(token_file_status(self.root), "not_file")

    def test_product_create_list_update_delete(self) -> None:
        product_id = create_product(self.conn, _product(self.panel_id))
        row = get_product(self.conn, product_id)
        self.assertEqual(row["slug"], "ssh-30d")
        self.assertEqual(row["price_idr"], 15000)
        self.assertEqual(row["currency"], "IDR")
        self.assertIsNone(row["core"])
        self.assertIsNone(row["quota_gb"])
        self.assertEqual(row["active"], 1)
        self.assertEqual(get_product_by_slug(self.conn, "ssh-30d")["id"], product_id)

        xray_id = create_product(
            self.conn,
            _product(
                self.panel_id,
                name="VLESS WS",
                slug="vless-ws",
                protocol="vless",
                core="ws",
                quota_gb="50",
                price_idr="25000",
                sort_order="5",
                active="",
            ),
        )
        all_products = list_products(self.conn)
        self.assertEqual([p["id"] for p in all_products], [xray_id, product_id])
        active = list_products(self.conn, active_only=True)
        self.assertEqual([p["id"] for p in active], [product_id])
        self.assertIsNone(get_product_by_slug(self.conn, "vless-ws", active_only=True))

        update_product(
            self.conn,
            product_id,
            _product(
                self.panel_id,
                name="SSH 60 Days",
                slug="ssh-30d",
                duration_days="60",
                price_idr="20000",
            ),
        )
        row = get_product(self.conn, product_id)
        self.assertEqual(row["name"], "SSH 60 Days")
        self.assertEqual(row["duration_days"], 60)
        self.assertEqual(row["price_idr"], 20000)

        self.assertTrue(delete_product(self.conn, product_id))
        self.assertIsNone(get_product(self.conn, product_id))
        self.assertFalse(delete_product(self.conn, product_id))

    def test_product_validation_matrix(self) -> None:
        cases = [
            (_product(protocol="ssh", core="ws"), "core"),
            (_product(protocol="noobz", core="grpc"), "core"),
            (_product(protocol="vless", core=""), "core"),
            (_product(protocol="vless", core="ws", quota_gb=""), "quota_gb"),
            (_product(protocol="ssh", quota_gb="50"), "quota_gb"),
            (_product(protocol="wireguard"), "protocol"),
            (_product(slug="Bad Slug"), "slug"),
            (_product(duration_days="0"), "duration_days"),
            (_product(duration_days="abc"), "duration_days"),
            (_product(price_idr="-1"), "price_idr"),
            (_product(price_idr="15.5"), "price_idr"),
            (_product(ip_limit="0"), "ip_limit"),
            (_product(panel_id="999"), "panel_id"),
            (_product(name=""), "name"),
        ]
        for data, field in cases:
            with self.subTest(data=data):
                with self.assertRaises(ValidationError) as ctx:
                    create_product(self.conn, data)
                self.assertIn(field, ctx.exception.errors)

    def test_duplicate_slug_rejected_on_create_and_update(self) -> None:
        first = create_product(self.conn, _product(self.panel_id))
        second = create_product(
            self.conn, _product(self.panel_id, slug="ssh-60d", name="SSH 60")
        )
        with self.assertRaises(ValidationError) as ctx:
            create_product(self.conn, _product(self.panel_id, slug="ssh-30d"))
        self.assertIn("slug", ctx.exception.errors)
        with self.assertRaises(ValidationError) as ctx:
            update_product(self.conn, second, _product(self.panel_id, slug="ssh-30d"))
        self.assertIn("slug", ctx.exception.errors)
        self.assertEqual(get_product(self.conn, first)["slug"], "ssh-30d")

    def test_delete_referenced_product_or_panel_rejected(self) -> None:
        product_id = create_product(self.conn, _product(self.panel_id))
        self.conn.execute(
            """
            INSERT INTO orders
                (public_id, panel_id, product_id, product_snapshot,
                 customer_name, customer_email, amount_idr)
            VALUES ('FN-1', ?, ?, '{}', 'Customer', 'c@example.com', 15000)
            """,
            (self.panel_id, product_id),
        )
        with self.assertRaises(ValidationError):
            delete_product(self.conn, product_id)
        with self.assertRaises(ValidationError):
            delete_panel(self.conn, self.panel_id)

    def test_delete_referenced_panel_rejected_when_product_exists(self) -> None:
        create_product(self.conn, _product(self.panel_id))
        with self.assertRaises(ValidationError) as ctx:
            delete_panel(self.conn, self.panel_id)
        self.assertIn("form", ctx.exception.errors)


class _FakePanelServer:
    def __init__(self, response: tuple[int, bytes, str], *, delay: float = 0.0):
        self.response = response
        self.delay = delay
        self.calls: list[tuple[str, str | None]] = []

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                outer.calls.append((self.path, self.headers.get("Authorization")))
                if outer.delay:
                    time.sleep(outer.delay)
                status, body, content_type = outer.response
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> "_FakePanelServer":
        self.thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class PanelClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.token_file = self.root / "panel-token"
        self.token = "panel-token-value-123"
        self.token_file.write_text(self.token + "\n", encoding="utf-8")
        os.chmod(self.token_file, 0o600)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_ping_success_sends_raw_authorization(self) -> None:
        with _FakePanelServer(
            (200, json.dumps({"status": "success", "version": "1.0"}).encode(), "application/json")
        ) as panel:
            client = PanelClient(panel.url, self.token_file, timeout=2)
            result = client.ping()
        self.assertEqual(result["status"], "success")
        self.assertEqual(panel.calls, [("/ping", self.token)])

    def test_ping_domain_error_redacts_token(self) -> None:
        body = json.dumps({"status": "error", "message": f"rejected {self.token}"}).encode()
        with _FakePanelServer((200, body, "application/json")) as panel:
            client = PanelClient(panel.url, self.token_file, timeout=2)
            with self.assertRaises(PanelError) as ctx:
                client.ping()
        self.assertEqual(ctx.exception.kind, "domain")
        self.assertNotIn(self.token, str(ctx.exception))

    def test_ping_http_401_and_500_classification(self) -> None:
        body = json.dumps({"error": f"bad auth {self.token}"}).encode()
        with _FakePanelServer((401, body, "application/json")) as panel:
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.token_file, timeout=2).ping()
        self.assertEqual(ctx.exception.kind, "auth")
        self.assertEqual(ctx.exception.status, 401)
        self.assertNotIn(self.token, str(ctx.exception))

        with _FakePanelServer((500, b'{"error":"crash"}', "application/json")) as panel:
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.token_file, timeout=2).ping()
        self.assertEqual(ctx.exception.kind, "server")

    def test_ping_non_json_rejected(self) -> None:
        with _FakePanelServer((200, b"<html>broken</html>", "text/html")) as panel:
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.token_file, timeout=2).ping()
        self.assertEqual(ctx.exception.kind, "invalid_response")

    def test_ping_timeout_classified_as_network(self) -> None:
        with _FakePanelServer(
            (200, b'{"status":"success"}', "application/json"), delay=0.25
        ) as panel:
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.token_file, timeout=0.05).ping()
        self.assertEqual(ctx.exception.kind, "network")

    def test_insecure_or_missing_token_file_rejected(self) -> None:
        with _FakePanelServer((200, b'{"status":"success"}', "application/json")) as panel:
            os.chmod(self.token_file, 0o644)
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.token_file, timeout=2).ping()
            self.assertEqual(ctx.exception.kind, "config")
            os.chmod(self.token_file, 0o600)
            with self.assertRaises(PanelError) as ctx:
                PanelClient(panel.url, self.root / "missing", timeout=2).ping()
            self.assertEqual(ctx.exception.kind, "config")

    def test_ping_panel_helper(self) -> None:
        with _FakePanelServer(
            (200, b'{"status":"success"}', "application/json")
        ) as panel:
            ok, message = ping_panel(
                {"base_url": panel.url, "token_file": str(self.token_file)}, timeout=2
            )
        self.assertTrue(ok)
        self.assertEqual(message, "ok")

        ok, message = ping_panel(
            {"base_url": "http://127.0.0.1:1", "token_file": str(self.token_file)}, timeout=0.2
        )
        self.assertFalse(ok)
        self.assertNotIn(self.token, message)


if __name__ == "__main__":
    unittest.main()
