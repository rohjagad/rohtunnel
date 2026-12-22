"""Tiny auto-escaping HTML templates and layout rendering.

Syntax:
  ``{{ name }}``  -> HTML-escaped value
  ``{{{ name }}}`` -> raw value (only trusted, app-built fragments)

There is deliberately no expression language or loop syntax: lists are built
into escaped fragments in Python and passed as raw values.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .i18n import LANGUAGES, get_strings, normalize_lang

_KEY = r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
_PLACEHOLDER_RE = re.compile(
    r"\{\{\{\s*(" + _KEY + r")\s*\}\}\}|\{\{\s*(" + _KEY + r")\s*\}\}"
)


class TemplateError(RuntimeError):
    pass


class Safe(str):
    """Marks a string as trusted HTML that should not be escaped."""


def escape(value: Any) -> str:
    if isinstance(value, Safe):
        return str(value)
    return html.escape(str(value), quote=True)


def safe_join(parts: list[str] | tuple[str, ...]) -> Safe:
    return Safe("".join(parts))


class TemplateEngine:
    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory) if directory else Path(__file__).resolve().parent / "templates"
        self._cache: dict[str, str] = {}

    def _load(self, name: str) -> str:
        if name not in self._cache:
            path = (self.directory / name).resolve()
            if self.directory.resolve() not in path.parents and path != self.directory.resolve():
                raise TemplateError(f"invalid template path: {name}")
            try:
                self._cache[name] = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise TemplateError(f"template not found: {name}") from exc
        return self._cache[name]

    def render(self, template_name: str, **context: Any) -> str:
        template = self._load(template_name)

        def resolve(key: str) -> Any:
            if key in context:
                return context[key]
            current: Any = context
            for part in key.split("."):
                if isinstance(current, Mapping) and part in current:
                    current = current[part]
                else:
                    raise TemplateError(
                        f"missing template variable {key!r} in {template_name}"
                    )
            return current

        def replace(match: re.Match[str]) -> str:
            raw_key, escaped_key = match.group(1), match.group(2)
            key = raw_key or escaped_key
            value = resolve(key)
            if raw_key is not None or isinstance(value, Safe):
                return str(value)
            return escape(value)

        return _PLACEHOLDER_RE.sub(replace, template)

    def _nav_html(
        self, *, admin: bool, csrf_token: str | None, t: Mapping[str, str]
    ) -> Safe:
        if admin:
            links = [
                f'<a href="/admin">{escape(t["nav_dashboard"])}</a>',
                f'<a href="/admin/products">{escape(t["nav_products"])}</a>',
                f'<a href="/admin/panels">{escape(t["nav_panels"])}</a>',
                f'<a href="/">{escape(t["nav_storefront"])}</a>',
            ]
            if csrf_token:
                links.append(
                    '<form method="post" action="/admin/logout" class="inline">'
                    f'<input type="hidden" name="_csrf" value="{escape(csrf_token)}">'
                    f'<button type="submit" class="linklike">{escape(t["nav_logout"])}</button>'
                    "</form>"
                )
            return Safe("".join(links))
        return Safe(
            f'<a href="/">{escape(t["nav_plans"])}</a>'
            f'<a href="/admin/login">{escape(t["nav_admin"])}</a>'
        )

    def _language_menu(self, lang: str, t: Mapping[str, str]) -> Safe:
        options: list[str] = []
        for code, label in LANGUAGES.items():
            active = ""
            if code == lang:
                active = ' class="active" aria-current="true"'
            options.append(f'<a href="/lang/{code}"{active}>{escape(label)}</a>')
        current_label = LANGUAGES.get(lang, LANGUAGES["en"])
        return Safe(
            '<details class="lang-menu">'
            f'<summary class="lang-button" aria-label="{escape(t["choose_language"])}">'
            '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" focusable="false">'
            '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/>'
            '<path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18" '
            'fill="none" stroke="currentColor" stroke-width="1.6"/>'
            "</svg>"
            f"<span>{escape(current_label)}</span>"
            "</summary>"
            f'<nav class="menu-panel lang-panel" aria-label="{escape(t["choose_language"])}">'
            + "".join(options)
            + "</nav></details>"
        )

    def page(
        self,
        template_name: str,
        *,
        title: str,
        admin: bool = False,
        csrf_token: str | None = None,
        lang: str = "en",
        **context: Any,
    ) -> str:
        if csrf_token is not None:
            context.setdefault("csrf_token", csrf_token)
        page_lang = "en" if admin else normalize_lang(lang)
        t = get_strings(page_lang)
        context.setdefault("t", t)
        context.setdefault("lang", page_lang)
        content = self.render(template_name, **context)
        head_extra = Safe('<meta name="robots" content="noindex">') if admin else Safe("")
        return self.render(
            "layout.html",
            title=title,
            content=Safe(content),
            nav=self._nav_html(admin=admin, csrf_token=csrf_token, t=t),
            language_menu=Safe("") if admin else self._language_menu(page_lang, t),
            head_extra=head_extra,
            lang=page_lang,
            t=t,
        )
