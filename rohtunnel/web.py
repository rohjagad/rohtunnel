"""Request/response helpers and a tiny regex router.

Standard library only. Handlers receive a :class:`Request` and return a
:class:`Response`; routes support ``{name}`` path parameters.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

MAX_FORM_FIELDS = 200


class HTTPProblem(Exception):
    """An expected HTTP error raised from request helpers or handlers."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: Mapping[str, str]
    body: bytes
    client_ip: str = "127.0.0.1"
    request_id: str = ""
    params: dict[str, str] = field(default_factory=dict)
    _form: dict[str, str] | None = field(default=None, repr=False)
    _json: Any = field(default=None, repr=False)
    _json_loaded: bool = field(default=False, repr=False)

    @classmethod
    def from_raw(
        cls,
        *,
        method: str,
        target: str,
        headers: Mapping[str, str] | Iterable[tuple[str, str]],
        body: bytes,
        client_ip: str,
        request_id: str,
    ) -> "Request":
        parts = urlsplit(target)
        header_items = headers.items() if hasattr(headers, "items") else headers
        normalized_headers = {str(key).lower(): str(value) for key, value in header_items}
        query = parse_qs(parts.query, keep_blank_values=True)
        return cls(
            method=method.upper(),
            path=parts.path or "/",
            query=query,
            headers=normalized_headers,
            body=body,
            client_ip=client_ip,
            request_id=request_id,
        )

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def query_one(self, name: str, default: str = "") -> str:
        values = self.query.get(name)
        return values[0] if values else default

    def cookies(self) -> dict[str, str]:
        raw = self.header("cookie")
        if not raw:
            return {}
        parsed: SimpleCookie[str] = SimpleCookie()
        try:
            parsed.load(raw)
        except Exception:  # noqa: BLE001 - malformed cookies are ignored
            return {}
        return {key: morsel.value for key, morsel in parsed.items()}

    def cookie(self, name: str, default: str = "") -> str:
        return self.cookies().get(name, default)

    def form(self) -> dict[str, str]:
        if self._form is not None:
            return self._form
        content_type = self.header("content-type").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            raise HTTPProblem(415, "Expected application/x-www-form-urlencoded body")
        try:
            text = self.body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPProblem(400, "Form body is not valid UTF-8") from exc
        try:
            parsed = parse_qs(
                text, keep_blank_values=True, max_num_fields=MAX_FORM_FIELDS
            )
        except ValueError as exc:
            raise HTTPProblem(400, "Too many form fields") from exc
        self._form = {key: values[0] for key, values in parsed.items()}
        return self._form

    def json(self) -> Any:
        if self._json_loaded:
            return self._json
        content_type = self.header("content-type").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HTTPProblem(415, "Expected application/json body")
        try:
            self._json = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPProblem(400, "Invalid JSON body") from exc
        self._json_loaded = True
        return self._json


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)

    @classmethod
    def html(cls, content: str | bytes, status: int = 200) -> "Response":
        body = content.encode("utf-8") if isinstance(content, str) else content
        return cls(status=status, body=body, content_type="text/html; charset=utf-8")

    @classmethod
    def text(cls, content: str, status: int = 200) -> "Response":
        return cls(status=status, body=content.encode("utf-8"))

    @classmethod
    def json(cls, payload: Any, status: int = 200) -> "Response":
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return cls(status=status, body=body, content_type="application/json; charset=utf-8")

    @classmethod
    def redirect(cls, location: str, status: int = 303) -> "Response":
        response = cls.text(f"Redirecting to {location}\n", status=status)
        response.add_header("Location", location)
        return response

    def add_header(self, name: str, value: str) -> None:
        self.headers.append((name, value))

    def set_cookie(
        self,
        name: str,
        value: str,
        *,
        max_age: int | None = None,
        path: str = "/",
        http_only: bool = True,
        secure: bool = False,
        same_site: str = "Lax",
    ) -> None:
        cookie: SimpleCookie[str] = SimpleCookie()
        cookie[name] = value
        morsel = cookie[name]
        morsel["path"] = path
        if max_age is not None:
            morsel["max-age"] = str(max_age)
        if http_only:
            morsel["httponly"] = True
        if secure:
            morsel["secure"] = True
        morsel["samesite"] = same_site
        self.add_header("Set-Cookie", morsel.OutputString())

    def delete_cookie(self, name: str, *, path: str = "/", secure: bool = False) -> None:
        self.set_cookie(name, "", max_age=0, path=path, secure=secure)


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    regex: re.Pattern[str]
    handler: Callable[..., Response]


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    parts = pattern.split("/")
    regex_parts: list[str] = []
    for part in parts:
        if part.startswith("{") and part.endswith("}") and len(part) > 2:
            name = part[1:-1]
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                raise ValueError(f"invalid path parameter: {part!r}")
            regex_parts.append(f"(?P<{name}>[^/]+)")
        else:
            regex_parts.append(re.escape(part))
    return re.compile("^" + "/".join(regex_parts) + "$")


class Router:
    def __init__(self) -> None:
        self.routes: list[Route] = []

    def add(self, method: str, pattern: str, handler: Callable[..., Response]) -> None:
        method = method.upper()
        regex = _compile_pattern(pattern)
        for existing in self.routes:
            if existing.method == method and existing.pattern == pattern:
                raise ValueError(f"duplicate route: {method} {pattern}")
        self.routes.append(Route(method=method, pattern=pattern, regex=regex, handler=handler))

    def get(self, pattern: str, handler: Callable[..., Response]) -> None:
        self.add("GET", pattern, handler)

    def post(self, pattern: str, handler: Callable[..., Response]) -> None:
        self.add("POST", pattern, handler)

    def dispatch(self, request: Request) -> Response:
        allowed: list[str] = []
        lookup_method = "GET" if request.method == "HEAD" else request.method
        for route in self.routes:
            match = route.regex.match(request.path)
            if not match:
                continue
            allowed.append(route.method)
            if route.method != lookup_method:
                continue
            params = {key: unquote(value) for key, value in match.groupdict().items()}
            request.params = params
            return route.handler(request, **params)
        if allowed:
            response = Response.text("Method not allowed\n", status=405)
            allowed_methods = set(allowed)
            if "GET" in allowed_methods:
                allowed_methods.add("HEAD")
            response.add_header("Allow", ", ".join(sorted(allowed_methods)))
            return response
        return Response.text("Not found\n", status=404)
