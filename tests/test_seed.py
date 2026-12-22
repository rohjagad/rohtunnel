from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rohtunnel.config import Config
from rohtunnel.db import init_db
from rohtunnel.panels import list_panels
from rohtunnel.products import get_product_by_slug, list_products
from rohtunnel.seed import SAMPLE_PRODUCTS, SeedError, seed


class SeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.db_path = self.root / "store.sqlite3"
        self.conn, _ = init_db(self.db_path)
        self.config = Config(
            env="development",
            panel_base_url="http://127.0.0.1:9000",
            panel_token_file=self.root / "panel-token",
        )

    def tearDown(self) -> None:
        self.conn.close()
        self.tempdir.cleanup()

    def test_seed_panel_is_idempotent(self) -> None:
        first = seed(self.conn, self.config)
        self.assertEqual(first["panel"], "created")
        panel_id = first["panel_id"]
        self.assertEqual(len(list_panels(self.conn)), 1)
        self.assertEqual(list_products(self.conn), [])

        second = seed(self.conn, self.config)
        self.assertEqual(second["panel"], "exists")
        self.assertEqual(second["panel_id"], panel_id)
        self.assertEqual(len(list_panels(self.conn)), 1)

    def test_seed_samples_and_rerun_skips(self) -> None:
        result = seed(self.conn, self.config, samples=True)
        self.assertEqual(result["panel"], "created")
        self.assertEqual(len(result["products_created"]), len(SAMPLE_PRODUCTS))
        products = list_products(self.conn)
        self.assertEqual(len(products), len(SAMPLE_PRODUCTS))
        slugs = {row["slug"] for row in products}
        self.assertIn("vless-100gb-sg", slugs)
        self.assertIn("vmess-200gb-id", slugs)
        self.assertIn("trojan-100gb-mix", slugs)
        self.assertIn("ssh-2ip-id", slugs)
        self.assertIsNotNone(get_product_by_slug(self.conn, "vless-100gb-id"))

        again = seed(self.conn, self.config, samples=True)
        self.assertEqual(again["panel"], "exists")
        self.assertEqual(again["products_created"], [])
        self.assertEqual(len(again["products_skipped"]), len(SAMPLE_PRODUCTS))

    def test_catalog_prices(self) -> None:
        seed(self.conn, self.config, samples=True)
        rows = {row["slug"]: row for row in list_products(self.conn)}
        expected: dict[str, tuple[int | None, int, int, str]] = {}
        xray_prices = {
            100: {"sg": 5000, "id": 6000, "mix": 9000},
            200: {"sg": 8000, "id": 9000, "mix": 12000},
        }
        for protocol in ("vless", "vmess", "trojan"):
            for quota, locations in xray_prices.items():
                for location, price in locations.items():
                    expected[f"{protocol}-{quota}gb-{location}"] = (
                        quota,
                        2,
                        price,
                        protocol,
                    )
        expected["ssh-2ip-sg"] = (None, 2, 6000, "ssh")
        expected["ssh-2ip-id"] = (None, 2, 7000, "ssh")
        self.assertEqual(set(rows), set(expected))
        for slug, (quota, ip_limit, price, protocol) in expected.items():
            with self.subTest(slug=slug):
                self.assertEqual(rows[slug]["quota_gb"], quota)
                self.assertEqual(rows[slug]["ip_limit"], ip_limit)
                self.assertEqual(rows[slug]["price_idr"], price)
                self.assertEqual(rows[slug]["protocol"], protocol)
        self.assertEqual(rows["vless-200gb-mix"]["name"], "Vless Standard MIX")
        self.assertIn("100 GB ID + 100 GB SG", rows["vless-200gb-mix"]["description"])
        self.assertIn("split evenly", rows["vless-200gb-mix"]["description"])
        self.assertIn("50 GB ID + 50 GB SG", rows["vless-100gb-mix"]["description"])
        self.assertNotIn("split evenly", rows["vless-100gb-sg"]["description"])
        self.assertEqual(rows["vmess-100gb-sg"]["name"], "Vmess Hemat SG")
        self.assertEqual(rows["trojan-200gb-id"]["name"], "Trojan Standard ID")
        self.assertEqual(rows["trojan-100gb-mix"]["name"], "Trojan Hemat MIX")
        self.assertEqual(rows["ssh-2ip-sg"]["name"], "SSH Standard SG")
        self.assertEqual(rows["ssh-2ip-id"]["name"], "SSH Standard ID")

        hemat = [
            row["slug"]
            for row in list_products(self.conn)
            if row["name"].startswith(("Vless Hemat", "Vmess Hemat", "Trojan Hemat"))
        ]
        self.assertEqual(
            hemat,
            [
                "vless-100gb-sg",
                "vless-100gb-id",
                "vless-100gb-mix",
                "vmess-100gb-sg",
                "vmess-100gb-id",
                "vmess-100gb-mix",
                "trojan-100gb-sg",
                "trojan-100gb-id",
                "trojan-100gb-mix",
            ],
        )

    def test_production_refuses_sample_products(self) -> None:
        production = Config(
            env="production",
            base_url="https://store.example.com",
            secret_key="x" * 32,
            panel_token_file=self.root / "panel-token",
        )
        with self.assertRaises(SeedError):
            seed(self.conn, production, samples=True)
        self.assertEqual(list_panels(self.conn), [])
        self.assertEqual(list_products(self.conn), [])

        result = seed(self.conn, production, samples=False)
        self.assertEqual(result["panel"], "created")
        self.assertEqual(list_products(self.conn), [])

    def test_empty_panel_name_rejected(self) -> None:
        with self.assertRaises(SeedError):
            seed(self.conn, self.config, panel_name="  ")


if __name__ == "__main__":
    unittest.main()
