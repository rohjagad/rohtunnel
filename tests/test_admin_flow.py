from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlencode

from rohtunnel.auth import SESSION_COOKIE, hash_password
from rohtunnel.config import Config
from rohtunnel.db import connect as db_connect, init_db
from rohtunnel.panels import create_panel
from rohtunnel.products import create_product
from rohtunnel.server import create_server

CSRF_RE = re.compile(r'name="_csrf" value="([^"]+)"')


class ClientResponse:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str, default: str = "") -> str:
        lowered = name.lower()
        for key, value in self.headers:
            if key.lower() == lowered:
                return value
        return default

    def headers_all(self, name: str) -> list[str]:
        lowered = name.lower()
        return [value for key, value in self.headers if key.lower() == lowered]

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class HttpClient:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.cookies: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        form: dict[str, str] | None = None,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> ClientResponse:
        request_headers = dict(headers or {})
        if form is not None:
            body = urlencode(form).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        if self.cookies:
            request_headers["Cookie"] = "; ".join(
                f"{key}={value}" for key, value in self.cookies.items()
            )
        connection = http.client.HTTPConnection(self.host, self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            status = response.status
            response_headers = response.getheaders()
            response_body = response.read()
        finally:
            connection.close()
        for key, value in response_headers:
            if key.lower() != "set-cookie":
                continue
            cookie: SimpleCookie[str] = SimpleCookie()
            cookie.load(value)
            for name, morsel in cookie.items():
                max_age = morsel["max-age"]
                if morsel.value == "" or max_age == "0":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value
        return ClientResponse(status, response_headers, response_body)

    def get(self, path: str, **kwargs: object) -> ClientResponse:
        return self.request("GET", path, **kwargs)  # type: ignore[arg-type]

    def post(self, path: str, **kwargs: object) -> ClientResponse:
        return self.request("POST", path, **kwargs)  # type: ignore[arg-type]

    def post_form(self, path: str, form: dict[str, str]) -> ClientResponse:
        return self.request("POST", path, form=form)


class _FakePanel:
    def __init__(self, token: str):
        self.token = token
        self.calls: list[tuple[str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                outer.calls.append((self.path, self.headers.get("Authorization")))
                body = json.dumps({"status": "success"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> "_FakePanel":
        self.thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class AdminFlowTests(unittest.TestCase):
    password = "correct-horse-battery"
    password_hash = hash_password(password)

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.db_path = self.root / "store.sqlite3"
        conn, _ = init_db(self.db_path)
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, role) VALUES (?, ?, ?)",
            ("admin", self.password_hash, "owner"),
        )
        conn.close()
        self.token_file = self.root / "panel-token"
        self.panel_token = "test-panel-token-value"
        self.token_file.write_text(self.panel_token + "\n", encoding="utf-8")
        os.chmod(self.token_file, 0o600)
        self.config = Config(
            env="development",
            base_url="http://127.0.0.1:0",
            bind="127.0.0.1",
            port=0,
            db_path=self.db_path,
            backup_dir=self.root / "backups",
            panel_token_file=self.token_file,
        )
        self.server = create_server(self.config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.client = HttpClient(str(host), int(port))

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tempdir.cleanup()

    def _db(self) -> sqlite3.Connection:
        return db_connect(self.db_path)

    def _login(self) -> tuple[HttpClient, str]:
        response = self.client.post_form(
            "/admin/login", {"username": "admin", "password": self.password}
        )
        self.assertEqual(response.status, 303, response.text)
        self.assertEqual(response.header("Location"), "/admin")
        assert SESSION_COOKIE in self.client.cookies
        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status, 200)
        match = CSRF_RE.search(dashboard.text)
        self.assertIsNotNone(match, "csrf token missing from admin dashboard")
        return self.client, match.group(1)

    # ---------------------------------------------------------------- public
    def test_storefront_and_plan_render_from_db_with_escaping(self) -> None:
        empty = self.client.get("/")
        self.assertEqual(empty.status, 200)
        self.assertIn("No plans are on sale yet.", empty.text)

        conn = self._db()
        try:
            panel_id = create_panel(
                conn,
                {
                    "name": "local",
                    "base_url": "http://127.0.0.1:9000",
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            create_product(
                conn,
                {
                    "panel_id": panel_id,
                    "name": '<script>alert("xss")</script> SSH',
                    "slug": "ssh-30d",
                    "description": "Shell access",
                    "protocol": "ssh",
                    "core": "",
                    "duration_days": "30",
                    "quota_gb": "",
                    "ip_limit": "1",
                    "price_idr": "15000",
                    "sort_order": "1",
                    "active": "1",
                },
            )
            create_product(
                conn,
                {
                    "panel_id": panel_id,
                    "name": "Hidden Plan",
                    "slug": "hidden",
                    "description": "Not on sale",
                    "protocol": "ssh",
                    "core": "",
                    "duration_days": "30",
                    "quota_gb": "",
                    "ip_limit": "1",
                    "price_idr": "9999",
                    "active": "",
                },
            )
            create_product(
                conn,
                {
                    "panel_id": panel_id,
                    "name": "VLESS WS",
                    "slug": "vless-ws",
                    "description": "Fast",
                    "protocol": "vless",
                    "core": "ws",
                    "duration_days": "30",
                    "quota_gb": "50",
                    "ip_limit": "2",
                    "price_idr": "25000",
                    "active": "1",
                },
            )
        finally:
            conn.close()

        response = self.client.get("/", headers={"X-Request-Id": "req-test-123"})
        self.assertEqual(response.status, 200)
        self.assertNotIn('<script>alert("xss")</script>', response.text)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; SSH", response.text)
        self.assertIn('<div class="grid">', response.text)
        self.assertNotIn("linear-gradient", response.text)
        self.assertIn('class="plan-section addons"', response.text)
        self.assertIn('<h2 id="plans-addons">Add-ons</h2>', response.text)
        self.assertIn("Add-ons", response.text)
        self.assertIn("add 100GB for IDR 2.000", response.text)
        self.assertIn("add 2 IP for IDR 4.000", response.text)
        self.assertIn("IDR 15.000", response.text)
        self.assertIn("IDR 25.000", response.text)
        self.assertIn(">XRAY</span>", response.text)
        self.assertNotIn("XRAY · WebSocket", response.text)
        self.assertIn("VLESS WS", response.text)
        self.assertIn('<span class="tag proto-vless">Vless</span>', response.text)
        self.assertNotIn("Hidden Plan", response.text)
        self.assertEqual(response.header("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.header("Referrer-Policy"), "no-referrer")
        self.assertEqual(response.header("X-Request-Id"), "req-test-123")
        self.assertIn("default-src 'none'", response.header("Content-Security-Policy"))
        self.assertIn("form-action 'self'", response.header("Content-Security-Policy"))
        self.assertEqual(response.header("Cache-Control"), "no-store")

        plan = self.client.get("/p/ssh-30d")
        self.assertEqual(plan.status, 200)
        self.assertIn("Shell access", plan.text)
        self.assertIn("IDR 15.000", plan.text)
        self.assertIn("30 days", plan.text)
        self.assertIn("No quota limit", plan.text)
        self.assertIn("&lt;script&gt;", plan.text)

        xray_plan = self.client.get("/p/vless-ws")
        self.assertEqual(xray_plan.status, 200)
        self.assertIn("50 GB", xray_plan.text)
        self.assertIn(">XRAY</span>", xray_plan.text)
        self.assertNotIn("XRAY · WebSocket", xray_plan.text)
        self.assertIn("VLESS WS", xray_plan.text)
        self.assertIn('<span class="tag proto-vless">Vless</span>', xray_plan.text)

        self.assertEqual(self.client.get("/p/hidden").status, 404)
        self.assertEqual(self.client.get("/p/does-not-exist").status, 404)

    def test_location_flags_in_cards_and_plan_pages(self) -> None:
        conn = self._db()
        try:
            panel_id = create_panel(
                conn,
                {
                    "name": "local",
                    "base_url": "http://127.0.0.1:9000",
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            for slug, name in (
                ("vless-100gb-sg", "Vless Hemat SG"),
                ("vless-100gb-id", "Vless Hemat ID"),
                ("vless-100gb-mix", "Vless Hemat MIX"),
            ):
                create_product(
                    conn,
                    {
                        "panel_id": panel_id,
                        "name": name,
                        "slug": slug,
                        "description": "Flag test",
                        "protocol": "vless",
                        "core": "ws",
                        "duration_days": "30",
                        "quota_gb": "100",
                        "ip_limit": "2",
                        "price_idr": "5000",
                        "sort_order": "1",
                        "active": "1",
                    },
                )
            create_product(
                conn,
                {
                    "panel_id": panel_id,
                    "name": "SSH Plain",
                    "slug": "ssh-30d",
                    "description": "No location",
                    "protocol": "ssh",
                    "core": "",
                    "duration_days": "30",
                    "quota_gb": "",
                    "ip_limit": "1",
                    "price_idr": "15000",
                    "sort_order": "2",
                    "active": "1",
                },
            )
        finally:
            conn.close()

        home = self.client.get("/")
        self.assertEqual(home.status, 200)
        self.assertIn('title="Singapore"', home.text)
        self.assertIn('title="Indonesia"', home.text)
        self.assertIn('title="Mixed SG/ID"', home.text)
        self.assertEqual(home.text.count('<span class="flag"'), 4)

        sg_plan = self.client.get("/p/vless-100gb-sg")
        self.assertIn('aria-label="Location: Singapore"', sg_plan.text)
        id_plan = self.client.get("/p/vless-100gb-id")
        self.assertIn('aria-label="Location: Indonesia"', id_plan.text)
        mix_plan = self.client.get("/p/vless-100gb-mix")
        self.assertIn('aria-label="Location: mixed SG/ID"', mix_plan.text)
        self.assertIn("50 GB ID + 50 GB SG", mix_plan.text)
        no_flag_plan = self.client.get("/p/ssh-30d")
        self.assertEqual(no_flag_plan.status, 200)
        self.assertNotIn('class="flags"', no_flag_plan.text)

    def test_storefront_sections_for_hemat_standard_and_ssh(self) -> None:
        conn = self._db()
        try:
            panel_id = create_panel(
                conn,
                {
                    "name": "local",
                    "base_url": "http://127.0.0.1:9000",
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            products = (
                ("trojan-100gb-id", "Trojan Hemat ID", "trojan", 100, "9000"),
                ("vmess-100gb-sg", "Vmess Hemat SG", "vmess", 100, "5000"),
                ("vless-200gb-sg", "Vless Standard SG", "vless", 200, "8000"),
                ("ssh-2ip-id", "SSH Standard ID", "ssh", "", "7000"),
            )
            for slug, name, protocol, quota, price in products:
                create_product(
                    conn,
                    {
                        "panel_id": panel_id,
                        "name": name,
                        "slug": slug,
                        "description": "Section test",
                        "protocol": protocol,
                        "core": "" if protocol == "ssh" else "ws",
                        "duration_days": "30",
                        "quota_gb": str(quota),
                        "ip_limit": "2",
                        "price_idr": price,
                        "active": "1",
                    },
                )
        finally:
            conn.close()

        home = self.client.get("/")
        self.assertEqual(home.status, 200)
        anchors = ("plans-hemat", "plans-standard", "plans-ssh")
        for anchor in anchors:
            self.assertIn(f'id="{anchor}"', home.text)
        positions = [home.text.index(f'id="{anchor}"') for anchor in anchors]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(home.text.index('id="plans-hemat"'), home.text.index("Trojan Hemat ID"))
        self.assertLess(home.text.index("Trojan Hemat ID"), home.text.index('id="plans-standard"'))
        self.assertLess(home.text.index('id="plans-standard"'), home.text.index("Vless Standard SG"))
        self.assertLess(home.text.index("Vless Standard SG"), home.text.index('id="plans-ssh"'))
        self.assertLess(home.text.index('id="plans-ssh"'), home.text.index("SSH Standard ID"))
        self.assertIn("plan-section hemat", home.text)
        self.assertIn("plan-section standard", home.text)
        self.assertIn("plan-section ssh", home.text)
        self.assertIn(".plan-section { margin-top: 42px; padding-top: 34px;", home.text)
        self.assertIn('<h2 id="plans-addons">Add-ons</h2>', home.text)
        self.assertIn('class="addon-card"', home.text)
        self.assertIn(".tag.proto-vless", home.text)
        self.assertIn(".tag.proto-vmess", home.text)
        self.assertIn(".tag.proto-trojan { background: #103743; color: #67e8f9; }", home.text)
        self.assertIn('<span class="tag proto-vless">Vless</span>', home.text)
        self.assertIn('<span class="tag proto-vmess">Vmess</span>', home.text)
        self.assertIn('<span class="tag proto-trojan">Trojan</span>', home.text)
        self.assertNotIn("proto-ssh", home.text)
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", home.text)
        self.assertIn("@media (max-width: 780px)", home.text)
        self.assertEqual(self.client.get("/nope").status, 404)
        wrong_method = self.client.post("/")
        self.assertEqual(wrong_method.status, 405)
        self.assertIn("GET", wrong_method.header("Allow"))
        self.assertIn("HEAD", wrong_method.header("Allow"))
        head = self.client.request("HEAD", "/")
        self.assertEqual(head.status, 200)
        self.assertEqual(head.body, b"")
        self.assertGreater(int(head.header("Content-Length")), 0)

    def test_hamburger_menu_and_language_switcher(self) -> None:
        conn = self._db()
        try:
            panel_id = create_panel(
                conn,
                {
                    "name": "local",
                    "base_url": "http://127.0.0.1:9000",
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            create_product(
                conn,
                {
                    "panel_id": panel_id,
                    "name": "SSH Standard SG",
                    "slug": "ssh-standard-sg",
                    "description": "Shell access",
                    "protocol": "ssh",
                    "core": "",
                    "duration_days": "30",
                    "quota_gb": "",
                    "ip_limit": "2",
                    "price_idr": "6000",
                    "active": "1",
                },
            )
        finally:
            conn.close()

        home = self.client.get("/")
        self.assertEqual(home.status, 200)
        self.assertIn('<html lang="en">', home.text)
        self.assertIn('class="lang-menu"', home.text)
        self.assertIn('class="nav-menu"', home.text)
        self.assertIn('class="menu-toggle"', home.text)
        self.assertIn('aria-label="Choose language"', home.text)
        self.assertIn('aria-label="Open menu"', home.text)
        self.assertLess(
            home.text.index('class="lang-menu"'), home.text.index('class="nav-menu"')
        )
        menu_start = home.text.index('<nav class="menu-panel"')
        menu_end = home.text.index("</nav>", menu_start)
        menu_html = home.text[menu_start:menu_end]
        self.assertIn('<a href="/">Plans</a>', menu_html)
        self.assertIn('<a href="/admin/login">Admin</a>', menu_html)
        self.assertNotIn("/admin/products", menu_html)
        self.assertIn('href="/lang/en"', home.text)
        self.assertIn('href="/lang/id"', home.text)
        self.assertIn(">English</a>", home.text)
        self.assertIn(">Indonesia</a>", home.text)

        switch = self.client.get("/lang/id?next=/")
        self.assertEqual(switch.status, 303)
        self.assertEqual(switch.header("Location"), "/")
        cookie_headers = " ".join(switch.headers_all("Set-Cookie"))
        self.assertIn("rohtunnel_lang=id", cookie_headers)
        self.assertIn("HttpOnly", cookie_headers)
        self.assertIn("SameSite=Lax", cookie_headers)
        self.assertIn("Max-Age=31536000", cookie_headers)

        indonesian = self.client.get("/")
        self.assertEqual(indonesian.status, 200)
        self.assertIn('<html lang="id">', indonesian.text)
        self.assertIn(">Indonesia</span>", indonesian.text)
        self.assertIn("Buka menu", indonesian.text)
        self.assertIn("Pilih bahasa", indonesian.text)
        self.assertIn(">Paket</a>", indonesian.text)
        self.assertIn(">Admin</a>", indonesian.text)
        self.assertIn(">Tambahan</h2>", indonesian.text)
        self.assertIn("Lihat paket", indonesian.text)
        self.assertIn("30 hari", indonesian.text)
        self.assertNotIn("View plan", indonesian.text)

        plan = self.client.get("/p/ssh-standard-sg")
        self.assertEqual(plan.status, 200)
        self.assertIn("Semua paket", plan.text)
        self.assertIn("Kembali ke paket", plan.text)
        self.assertIn("Durasi", plan.text)
        self.assertIn("Kuota", plan.text)
        self.assertIn("Batas IP", plan.text)
        self.assertIn("perangkat", plan.text)

        referer_switch = self.client.get(
            "/lang/en", headers={"Referer": "http://127.0.0.1/p/ssh-standard-sg"}
        )
        self.assertEqual(referer_switch.status, 303)
        self.assertEqual(referer_switch.header("Location"), "/p/ssh-standard-sg")
        english_again = self.client.get("/")
        self.assertIn('<html lang="en">', english_again.text)
        self.assertIn("View plan", english_again.text)
        self.assertNotIn("Lihat paket", english_again.text)

        for unsafe in (
            "/lang/id?next=https%3A%2F%2Fevil.example%2F",
            "/lang/id?next=%2F%2Fevil.example",
            "/lang/id?next=%2F%5Cevil.example",
        ):
            blocked = self.client.get(unsafe)
            self.assertEqual(blocked.status, 303)
            self.assertEqual(blocked.header("Location"), "/")
        self.assertEqual(self.client.get("/lang/fr").status, 404)

        # Admin pages stay English and drop the public language menu.
        self.client.cookies["rohtunnel_lang"] = "id"
        _client, _csrf = self._login()
        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status, 200)
        self.assertIn('<html lang="en">', dashboard.text)
        self.assertNotIn('class="lang-menu"', dashboard.text)
        self.assertIn('class="nav-menu"', dashboard.text)
        admin_menu_start = dashboard.text.index('<nav class="menu-panel"')
        admin_menu_end = dashboard.text.index("</nav>", admin_menu_start)
        admin_menu = dashboard.text[admin_menu_start:admin_menu_end]
        self.assertIn(">Dashboard</a>", admin_menu)
        self.assertIn(">Products</a>", admin_menu)
        self.assertIn(">Panels</a>", admin_menu)
        self.assertIn(">Storefront</a>", admin_menu)
        self.assertIn(">Log out</button>", admin_menu)

    # ------------------------------------------------------------ admin flow
    def test_admin_login_logout_csrf_and_crud(self) -> None:
        response = self.client.get("/admin")
        self.assertEqual(response.status, 303)
        self.assertEqual(response.header("Location"), "/admin/login")

        login_page = self.client.get("/admin/login")
        self.assertEqual(login_page.status, 200)
        self.assertIn("Sign in", login_page.text)

        bad_login = self.client.post_form(
            "/admin/login", {"username": "admin", "password": "wrong-password"}
        )
        self.assertEqual(bad_login.status, 401)
        self.assertIn("Invalid username or password.", bad_login.text)
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)

        with _FakePanel(self.panel_token) as panel:
            client, csrf = self._login()
            dashboard = client.get("/admin")
            self.assertEqual(dashboard.status, 200)
            self.assertIn("Dashboard", dashboard.text)
            self.assertIn("admin", dashboard.text)
            self.assertIn('name="robots" content="noindex"', dashboard.text)

            # Missing CSRF is rejected and writes nothing.
            no_csrf = client.post_form(
                "/admin/panels/new",
                {
                    "name": "local",
                    "base_url": panel.url,
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            self.assertEqual(no_csrf.status, 403)
            conn = self._db()
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM panels").fetchone()[0], 0)
            finally:
                conn.close()

            # Validation errors re-render the form with a 400.
            bad_panel = client.post_form(
                "/admin/panels/new",
                {
                    "_csrf": csrf,
                    "name": "",
                    "base_url": "ftp://bad",
                    "token_file": "",
                    "active": "1",
                },
            )
            self.assertEqual(bad_panel.status, 400)
            self.assertIn("Name is required", bad_panel.text)
            self.assertIn("Base URL must be", bad_panel.text)

            created_panel = client.post_form(
                "/admin/panels/new",
                {
                    "_csrf": csrf,
                    "name": "local",
                    "base_url": panel.url,
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            self.assertEqual(created_panel.status, 303)
            self.assertEqual(created_panel.header("Location"), "/admin/panels?code=created")
            panels_page = client.get("/admin/panels?code=created")
            self.assertEqual(panels_page.status, 200)
            self.assertIn("Panel created.", panels_page.text)
            self.assertIn(panel.url, panels_page.text)

            conn = self._db()
            try:
                panel_row = conn.execute("SELECT * FROM panels").fetchone()
                panel_id = int(panel_row["id"])
            finally:
                conn.close()

            # Panel ping uses the server-side client and records the auth header.
            ping = client.post_form(f"/admin/panels/{panel_id}/ping", {"_csrf": csrf})
            self.assertEqual(ping.status, 303)
            self.assertEqual(ping.header("Location"), "/admin/panels?ping=ok")
            self.assertEqual(panel.calls, [("/ping", self.panel_token)])
            self.assertIn("Panel ping succeeded.", client.get("/admin/panels?ping=ok").text)

            # Create an invalid product (vless without core/quota) -> 400.
            bad_product = client.post_form(
                "/admin/products/new",
                {
                    "_csrf": csrf,
                    "panel_id": str(panel_id),
                    "name": "Bad VLESS",
                    "slug": "bad-vless",
                    "description": "",
                    "protocol": "vless",
                    "core": "",
                    "duration_days": "30",
                    "quota_gb": "50",
                    "ip_limit": "1",
                    "price_idr": "25000",
                    "sort_order": "0",
                },
            )
            self.assertEqual(bad_product.status, 400)
            self.assertIn("Transport must be one of", bad_product.text)

            created_product = client.post_form(
                "/admin/products/new",
                {
                    "_csrf": csrf,
                    "panel_id": str(panel_id),
                    "name": "VLESS WS 30 Days",
                    "slug": "vless-ws",
                    "description": "Fast route",
                    "protocol": "vless",
                    "core": "ws",
                    "duration_days": "30",
                    "quota_gb": "50",
                    "ip_limit": "2",
                    "price_idr": "25000",
                    "sort_order": "5",
                    "active": "1",
                },
            )
            self.assertEqual(created_product.status, 303)
            self.assertEqual(created_product.header("Location"), "/admin/products?code=created")
            products_page = client.get("/admin/products?code=created")
            self.assertEqual(products_page.status, 200)
            self.assertIn("Product created.", products_page.text)
            self.assertIn("VLESS WS 30 Days", products_page.text)

            storefront = client.get("/")
            self.assertIn("VLESS WS 30 Days", storefront.text)
            self.assertIn("IDR 25.000", storefront.text)

            conn = self._db()
            try:
                product_id = int(conn.execute("SELECT id FROM products").fetchone()["id"])
            finally:
                conn.close()

            edit_page = client.get(f"/admin/products/{product_id}/edit")
            self.assertEqual(edit_page.status, 200)
            self.assertIn("VLESS WS 30 Days", edit_page.text)

            updated_product = client.post_form(
                f"/admin/products/{product_id}/edit",
                {
                    "_csrf": csrf,
                    "panel_id": str(panel_id),
                    "name": "VLESS WS 60 Days",
                    "slug": "vless-ws",
                    "description": "Fast route",
                    "protocol": "vless",
                    "core": "ws",
                    "duration_days": "60",
                    "quota_gb": "100",
                    "ip_limit": "2",
                    "price_idr": "40000",
                    "sort_order": "5",
                    "active": "1",
                },
            )
            self.assertEqual(updated_product.status, 303)
            self.assertIn("IDR 40.000", client.get("/").text)

            # Edit the panel to an unreachable address and ping -> failure flash.
            edited_panel = client.post_form(
                f"/admin/panels/{panel_id}/edit",
                {
                    "_csrf": csrf,
                    "name": "local-edited",
                    "base_url": "http://127.0.0.1:1",
                    "token_file": str(self.token_file),
                    "active": "1",
                },
            )
            self.assertEqual(edited_panel.status, 303)
            self.assertEqual(edited_panel.header("Location"), "/admin/panels?code=updated")
            failed_ping = client.post_form(f"/admin/panels/{panel_id}/ping", {"_csrf": csrf})
            self.assertEqual(failed_ping.status, 303)
            self.assertEqual(failed_ping.header("Location"), "/admin/panels?ping=fail")
            self.assertIn("Panel ping failed.", client.get("/admin/panels?ping=fail").text)

            # Panel in use cannot be deleted; product can, then panel can.
            panel_in_use = client.post_form(
                f"/admin/panels/{panel_id}/delete", {"_csrf": csrf}
            )
            self.assertEqual(panel_in_use.header("Location"), "/admin/panels?code=error")
            self.assertIn(
                "That action could not be completed.",
                client.get("/admin/panels?code=error").text,
            )

            deleted_product = client.post_form(
                f"/admin/products/{product_id}/delete", {"_csrf": csrf}
            )
            self.assertEqual(
                deleted_product.header("Location"), "/admin/products?code=deleted"
            )
            self.assertNotIn("VLESS WS 60 Days", client.get("/").text)

            deleted_panel = client.post_form(
                f"/admin/panels/{panel_id}/delete", {"_csrf": csrf}
            )
            self.assertEqual(deleted_panel.header("Location"), "/admin/panels?code=deleted")

            no_csrf_logout = client.post_form("/admin/logout", {})
            self.assertEqual(no_csrf_logout.status, 403)
            logout = client.post_form("/admin/logout", {"_csrf": csrf})
            self.assertEqual(logout.status, 303)
            self.assertEqual(logout.header("Location"), "/admin/login?logged_out=1")
            cookie_headers = " ".join(logout.headers_all("Set-Cookie"))
            self.assertIn("Max-Age=0", cookie_headers)
            self.assertNotIn(SESSION_COOKIE, client.cookies)
            after_logout = client.get("/admin")
            self.assertEqual(after_logout.status, 303)
            self.assertEqual(after_logout.header("Location"), "/admin/login")
            logged_out_page = client.get("/admin/login?logged_out=1")
            self.assertIn("You have been logged out.", logged_out_page.text)

    def test_login_cookie_attributes(self) -> None:
        response = self.client.post_form(
            "/admin/login", {"username": "admin", "password": self.password}
        )
        self.assertEqual(response.status, 303)
        headers = response.headers_all("Set-Cookie")
        self.assertTrue(headers)
        header = headers[0]
        self.assertIn(f"{SESSION_COOKIE}=", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)

    def test_login_rate_limit(self) -> None:
        from rohtunnel.auth import LoginRateLimiter

        self.server.app.login_limiter = LoginRateLimiter(2, 60)
        for _ in range(2):
            response = self.client.post_form(
                "/admin/login", {"username": "admin", "password": "wrong"}
            )
            self.assertEqual(response.status, 401)
        limited = self.client.post_form(
            "/admin/login", {"username": "admin", "password": self.password}
        )
        self.assertEqual(limited.status, 429)
        self.assertIn("Too many sign-in attempts", limited.text)
        self.assertGreater(int(limited.header("Retry-After")), 0)
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)

    def test_body_limit_and_wrong_content_type(self) -> None:
        config = Config(
            env="development",
            bind="127.0.0.1",
            port=0,
            db_path=self.db_path,
            backup_dir=self.root / "backups2",
            panel_token_file=self.token_file,
            max_body_bytes=1024,
        )
        server = create_server(config)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[:2]
            client = HttpClient(str(host), int(port))
            too_large = client.post(
                "/admin/login",
                body=b"x" * 2000,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(too_large.status, 413)
            self.assertIn("too large", too_large.text.lower())
            wrong_type = client.post(
                "/admin/login", body=b"{}", headers={"Content-Type": "application/json"}
            )
            self.assertEqual(wrong_type.status, 415)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
