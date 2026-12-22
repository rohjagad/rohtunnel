"""Application routes: storefront, plan pages, admin auth and CRUD."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any
from urllib.parse import quote, urlsplit

from . import __version__
from .auth import (
    SESSION_COOKIE,
    LoginRateLimiter,
    create_session,
    delete_session,
    get_session,
    hash_password,
    mark_login,
    verify_csrf,
    verify_password,
)
from .config import Config
from .db import Database, schema_version
from .i18n import LANG_COOKIE, LANGUAGES, get_strings, normalize_lang
from .logging_setup import redact_text
from .panels import (
    create_panel,
    delete_panel,
    get_panel,
    list_panels,
    count_panels,
    ping_panel,
    token_file_status,
    update_panel,
)
from .products import (
    CORE_LABELS,
    CORES,
    PROTOCOL_LABELS,
    PROTOCOLS,
    XRAY_PROTOCOLS,
    count_products,
    create_product,
    delete_product,
    get_product,
    get_product_by_slug,
    list_products,
    update_product,
)
from .templates import Safe, TemplateEngine, escape
from .util import format_idr, utc_iso
from .validation import ValidationError, parse_bool
from .web import HTTPProblem, Request, Response, Router

log = logging.getLogger("rohtunnel.app")

_DUMMY_HASH = hash_password("rohtunnel-dummy-password-for-timing")


def _plans_label(product: sqlite3.Row | dict[str, Any]) -> str:
    protocol = product["protocol"]
    if protocol in XRAY_PROTOCOLS:
        return "XRAY"
    return PROTOCOL_LABELS.get(protocol, protocol)


_FLAG_SG = (
    '<span class="flag" title="Singapore" aria-label="Singapore">'
    '<svg viewBox="0 0 30 20" aria-hidden="true" focusable="false">'
    '<rect width="30" height="10" fill="#EF3340"/>'
    '<rect y="10" width="30" height="10" fill="#FFFFFF"/>'
    '<circle cx="6" cy="5" r="3" fill="#FFFFFF"/>'
    '<circle cx="7" cy="5" r="2.55" fill="#EF3340"/>'
    '<g fill="#FFFFFF">'
    '<circle cx="10.7" cy="3.1" r="0.55"/>'
    '<circle cx="12.2" cy="4.2" r="0.55"/>'
    '<circle cx="11.65" cy="6" r="0.55"/>'
    '<circle cx="9.75" cy="6" r="0.55"/>'
    '<circle cx="9.2" cy="4.2" r="0.55"/>'
    "</g></svg></span>"
)
_FLAG_ID = (
    '<span class="flag" title="Indonesia" aria-label="Indonesia">'
    '<svg viewBox="0 0 30 20" aria-hidden="true" focusable="false">'
    '<rect width="30" height="10" fill="#CE1126"/>'
    '<rect y="10" width="30" height="10" fill="#FFFFFF"/>'
    "</svg></span>"
)


def _product_location(product: sqlite3.Row | dict[str, Any]) -> str | None:
    slug = str(product["slug"]).strip().lower()
    for code in ("sg", "id", "mix"):
        if slug.endswith(f"-{code}"):
            return code
    name = str(product["name"]).strip().upper()
    for code in ("SG", "ID", "MIX"):
        if name.endswith(f"· {code}") or name.endswith(f" {code}"):
            return code.lower()
    return None


def _location_flags(product: sqlite3.Row | dict[str, Any]) -> str:
    location = _product_location(product)
    if location is None:
        return ""
    if location == "mix":
        return (
            '<span class="flags" title="Mixed SG/ID" '
            'aria-label="Location: mixed SG/ID">'
            f"{_FLAG_SG}{_FLAG_ID}</span>"
        )
    flag, label = (_FLAG_SG, "Singapore") if location == "sg" else (_FLAG_ID, "Indonesia")
    return f'<span class="flags" title="{label}" aria-label="Location: {label}">{flag}</span>'


_PLAN_SECTIONS = (
    ("hemat", "section_hemat", "note_hemat"),
    ("standard", "section_standard", "note_standard"),
    ("ssh", "section_ssh", "note_ssh"),
    ("other", "section_other", "note_other"),
)


def _plan_section(product: sqlite3.Row | dict[str, Any]) -> str:
    protocol = str(product["protocol"])
    if protocol == "ssh":
        return "ssh"
    if protocol in XRAY_PROTOCOLS:
        name = str(product["name"]).casefold()
        if "hemat" in name:
            return "hemat"
        if "standard" in name:
            return "standard"
        quota = product["quota_gb"]
        if quota not in (None, ""):
            try:
                return "hemat" if int(quota) <= 100 else "standard"
            except (TypeError, ValueError):
                pass
    return "other"


def _quota_label(
    product: sqlite3.Row | dict[str, Any], t: dict[str, str] | None = None
) -> str:
    quota = product["quota_gb"]
    if quota is None or quota == "":
        return t["no_quota_limit"] if t else "No quota limit"
    if _product_location(product) == "mix":
        half = int(quota) // 2
        return f"{half} GB ID + {half} GB SG"
    return f"{quota} GB"


_PROTOCOL_BADGES = {
    "vless": ("Vless", "vless"),
    "vmess": ("Vmess", "vmess"),
    "trojan": ("Trojan", "trojan"),
}


def _protocol_badge(product: sqlite3.Row | dict[str, Any]) -> str:
    badge = _PROTOCOL_BADGES.get(str(product["protocol"]))
    if badge is None:
        return ""
    label, css = badge
    return f'<span class="tag proto-{css}">{escape(label)}</span>'


def _plan_card(product: sqlite3.Row | dict[str, Any], t: dict[str, str]) -> str:
    slug = quote(str(product["slug"]), safe="")
    return (
        '<article class="card">'
        '<div class="card-head">'
        '<div class="card-tags">'
        f'<span class="tag">{escape(_plans_label(product))}</span>'
        f"{_protocol_badge(product)}"
        "</div>"
        f"{_location_flags(product)}"
        "</div>"
        f'<h3><a href="/p/{escape(slug)}">{escape(product["name"])}</a></h3>'
        f'<p class="meta">{escape(product["duration_days"])} {escape(t["days"])} &middot; '
        f'{escape(_quota_label(product, t))} &middot; '
        f'{escape(product["ip_limit"])} IP</p>'
        f'<div class="price">{escape(format_idr(int(product["price_idr"])))}</div>'
        f'<div class="actions"><a class="btn secondary" href="/p/{escape(slug)}">'
        f'{escape(t["view_plan"])}</a></div>'
        "</article>"
    )


class App:
    def __init__(self, config: Config):
        self.config = config
        self.db = Database(config.db_path)
        self.templates = TemplateEngine()
        self.router = Router()
        self.login_limiter = LoginRateLimiter(
            config.login_max_attempts, config.login_window_seconds
        )
        self._register_routes()

    # ------------------------------------------------------------------ setup
    def _register_routes(self) -> None:
        r = self.router
        r.get("/healthz", self.healthz)
        r.get("/readyz", self.readyz)
        r.get("/", self.storefront)
        r.get("/p/{slug}", self.plan_page)
        r.get("/lang/{code}", self.set_language)
        r.get("/favicon.ico", self.favicon)

        r.get("/admin/login", self.admin_login_get)
        r.post("/admin/login", self.admin_login_post)
        r.post("/admin/logout", self.admin_logout)
        r.get("/admin", self.admin_dashboard)

        r.get("/admin/products", self.admin_products)
        r.get("/admin/products/new", self.admin_product_new_get)
        r.post("/admin/products/new", self.admin_product_new_post)
        r.get("/admin/products/{product_id}/edit", self.admin_product_edit_get)
        r.post("/admin/products/{product_id}/edit", self.admin_product_edit_post)
        r.post("/admin/products/{product_id}/delete", self.admin_product_delete)

        r.get("/admin/panels", self.admin_panels)
        r.get("/admin/panels/new", self.admin_panel_new_get)
        r.post("/admin/panels/new", self.admin_panel_new_post)
        r.get("/admin/panels/{panel_id}/edit", self.admin_panel_edit_get)
        r.post("/admin/panels/{panel_id}/edit", self.admin_panel_edit_post)
        r.post("/admin/panels/{panel_id}/delete", self.admin_panel_delete)
        r.post("/admin/panels/{panel_id}/ping", self.admin_panel_ping)

    def dispatch(self, request: Request) -> Response:
        return self.router.dispatch(request)

    # ------------------------------------------------------------- public
    def healthz(self, request: Request) -> Response:
        return Response.json({"status": "ok", "version": __version__})

    def readyz(self, request: Request) -> Response:
        checks: dict[str, object] = {}
        ok = True
        try:
            with self.db.session() as conn:
                conn.execute("SELECT 1").fetchone()
                checks["database"] = "ok"
                checks["schema_version"] = schema_version(conn)
        except Exception as exc:  # noqa: BLE001 - readiness reports, never crashes
            ok = False
            checks["database"] = f"error: {redact_text(str(exc), [self.config.secret_key])}"

        token_status = token_file_status(self.config.panel_token_file)
        if token_status == "ok":
            checks["panel_token_file"] = "ok"
        else:
            ok = False
            checks["panel_token_file"] = f"{token_status}: {self.config.panel_token_file}"

        return Response.json(
            {"status": "ready" if ok else "not_ready", "checks": checks},
            status=200 if ok else 503,
        )

    def favicon(self, request: Request) -> Response:
        return Response(status=204, body=b"")

    def _language(self, request: Request) -> str:
        return normalize_lang(request.cookie(LANG_COOKIE))

    def set_language(self, request: Request, code: str) -> Response:
        if code not in LANGUAGES:
            raise HTTPProblem(404, "Language not found")
        target = request.query_one("next", "")
        if not target:
            referer = request.header("referer")
            if referer:
                parts = urlsplit(referer)
                target = parts.path or "/"
                if parts.query:
                    target += "?" + parts.query
        if (
            not target.startswith("/")
            or target.startswith("//")
            or "\\" in target
            or "\r" in target
            or "\n" in target
        ):
            target = "/"
        response = Response.redirect(target, status=303)
        response.set_cookie(
            LANG_COOKIE,
            code,
            max_age=365 * 24 * 60 * 60,
            secure=self.config.secure_cookies,
        )
        return response

    def _error_page(
        self,
        code: int,
        message: str,
        heading: str | None = None,
        *,
        lang: str = "en",
    ) -> str:
        t = get_strings(lang)
        return self.templates.page(
            "error.html",
            title=str(code),
            code=code,
            heading=heading or t["error_heading"],
            message=message,
            lang=lang,
        )

    def storefront(self, request: Request) -> Response:
        lang = self._language(request)
        t = get_strings(lang)
        with self.db.session() as conn:
            products = list_products(conn, active_only=True)
        grouped: dict[str, list[str]] = {key: [] for key, _, _ in _PLAN_SECTIONS}
        for product in products:
            grouped[_plan_section(product)].append(_plan_card(product, t))
        sections: list[str] = []
        for key, title_key, note_key in _PLAN_SECTIONS:
            if not grouped[key]:
                continue
            sections.append(
                f'<section class="plan-section {key}" aria-labelledby="plans-{key}">'
                '<div class="section-head">'
                f'<h2 id="plans-{key}">{escape(t[title_key])}</h2>'
                f'<span class="section-note">{escape(t[note_key])}</span>'
                "</div>"
                f'<div class="grid">{"".join(grouped[key])}</div>'
                "</section>"
            )
        if sections:
            cards_html = Safe('<div class="plan-sections">' + "".join(sections) + "</div>")
        else:
            cards_html = Safe(f'<p class="empty">{escape(t["empty_plans"])}</p>')
        return Response.html(
            self.templates.page(
                "storefront.html",
                title=t["storefront_title"],
                lang=lang,
                product_cards=cards_html,
            )
        )

    def plan_page(self, request: Request, slug: str) -> Response:
        lang = self._language(request)
        t = get_strings(lang)
        with self.db.session() as conn:
            product = get_product_by_slug(conn, slug, active_only=True)
        if product is None:
            return Response.html(
                self._error_page(
                    404,
                    t["plan_not_found_message"],
                    heading=t["plan_not_found_heading"],
                    lang=lang,
                ),
                status=404,
            )
        description = product["description"] or t["no_description"]
        return Response.html(
            self.templates.page(
                "plan.html",
                title=product["name"],
                lang=lang,
                name=product["name"],
                description=description,
                protocol_label=_plans_label(product),
                protocol_badge=Safe(_protocol_badge(product)),
                location_flags=Safe(_location_flags(product)),
                price=format_idr(int(product["price_idr"])),
                duration_days=product["duration_days"],
                quota_label=_quota_label(product, t),
                ip_limit=product["ip_limit"],
            )
        )

    # -------------------------------------------------------------- admin auth
    def _render_login(
        self, *, error: str = "", username: str = "", notice: str = "", status: int = 200
    ) -> Response:
        error_html = Safe("")
        if error:
            error_html = Safe(f'<div class="notice error">{escape(error)}</div>')
        elif notice:
            error_html = Safe(f'<div class="notice ok">{escape(notice)}</div>')
        return Response.html(
            self.templates.page(
                "admin/login.html",
                title="Admin sign in",
                username=username,
                error_html=error_html,
            ),
            status=status,
        )

    def admin_login_get(self, request: Request) -> Response:
        with self.db.session() as conn:
            if get_session(conn, request.cookie(SESSION_COOKIE)) is not None:
                return Response.redirect("/admin")
        notice = "You have been logged out." if request.query_one("logged_out") == "1" else ""
        return self._render_login(notice=notice)

    def admin_login_post(self, request: Request) -> Response:
        form = request.form()
        username = form.get("username", "").strip().lower()
        password = form.get("password", "")
        ip = request.client_ip
        if self.login_limiter.is_limited(ip):
            retry_after = self.login_limiter.retry_after(ip)
            response = self._render_login(
                error="Too many sign-in attempts. Please try again later.",
                username=username,
                status=429,
            )
            response.add_header("Retry-After", str(retry_after))
            log.warning("admin login rate limited", extra={"fields": {"ip": ip}})
            return response

        with self.db.session() as conn:
            admin = conn.execute(
                "SELECT * FROM admin_users WHERE username = ? AND active = 1", (username,)
            ).fetchone()
            if admin is None:
                verify_password(password, _DUMMY_HASH)
                authenticated = False
            else:
                authenticated = verify_password(password, admin["password_hash"])

            if not authenticated:
                self.login_limiter.record_failure(ip)
                log.warning(
                    "admin login failed",
                    extra={"fields": {"ip": ip, "username": username}},
                )
                return self._render_login(
                    error="Invalid username or password.", username=username, status=401
                )

            self.login_limiter.reset(ip)
            token, _csrf = create_session(
                conn,
                int(admin["id"]),
                ttl_hours=self.config.session_hours,
                ip=ip,
                user_agent=request.header("user-agent"),
            )
            mark_login(conn, int(admin["id"]))
            conn.execute(
                "DELETE FROM admin_sessions WHERE expires_at <= ?", (utc_iso(),)
            )

        response = Response.redirect("/admin", status=303)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=self.config.session_hours * 3600,
            secure=self.config.secure_cookies,
        )
        log.info(
            "admin login succeeded",
            extra={"fields": {"ip": ip, "username": admin["username"], "admin_id": admin["id"]}},
        )
        return response

    def _require_admin(
        self,
        conn: sqlite3.Connection,
        request: Request,
        *,
        require_csrf: bool = True,
    ) -> tuple[sqlite3.Row | None, dict[str, str] | None, Response | None]:
        token = request.cookie(SESSION_COOKIE)
        session = get_session(conn, token)
        if session is None:
            return None, None, Response.redirect("/admin/login", status=303)
        form: dict[str, str] | None = None
        if request.method == "POST":
            form = request.form()
            if require_csrf:
                provided = form.get("_csrf") or request.header("x-csrf-token")
                if not verify_csrf(session, provided):
                    log.warning(
                        "admin csrf rejected",
                        extra={
                            "fields": {
                                "admin": session["username"],
                                "path": request.path,
                                "request_id": request.request_id,
                            }
                        },
                    )
                    return (
                        None,
                        None,
                        Response.html(
                            self._error_page(403, "Invalid or missing CSRF token."),
                            status=403,
                        ),
                    )
        return session, form, None

    def admin_logout(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            delete_session(conn, request.cookie(SESSION_COOKIE))
        response = Response.redirect("/admin/login?logged_out=1", status=303)
        response.delete_cookie(SESSION_COOKIE, secure=self.config.secure_cookies)
        log.info(
            "admin logout",
            extra={"fields": {"username": session["username"] if session else ""}},
        )
        return response

    def admin_dashboard(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            context = {
                "username": session["username"],
                "role": session["role"],
                "products_count": count_products(conn),
                "active_products_count": count_products(conn, active_only=True),
                "panels_count": count_panels(conn),
                "active_panels_count": count_panels(conn, active_only=True),
                "admins_count": int(
                    conn.execute("SELECT COUNT(*) AS n FROM admin_users").fetchone()["n"]
                ),
            }
        return Response.html(
            self.templates.page(
                "admin/dashboard.html",
                title="Dashboard",
                admin=True,
                csrf_token=session["csrf_token"],
                notice_html=Safe(""),
                **context,
            )
        )

    # ---------------------------------------------------------- admin products
    def _flash(self, message: str = "", *, kind: str = "ok") -> Safe:
        if not message:
            return Safe("")
        return Safe(f'<div class="notice {kind}">{escape(message)}</div>')

    def _product_rows(self, conn: sqlite3.Connection, csrf_token: str) -> str:
        products = list_products(conn)
        if not products:
            return '<tr><td colspan="9"><p class="empty">No products yet.</p></td></tr>'
        rows: list[str] = []
        for product in products:
            pid = int(product["id"])
            status_tag = (
                '<span class="tag ok">Active</span>'
                if product["active"]
                else '<span class="tag muted">Inactive</span>'
            )
            quota = _quota_label(product)
            rows.append(
                "<tr>"
                f"<td><strong>{escape(product['name'])}</strong></td>"
                f"<td><code>{escape(product['slug'])}</code></td>"
                f"<td>{escape(_plans_label(product))}</td>"
                f"<td>{escape(product['duration_days'])}d</td>"
                f"<td>{escape(quota)}</td>"
                f"<td>{escape(product['ip_limit'])}</td>"
                f"<td>{escape(format_idr(int(product['price_idr'])))}</td>"
                f"<td>{status_tag}</td>"
                '<td class="actions-cell">'
                f'<a class="btn small secondary" href="/admin/products/{pid}/edit">Edit</a>'
                f'<form method="post" action="/admin/products/{pid}/delete" class="inline row-actions">'
                f'<input type="hidden" name="_csrf" value="{escape(csrf_token)}">'
                '<button class="btn small danger" type="submit">Delete</button></form>'
                "</td></tr>"
            )
        return "".join(rows)

    def admin_products(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            rows_html = self._product_rows(conn, str(session["csrf_token"]))
        codes = {
            "created": ("Product created.", "ok"),
            "updated": ("Product updated.", "ok"),
            "deleted": ("Product deleted.", "ok"),
            "error": ("That action could not be completed.", "error"),
        }
        code = request.query_one("code")
        message, kind = codes.get(code, ("", "ok"))
        return Response.html(
            self.templates.page(
                "admin/products.html",
                title="Products",
                admin=True,
                csrf_token=session["csrf_token"],
                rows_html=Safe(rows_html),
                flash_html=self._flash(message, kind=kind),
            )
        )

    def _render_product_form(
        self,
        conn: sqlite3.Connection,
        session: sqlite3.Row,
        *,
        product_id: int | None = None,
        values: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
        status: int = 200,
    ) -> Response:
        panels = list_panels(conn)
        if values is None and product_id is not None:
            row = get_product(conn, product_id)
            if row is None:
                raise HTTPProblem(404, "Product not found")
            values = {
                "panel_id": row["panel_id"],
                "name": row["name"],
                "slug": row["slug"],
                "description": row["description"],
                "protocol": row["protocol"],
                "core": row["core"] or "",
                "duration_days": row["duration_days"],
                "quota_gb": "" if row["quota_gb"] is None else row["quota_gb"],
                "ip_limit": row["ip_limit"],
                "price_idr": row["price_idr"],
                "sort_order": row["sort_order"],
                "active": bool(row["active"]),
            }
        if values is None:
            default_panel = next((p["id"] for p in panels if p["active"]), None)
            if default_panel is None and panels:
                default_panel = panels[0]["id"]
            values = {
                "panel_id": "" if default_panel is None else default_panel,
                "name": "",
                "slug": "",
                "description": "",
                "protocol": "ssh",
                "core": "",
                "duration_days": 30,
                "quota_gb": "",
                "ip_limit": 1,
                "price_idr": "",
                "sort_order": 0,
                "active": True,
            }

        selected_panel = str(values.get("panel_id", ""))
        panel_options: list[str] = []
        for panel in panels:
            selected = " selected" if str(panel["id"]) == selected_panel else ""
            panel_options.append(
                f'<option value="{escape(panel["id"])}"{selected}>'
                f'{escape(panel["name"])}</option>'
            )
        if not panel_options:
            panel_options.append('<option value="">No panels — create a panel first</option>')

        selected_protocol = str(values.get("protocol", ""))
        protocol_options = "".join(
            f'<option value="{escape(p)}"'
            f'{" selected" if p == selected_protocol else ""}>'
            f"{escape(PROTOCOL_LABELS[p])}</option>"
            for p in PROTOCOLS
        )
        selected_core = str(values.get("core", "") or "")
        core_options_parts = ['<option value=""' + (" selected" if not selected_core else "") + ">— none —</option>"]
        for core in CORES:
            selected = " selected" if core == selected_core else ""
            core_options_parts.append(
                f'<option value="{escape(core)}"{selected}>{escape(CORE_LABELS[core])}</option>'
            )
        core_options = "".join(core_options_parts)

        errors_html = Safe("")
        if errors:
            items = "".join(f"<li>{escape(message)}</li>" for message in errors.values())
            errors_html = Safe(f'<ul class="errorlist">{items}</ul>')
        if not panels and not errors_html:
            errors_html = Safe(
                '<div class="notice error">Create a panel first before adding products.</div>'
            )

        heading = "Edit product" if product_id is not None else "New product"
        action = (
            f"/admin/products/{product_id}/edit"
            if product_id is not None
            else "/admin/products/new"
        )
        submit_label = "Save changes" if product_id is not None else "Create product"
        return Response.html(
            self.templates.page(
                "admin/product_form.html",
                title=heading,
                admin=True,
                csrf_token=session["csrf_token"],
                heading=heading,
                action=action,
                submit_label=submit_label,
                errors_html=errors_html,
                panel_options=Safe("".join(panel_options)),
                protocol_options=Safe(protocol_options),
                core_options=Safe(core_options),
                active_checked=Safe("checked") if parse_bool(values.get("active")) else Safe(""),
                **{
                    key: values.get(key, "")
                    for key in (
                        "name",
                        "slug",
                        "description",
                        "duration_days",
                        "quota_gb",
                        "ip_limit",
                        "price_idr",
                        "sort_order",
                    )
                },
            ),
            status=status,
        )

    def admin_product_new_get(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            return self._render_product_form(conn, session)

    def admin_product_new_post(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None and form is not None
            try:
                create_product(conn, form)
            except ValidationError as exc:
                return self._render_product_form(
                    conn, session, values=form, errors=exc.errors, status=400
                )
        log.info(
            "admin created product",
            extra={"fields": {"admin": session["username"], "slug": form.get("slug", "")}},
        )
        return Response.redirect("/admin/products?code=created", status=303)

    def _parse_product_id(self, product_id: str) -> int:
        if not product_id.isdigit() or len(product_id) > 18 or int(product_id) <= 0:
            raise HTTPProblem(404, "Product not found")
        return int(product_id)

    def admin_product_edit_get(self, request: Request, product_id: str) -> Response:
        pid = self._parse_product_id(product_id)
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            return self._render_product_form(conn, session, product_id=pid)

    def admin_product_edit_post(self, request: Request, product_id: str) -> Response:
        pid = self._parse_product_id(product_id)
        with self.db.session() as conn:
            session, form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None and form is not None
            try:
                update_product(conn, pid, form)
            except LookupError:
                raise HTTPProblem(404, "Product not found") from None
            except ValidationError as exc:
                return self._render_product_form(
                    conn, session, product_id=pid, values=form, errors=exc.errors, status=400
                )
        log.info(
            "admin updated product",
            extra={"fields": {"admin": session["username"], "product_id": pid}},
        )
        return Response.redirect("/admin/products?code=updated", status=303)

    def admin_product_delete(self, request: Request, product_id: str) -> Response:
        pid = self._parse_product_id(product_id)
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None
            try:
                deleted = delete_product(conn, pid)
            except ValidationError:
                return Response.redirect("/admin/products?code=error", status=303)
            if not deleted:
                raise HTTPProblem(404, "Product not found")
        log.info(
            "admin deleted product",
            extra={"fields": {"admin": session["username"], "product_id": pid}},
        )
        return Response.redirect("/admin/products?code=deleted", status=303)

    # ------------------------------------------------------------ admin panels
    def _panel_rows(self, conn: sqlite3.Connection, csrf_token: str) -> str:
        panels = list_panels(conn)
        if not panels:
            return '<tr><td colspan="5"><p class="empty">No panels yet.</p></td></tr>'
        rows: list[str] = []
        token_labels = {
            "ok": ("token ok", "ok"),
            "missing": ("token missing", "bad"),
            "empty": ("token empty", "bad"),
            "insecure": ("token insecure", "bad"),
            "not_file": ("token invalid", "bad"),
        }
        for panel in panels:
            pid = int(panel["id"])
            active_tag = (
                '<span class="tag ok">Active</span>'
                if panel["active"]
                else '<span class="tag muted">Inactive</span>'
            )
            status_key = token_file_status(panel["token_file"])
            label, kind = token_labels.get(status_key, ("token unknown", "muted"))
            token_tag = f'<span class="tag {kind}">{escape(label)}</span>'
            rows.append(
                "<tr>"
                f"<td><strong>{escape(panel['name'])}</strong></td>"
                f"<td><code>{escape(panel['base_url'])}</code></td>"
                f"<td><code>{escape(panel['token_file'])}</code> {token_tag}</td>"
                f"<td>{active_tag}</td>"
                '<td class="actions-cell">'
                f'<a class="btn small secondary" href="/admin/panels/{pid}/edit">Edit</a>'
                f'<form method="post" action="/admin/panels/{pid}/ping" class="inline row-actions">'
                f'<input type="hidden" name="_csrf" value="{escape(csrf_token)}">'
                '<button class="btn small secondary" type="submit">Ping</button></form>'
                f'<form method="post" action="/admin/panels/{pid}/delete" class="inline row-actions">'
                f'<input type="hidden" name="_csrf" value="{escape(csrf_token)}">'
                '<button class="btn small danger" type="submit">Delete</button></form>'
                "</td></tr>"
            )
        return "".join(rows)

    def admin_panels(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            rows_html = self._panel_rows(conn, str(session["csrf_token"]))
        message = ""
        kind = "ok"
        code = request.query_one("code")
        ping = request.query_one("ping")
        if code == "created":
            message = "Panel created."
        elif code == "updated":
            message = "Panel updated."
        elif code == "deleted":
            message = "Panel deleted."
        elif code == "error":
            message, kind = "That action could not be completed.", "error"
        elif ping == "ok":
            message = "Panel ping succeeded."
        elif ping == "fail":
            message, kind = "Panel ping failed. Check the token file and panel logs.", "error"
        return Response.html(
            self.templates.page(
                "admin/panels.html",
                title="Panels",
                admin=True,
                csrf_token=session["csrf_token"],
                rows_html=Safe(rows_html),
                flash_html=self._flash(message, kind=kind),
            )
        )

    def _render_panel_form(
        self,
        session: sqlite3.Row,
        *,
        panel_id: int | None = None,
        values: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
        status: int = 200,
    ) -> Response:
        if values is None and panel_id is not None:
            raise RuntimeError("values must be supplied for an existing panel")
        if values is None:
            values = {
                "name": "",
                "base_url": self.config.panel_base_url,
                "token_file": str(self.config.panel_token_file),
                "active": True,
            }
        errors_html = Safe("")
        if errors:
            items = "".join(f"<li>{escape(message)}</li>" for message in errors.values())
            errors_html = Safe(f'<ul class="errorlist">{items}</ul>')
        heading = "Edit panel" if panel_id is not None else "New panel"
        action = f"/admin/panels/{panel_id}/edit" if panel_id is not None else "/admin/panels/new"
        submit_label = "Save changes" if panel_id is not None else "Create panel"
        return Response.html(
            self.templates.page(
                "admin/panel_form.html",
                title=heading,
                admin=True,
                csrf_token=session["csrf_token"],
                heading=heading,
                action=action,
                submit_label=submit_label,
                errors_html=errors_html,
                active_checked=Safe("checked") if parse_bool(values.get("active")) else Safe(""),
                name=values.get("name", ""),
                base_url=values.get("base_url", ""),
                token_file=values.get("token_file", ""),
            ),
            status=status,
        )

    def admin_panel_new_get(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
        return self._render_panel_form(session)

    def admin_panel_new_post(self, request: Request) -> Response:
        with self.db.session() as conn:
            session, form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None and form is not None
            try:
                create_panel(conn, form)
            except ValidationError as exc:
                return self._render_panel_form(
                    session, values=form, errors=exc.errors, status=400
                )
        log.info(
            "admin created panel",
            extra={"fields": {"admin": session["username"], "name": form.get("name", "")}},
        )
        return Response.redirect("/admin/panels?code=created", status=303)

    def _parse_panel_id(self, panel_id: str) -> int:
        if not panel_id.isdigit() or len(panel_id) > 18 or int(panel_id) <= 0:
            raise HTTPProblem(404, "Panel not found")
        return int(panel_id)

    def admin_panel_edit_get(self, request: Request, panel_id: str) -> Response:
        pid = self._parse_panel_id(panel_id)
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request, require_csrf=False)
            if error is not None:
                return error
            assert session is not None
            panel = get_panel(conn, pid)
        if panel is None:
            raise HTTPProblem(404, "Panel not found")
        values = {
            "name": panel["name"],
            "base_url": panel["base_url"],
            "token_file": panel["token_file"],
            "active": bool(panel["active"]),
        }
        return self._render_panel_form(session, panel_id=pid, values=values)

    def admin_panel_edit_post(self, request: Request, panel_id: str) -> Response:
        pid = self._parse_panel_id(panel_id)
        with self.db.session() as conn:
            session, form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None and form is not None
            try:
                update_panel(conn, pid, form)
            except LookupError:
                raise HTTPProblem(404, "Panel not found") from None
            except ValidationError as exc:
                return self._render_panel_form(
                    session, panel_id=pid, values=form, errors=exc.errors, status=400
                )
        log.info(
            "admin updated panel",
            extra={"fields": {"admin": session["username"], "panel_id": pid}},
        )
        return Response.redirect("/admin/panels?code=updated", status=303)

    def admin_panel_delete(self, request: Request, panel_id: str) -> Response:
        pid = self._parse_panel_id(panel_id)
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None
            try:
                deleted = delete_panel(conn, pid)
            except ValidationError:
                return Response.redirect("/admin/panels?code=error", status=303)
            if not deleted:
                raise HTTPProblem(404, "Panel not found")
        log.info(
            "admin deleted panel",
            extra={"fields": {"admin": session["username"], "panel_id": pid}},
        )
        return Response.redirect("/admin/panels?code=deleted", status=303)

    def admin_panel_ping(self, request: Request, panel_id: str) -> Response:
        pid = self._parse_panel_id(panel_id)
        with self.db.session() as conn:
            session, _form, error = self._require_admin(conn, request)
            if error is not None:
                return error
            assert session is not None
            panel = get_panel(conn, pid)
        if panel is None:
            raise HTTPProblem(404, "Panel not found")
        timeout = min(float(self.config.panel_timeout), 10.0)
        ok, detail = ping_panel(panel, timeout=timeout)
        log.log(
            logging.INFO if ok else logging.WARNING,
            "admin panel ping",
            extra={
                "fields": {
                    "admin": session["username"],
                    "panel_id": pid,
                    "panel_name": panel["name"],
                    "ok": ok,
                    "detail": detail if not ok else "ok",
                }
            },
        )
        return Response.redirect(f"/admin/panels?ping={'ok' if ok else 'fail'}", status=303)
