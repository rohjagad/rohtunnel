from __future__ import annotations

import json
import unittest
from urllib.parse import urlencode

from rohtunnel.web import HTTPProblem, Request, Response, Router


def _request(
    method: str = "GET",
    target: str = "/",
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> Request:
    return Request.from_raw(
        method=method,
        target=target,
        headers=headers or {},
        body=body,
        client_ip="127.0.0.1",
        request_id="req-1",
    )


class RequestTests(unittest.TestCase):
    def test_query_headers_and_cookies(self) -> None:
        request = _request(
            target="/p/ssh-30d?ref=abc&x=1&x=2",
            headers={"Content-Type": "text/plain", "Cookie": "a=1; b=hello%20world"},
        )
        self.assertEqual(request.path, "/p/ssh-30d")
        self.assertEqual(request.query_one("ref"), "abc")
        self.assertEqual(request.query_one("x"), "1")
        self.assertEqual(request.query_one("missing", "fallback"), "fallback")
        self.assertEqual(request.header("content-type"), "text/plain")
        self.assertEqual(request.cookie("a"), "1")
        self.assertEqual(request.cookie("b"), "hello%20world")
        self.assertEqual(request.cookie("missing", "none"), "none")

    def test_form_parsing(self) -> None:
        body = urlencode({"username": "admin", "password": "p&w", "empty": ""}).encode()
        request = _request(
            "POST",
            "/admin/login",
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        )
        form = request.form()
        self.assertEqual(form["username"], "admin")
        self.assertEqual(form["password"], "p&w")
        self.assertEqual(form["empty"], "")
        self.assertIs(request.form(), form)

    def test_form_wrong_content_type(self) -> None:
        request = _request("POST", "/x", body=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(HTTPProblem) as ctx:
            request.form()
        self.assertEqual(ctx.exception.status, 415)

    def test_json_parsing(self) -> None:
        request = _request(
            "POST",
            "/webhooks/x",
            body=json.dumps({"a": 1}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(request.json(), {"a": 1})

    def test_json_invalid(self) -> None:
        request = _request(
            "POST", "/x", body=b"{oops", headers={"Content-Type": "application/json"}
        )
        with self.assertRaises(HTTPProblem) as ctx:
            request.json()
        self.assertEqual(ctx.exception.status, 400)

    def test_malformed_cookie_ignored(self) -> None:
        request = _request(headers={"Cookie": ";;;=bad"})
        self.assertEqual(request.cookies(), {})


class ResponseTests(unittest.TestCase):
    def test_factories(self) -> None:
        html = Response.html("<p>hi</p>", status=201)
        self.assertEqual(html.status, 201)
        self.assertTrue(html.content_type.startswith("text/html"))
        self.assertEqual(html.body, b"<p>hi</p>")

        payload = json.loads(Response.json({"b": 1, "a": 2}).body)
        self.assertEqual(payload, {"a": 2, "b": 1})

        redirect = Response.redirect("/admin/login", status=303)
        self.assertEqual(redirect.status, 303)
        self.assertIn(("Location", "/admin/login"), redirect.headers)

    def test_cookies(self) -> None:
        response = Response()
        response.set_cookie("sid", "token", max_age=60, secure=True)
        header = dict(response.headers)["Set-Cookie"]
        self.assertIn("sid=token", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        self.assertIn("Secure", header)
        self.assertIn("Max-Age=60", header)
        response.delete_cookie("sid")
        deletion = response.headers[-1][1]
        self.assertIn("Max-Age=0", deletion)


class RouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.router = Router()
        self.router.get("/", lambda request: Response.text("home"))
        self.router.get(
            "/p/{slug}",
            lambda request, slug: Response.text(f"slug={slug} params={request.params}"),
        )
        self.router.post("/submit", lambda request: Response.text("posted", status=201))

    def test_path_params(self) -> None:
        response = self.router.dispatch(_request(target="/p/ssh%2D30d"))
        self.assertEqual(response.status, 200)
        self.assertIn(b"slug=ssh-30d", response.body)

    def test_404_and_405(self) -> None:
        missing = self.router.dispatch(_request(target="/missing"))
        self.assertEqual(missing.status, 404)
        wrong_method = self.router.dispatch(_request("POST", "/"))
        self.assertEqual(wrong_method.status, 405)
        allow = dict(wrong_method.headers)["Allow"]
        self.assertIn("GET", allow)
        self.assertIn("HEAD", allow)

    def test_head_uses_get_handler(self) -> None:
        response = self.router.dispatch(_request("HEAD", "/"))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, b"home")

    def test_post_handler(self) -> None:
        response = self.router.dispatch(_request("POST", "/submit", body=b""))
        self.assertEqual(response.status, 201)

    def test_duplicate_route_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.router.get("/", lambda request: Response.text("again"))


if __name__ == "__main__":
    unittest.main()
