from __future__ import annotations

import json
import logging
import tempfile
import unittest
from pathlib import Path

from rohtunnel.logging_setup import JsonFormatter, REDACTED, redact, redact_text
from rohtunnel.templates import Safe, TemplateEngine, TemplateError, escape


class TemplateTests(unittest.TestCase):
    def test_auto_escaping_and_raw_safe_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "t.html").write_text(
                "<p>{{ value }}</p><div>{{{ raw_value }}}</div>", encoding="utf-8"
            )
            engine = TemplateEngine(tmp)
            rendered = engine.render(
                "t.html",
                value='<script>alert("x")</script>',
                raw_value=Safe("<strong>ok</strong>"),
            )
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("<div><strong>ok</strong></div>", rendered)

    def test_safe_value_is_not_escaped_in_escaped_slot(self) -> None:
        self.assertEqual(escape(Safe("<b>x</b>")), "<b>x</b>")
        self.assertEqual(escape("<b>x</b>"), "&lt;b&gt;x&lt;/b&gt;")

    def test_missing_variable_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "t.html").write_text("{{ missing }}", encoding="utf-8")
            engine = TemplateEngine(tmp)
            with self.assertRaises(TemplateError):
                engine.render("t.html")

    def test_missing_template_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = TemplateEngine(tmp)
            with self.assertRaises(TemplateError):
                engine.render("nope.html")

    def test_template_path_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = TemplateEngine(Path(tmp) / "templates")
            (Path(tmp) / "templates").mkdir()
            Path(tmp, "secret.txt").write_text("{{ x }}", encoding="utf-8")
            with self.assertRaises(TemplateError):
                engine.render("../secret.txt", x="1")

    def test_nested_context_lookup_escapes_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "t.html").write_text("<p>{{ t.greeting }}</p>", encoding="utf-8")
            engine = TemplateEngine(tmp)
            rendered = engine.render("t.html", t={"greeting": "<hi>"})
            self.assertEqual(rendered, "<p>&lt;hi&gt;</p>")
            with self.assertRaises(TemplateError):
                engine.render("t.html", t={})

    def test_packaged_page_renders_admin_noindex(self) -> None:
        engine = TemplateEngine()
        page = engine.page(
            "error.html",
            title="Not found",
            code=404,
            heading="Nope",
            message="<escaped>",
        )
        self.assertIn("!doctype html", page.lower())
        self.assertIn("&lt;escaped&gt;", page)
        admin_page = engine.page(
            "admin/login.html",
            title="Sign in",
            username="",
            error_html=Safe(""),
            admin=True,
            csrf_token="csrf-token",
        )
        self.assertIn('name="robots" content="noindex"', admin_page)
        self.assertIn("/admin/logout", admin_page)
        self.assertIn("csrf-token", admin_page)

    def test_public_page_renders_language_menu_and_hamburger_nav(self) -> None:
        engine = TemplateEngine()
        page = engine.page(
            "error.html",
            title="Not found",
            code=404,
            heading="Nope",
            message="x",
            lang="id",
        )
        self.assertIn('<html lang="id">', page)
        self.assertIn("Kembali ke toko", page)
        self.assertIn('class="lang-menu"', page)
        self.assertIn('class="nav-menu"', page)
        self.assertIn('aria-label="Pilih bahasa"', page)
        self.assertIn('aria-label="Buka menu"', page)
        self.assertIn('href="/lang/en"', page)
        self.assertIn('href="/lang/id" class="active"', page)
        self.assertIn(">Paket</a>", page)
        self.assertIn(">Admin</a>", page)
        self.assertLess(page.index('class="lang-menu"'), page.index('class="nav-menu"'))
        fallback = engine.page(
            "error.html", title="x", code=404, heading="x", message="x", lang="xx"
        )
        self.assertIn('<html lang="en">', fallback)
        self.assertIn("Back to storefront", fallback)


class LoggingTests(unittest.TestCase):
    def test_redact_text_patterns_and_secret_values(self) -> None:
        text = (
            "Authorization: rawtoken123 password=hunter2 token=abc "
            "cookie=sessionvalue my-special-secret"
        )
        cleaned = redact_text(text, ["my-special-secret"])
        self.assertNotIn("rawtoken123", cleaned)
        self.assertNotIn("hunter2", cleaned)
        self.assertNotIn("abc", cleaned)
        self.assertNotIn("sessionvalue", cleaned)
        self.assertNotIn("my-special-secret", cleaned)
        self.assertIn(REDACTED, cleaned)

    def test_redact_mapping_recursively(self) -> None:
        data = {
            "password": "hunter2",
            "authorization": "tok",
            "nested": {"csrf_token": "c", "ok": "panel-token-value"},
            "items": [{"token": "t"}, "panel-token-value"],
            "secret_key_configured": True,
        }
        cleaned = redact(data, ["panel-token-value"])
        self.assertEqual(cleaned["password"], REDACTED)
        self.assertEqual(cleaned["authorization"], REDACTED)
        self.assertEqual(cleaned["nested"]["csrf_token"], REDACTED)
        self.assertEqual(cleaned["nested"]["ok"], REDACTED)
        self.assertEqual(cleaned["items"][0]["token"], REDACTED)
        self.assertEqual(cleaned["items"][1], REDACTED)
        self.assertIs(cleaned["secret_key_configured"], True)

    def test_json_formatter_outputs_redacted_json(self) -> None:
        formatter = JsonFormatter(secrets=["supersecret"])
        record = logging.LogRecord(
            name="rohtunnel.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="password=hunter2 token=abc supersecret",
            args=(),
            exc_info=None,
        )
        record.fields = {  # type: ignore[attr-defined]
            "request_id": "req-1",
            "authorization": "Bearer abc",
            "detail": "supersecret",
        }
        payload = json.loads(formatter.format(record))
        self.assertEqual(payload["level"], "INFO")
        self.assertEqual(payload["logger"], "rohtunnel.test")
        self.assertEqual(payload["request_id"], "req-1")
        self.assertEqual(payload["authorization"], REDACTED)
        self.assertEqual(payload["detail"], REDACTED)
        raw = json.dumps(payload)
        for secret in ("hunter2", "abc", "supersecret", "Bearer"):
            self.assertNotIn(secret, raw.replace("Bearer abc", ""))

    def test_json_formatter_traceback_redacted(self) -> None:
        formatter = JsonFormatter(secrets=["tops3cret"])
        try:
            raise RuntimeError("failed with password=hunter2 tops3cret")
        except RuntimeError:
            import sys

            exc_info = sys.exc_info()
        record = logging.LogRecord(
            name="rohtunnel.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="boom",
            args=(),
            exc_info=exc_info,
        )
        payload = json.loads(formatter.format(record))
        self.assertIn("exc_info", payload)
        self.assertNotIn("hunter2", payload["exc_info"])
        self.assertNotIn("tops3cret", payload["exc_info"])


if __name__ == "__main__":
    unittest.main()
