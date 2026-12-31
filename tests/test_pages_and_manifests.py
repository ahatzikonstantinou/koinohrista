"""Tests for Static Mount, HTML Shells, PORTAL_SHELLS Registry & PWA Manifests."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.db.models import IamUser

import app.routers.pages as pages_mod
from app.routers.pages import (
    MAIN_WORKSPACE_SHELL,
    PORTAL_SHELLS,
    PortalShellSpec,
    _register_shell_routes,
    _resolve_frontend_asset,
)


def _assert_security_headers(headers) -> None:
    assert headers.get("referrer-policy") == "no-referrer"
    assert headers.get("x-content-type-options") == "nosniff"


@pytest.fixture()
def seeded_users(db_session: Session) -> None:
    """Ensure at least one user exists so First-Run Setup is no longer required."""
    db_session.add(IamUser(email="seed@example.com"))
    db_session.commit()


def test_root_redirects_to_setup_when_no_users(client: TestClient) -> None:
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup"
    _assert_security_headers(resp.headers)
    assert "no-store" in resp.headers.get("cache-control", "")


def test_root_serves_index_when_users_exist(client: TestClient, seeded_users: None) -> None:
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")


def test_setup_served_on_empty_db(client: TestClient) -> None:
    resp = client.get("/setup")
    assert resp.status_code == 200
    _assert_security_headers(resp.headers)


def test_setup_404_when_users_exist_and_self_registration_disabled(
    client: TestClient, seeded_users: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "false")
    resp = client.get("/setup")
    assert resp.status_code == 404
    _assert_security_headers(resp.headers)


def test_setup_200_when_users_exist_and_self_registration_enabled(
    client: TestClient, seeded_users: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "true")
    resp = client.get("/setup")
    assert resp.status_code == 200
    _assert_security_headers(resp.headers)


def test_claim_served(client: TestClient) -> None:
    resp = client.get("/claim")
    assert resp.status_code == 200
    _assert_security_headers(resp.headers)


def test_main_workspace_html_route_and_headers(client: TestClient, seeded_users: None) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    _assert_security_headers(resp.headers)
    assert "no-store" in resp.headers.get("cache-control", "")
    assert 'href="/manifest.json"' in resp.text


def test_tenant_portal_html_route_and_headers(client: TestClient) -> None:
    resp = client.get("/portal/tenant")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    _assert_security_headers(resp.headers)
    assert "no-store" in resp.headers.get("cache-control", "")
    assert 'href="/portal/tenant/manifest.json"' in resp.text


def test_main_pwa_manifest_independent_and_valid(client: TestClient) -> None:
    resp = client.get("/manifest.json")
    assert resp.status_code == 200
    assert "manifest+json" in resp.headers["content-type"]
    _assert_security_headers(resp.headers)

    manifest = resp.json()
    assert manifest["id"] == "/"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["icons"]
    for icon in manifest["icons"]:
        src = icon["src"]
        assert src.startswith("/static/")
        icon_resp = client.get(src)
        assert icon_resp.status_code == 200
        assert icon_resp.headers["content-type"].startswith("image/svg+xml")
        _assert_security_headers(icon_resp.headers)


def test_tenant_pwa_manifest_independent_from_main(client: TestClient) -> None:
    main_manifest = client.get("/manifest.json").json()
    resp = client.get("/portal/tenant/manifest.json")
    assert resp.status_code == 200
    assert "manifest+json" in resp.headers["content-type"]
    _assert_security_headers(resp.headers)

    tenant_manifest = resp.json()
    assert tenant_manifest["id"] == "/portal/tenant"
    assert tenant_manifest["start_url"] == "/portal/tenant"
    assert tenant_manifest["scope"] == "/portal/tenant"
    assert tenant_manifest["display"] == "standalone"
    assert tenant_manifest["start_url"] != main_manifest["start_url"]
    assert tenant_manifest["scope"] != main_manifest["scope"]
    assert tenant_manifest["name"] != main_manifest["name"]
    assert tenant_manifest["icons"]
    for icon in tenant_manifest["icons"]:
        src = icon["src"]
        assert src.startswith("/static/")
        icon_resp = client.get(src)
        assert icon_resp.status_code == 200
        _assert_security_headers(icon_resp.headers)


def test_static_mount_serves_frontend_assets_with_security_headers(client: TestClient) -> None:
    css_resp = client.get("/static/css/tokens.css")
    assert css_resp.status_code == 200
    assert css_resp.headers["content-type"].startswith("text/css")
    _assert_security_headers(css_resp.headers)

    js_resp = client.get("/static/js/utils.js")
    assert js_resp.status_code == 200
    assert "javascript" in js_resp.headers["content-type"]
    _assert_security_headers(js_resp.headers)

    locale_resp = client.get("/static/locales/el.json")
    assert locale_resp.status_code == 200
    assert locale_resp.headers["content-type"].startswith("application/json")
    _assert_security_headers(locale_resp.headers)


def test_static_and_portal_path_traversal_and_unknown_routes(client: TestClient) -> None:
    assert client.get("/portal/unknown").status_code == 404
    assert client.get("/static/../database.py").status_code == 404
    assert client.get("/static/%2e%2e/database.py").status_code == 404

    with pytest.raises(HTTPException) as exc_info:
        _resolve_frontend_asset("../database.py")
    assert exc_info.value.status_code == 404


def test_portal_shells_registry_extensibility_and_disk_html_serving(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert MAIN_WORKSPACE_SHELL.route_path == "/"
    assert "tenant" in PORTAL_SHELLS
    assert PORTAL_SHELLS["tenant"].route_path == "/portal/tenant"
    assert PORTAL_SHELLS["tenant"].manifest_route_path == "/portal/tenant/manifest.json"

    portals_dir = tmp_path / "portals"
    portals_dir.mkdir(parents=True)
    (portals_dir / "field.html").write_text(
        '<!doctype html><html><head><link rel="manifest" href="/portal/field/manifest.json"></head>'
        "<body>Field Shell</body></html>",
        encoding="utf-8",
    )
    (portals_dir / "field.manifest.json").write_text(
        '{"start_url": "/portal/field", "scope": "/portal/field"}',
        encoding="utf-8",
    )
    monkeypatch.setattr(pages_mod, "FRONTEND_DIR", tmp_path)

    field_spec = PortalShellSpec(
        slug="field",
        route_path="/portal/field",
        manifest_route_path="/portal/field/manifest.json",
        html_relative_path="portals/field.html",
        manifest_relative_path="portals/field.manifest.json",
        title="Field Portal",
    )
    test_router = APIRouter()
    _register_shell_routes(test_router, field_spec)
    mini_app = FastAPI()
    mini_app.include_router(test_router)

    with TestClient(mini_app) as mini_client:
        html_resp = mini_client.get("/portal/field")
        assert html_resp.status_code == 200
        assert "Field Shell" in html_resp.text
        _assert_security_headers(html_resp.headers)

        manifest_resp = mini_client.get("/portal/field/manifest.json")
        assert manifest_resp.status_code == 200
        assert manifest_resp.json()["start_url"] == "/portal/field"
        _assert_security_headers(manifest_resp.headers)


def test_main_workspace_shell_html_and_module_contracts(
    client: TestClient, seeded_users: None
) -> None:
    import json
    import re

    resp = client.get("/")
    assert resp.status_code == 200
    html_text = resp.text

    for expected in (
        'data-shell="main"',
        '<header class="topbar"',
        'id="building-select"',
        'id="period-month-select"',
        'id="period-year-select"',
        'id="workspace-switcher-wrap"',
        'data-guide-id="guide-toggle-btn"',
        'id="accessibility-popover"',
        'popover="auto"',
        'id="sidebar-nav"',
        '<main id="view-root"',
        'id="mobile-nav"',
        'id="fab-quick-action"',
        '<dialog id="login-dialog"',
        'src="/static/js/main_shell.js"',
    ):
        assert expected in html_text, f"Missing {expected!r} in index.html"

    # Never use type="number" or place data-guide-id inside <dialog> modals
    assert 'type="number"' not in html_text
    for dialog_block in re.findall(r"<dialog\b.*?</dialog>", html_text, flags=re.DOTALL):
        assert "data-guide-id" not in dialog_block

    js_resp = client.get("/static/js/main_shell.js")
    assert js_resp.status_code == 200
    _assert_security_headers(js_resp.headers)
    js_text = js_resp.text
    assert len(js_text.splitlines()) <= 450
    controls_resp = client.get("/static/js/_shell_controls.js")
    assert controls_resp.status_code == 200
    _assert_security_headers(controls_resp.headers)
    controls_text = controls_resp.text
    assert len(controls_text.splitlines()) <= 450

    for token in (
        "fetchUiContext",
        "setUnauthorizedHandler",
        "ctx.shell_url",
        "./views/${resolvedId}.js",
        "guideToggleRequested",
    ):
        assert token in js_text, f"Missing {token!r} in main_shell.js"
    assert "patchUiPreferences" in controls_text
    assert "updateActiveRoles" in controls_text

    for view_path in (
        "/static/js/views/dashboard.js",
        "/static/js/views/units.js",
        "/static/js/views/building.js",
        "/static/js/views/leases.js",
        "/static/js/views/_heating_oil_renderers.js",
        "/static/js/views/_units_renderers.js",
        "/static/js/views/_unit_drawer.js",
        "/static/js/views/_unit_drawer_sections.js",
        "/static/js/views/_quick_payment_dialog.js",
    ):
        view_resp = client.get(view_path)
        assert view_resp.status_code == 200, f"Failed to serve {view_path}"
        assert "javascript" in view_resp.headers["content-type"]
        _assert_security_headers(view_resp.headers)

    locales_dir = Path(__file__).resolve().parent.parent / "app" / "frontend" / "locales"
    el_data = json.loads((locales_dir / "el.json").read_text(encoding="utf-8"))
    en_data = json.loads((locales_dir / "en.json").read_text(encoding="utf-8"))

    def _has_key(data: dict, dotted: str) -> bool:
        cur: object = data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
        return isinstance(cur, str)

    attr_keys = re.findall(
        r"""data-i18n(?:-(?:aria|placeholder|title))?=["']([a-zA-Z0-9_.-]+)["']""",
        html_text,
    )
    js_keys = re.findall(r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""", js_text + "\n" + controls_text)
    for key in set(attr_keys) | set(js_keys):
        assert _has_key(el_data, key), f"Missing i18n key {key!r} in el.json"
        assert _has_key(en_data, key), f"Missing i18n key {key!r} in en.json"


def test_tenant_portal_shell_html_zero_admin_chrome_and_js_contracts(client: TestClient) -> None:
    import json
    import re

    resp = client.get("/portal/tenant")
    assert resp.status_code == 200
    _assert_security_headers(resp.headers)
    html_text = resp.text

    for expected in (
        'data-shell="tenant"',
        'href="/portal/tenant/manifest.json"',
        'href="/static/css/tokens.css"',
        'href="/static/css/base.css"',
        'href="/static/css/portal.css"',
        '<header class="portal-header">',
        'id="return-to-management-btn"',
        'id="period-month-select"',
        'id="period-year-select"',
        'id="portal-help-popover"',
        'id="accessibility-popover"',
        'popover="auto"',
        '<main id="portal-root"',
        '<dialog id="login-dialog"',
        'src="/static/js/portals/tenant_portal.js"',
    ):
        assert expected in html_text, f"Missing {expected!r} in portals/tenant.html"

    # Minimal Portal rules: zero admin chrome & zero sticky [ ? ] wizard bar
    for forbidden in (
        "/static/css/workspace.css",
        'id="sidebar-nav"',
        'id="mobile-nav"',
        'id="fab-quick-action"',
        'id="guide-toggle-btn"',
        'data-guide-id="guide-toggle-btn"',
        'type="number"',
    ):
        assert forbidden not in html_text, f"Forbidden {forbidden!r} in portals/tenant.html"

    for dialog_block in re.findall(r"<dialog\b.*?</dialog>", html_text, flags=re.DOTALL):
        assert "data-guide-id" not in dialog_block

    portal_js_resp = client.get("/static/js/portals/tenant_portal.js")
    assert portal_js_resp.status_code == 200
    assert "javascript" in portal_js_resp.headers["content-type"]
    _assert_security_headers(portal_js_resp.headers)
    portal_js = portal_js_resp.text
    assert len(portal_js.splitlines()) <= 450

    renderers_resp = client.get("/static/js/portals/_tenant_portal_renderers.js")
    assert renderers_resp.status_code == 200
    assert "javascript" in renderers_resp.headers["content-type"]
    _assert_security_headers(renderers_resp.headers)
    renderers_js = renderers_resp.text
    assert len(renderers_js.splitlines()) <= 450

    for token in (
        "initTenantPortal",
        "fetchTenantPortal",
        "switchWorkspace",
        "return_to_management_url",
        "return_to_management_role",
        "periodChanged",
        "beforeinstallprompt",
    ):
        assert token in portal_js, f"Missing {token!r} in tenant_portal.js"

    for token in (
        "trust-banner--verified",
        "trust-banner--unverified",
        "is_first_payment",
        "last_payment_amount",
        "receipt_pdf_url",
        "notice_pdf_url",
        "pwa-install-card",
        "disclosure",
    ):
        assert token in renderers_js, f"Missing {token!r} in _tenant_portal_renderers.js"

    payment_dialog = client.get("/static/js/portals/_tenant_payment_dialog.js")
    assert payment_dialog.status_code == 200
    for token in ("bindCopyHelper", "copy-helper-btn"):
        assert token in payment_dialog.text

    locales_dir = Path(__file__).resolve().parent.parent / "app" / "frontend" / "locales"
    el_data = json.loads((locales_dir / "el.json").read_text(encoding="utf-8"))
    en_data = json.loads((locales_dir / "en.json").read_text(encoding="utf-8"))

    def _has_key(data: dict, dotted: str) -> bool:
        cur: object = data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
        return isinstance(cur, str)

    attr_keys = re.findall(
        r"""data-i18n(?:-(?:aria|placeholder|title))?=["']([a-zA-Z0-9_.-]+)["']""",
        html_text,
    )
    js_keys = re.findall(
        r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""",
        portal_js + "\n" + renderers_js,
    )
    for key in set(attr_keys) | set(js_keys):
        assert _has_key(el_data, key), f"Missing i18n key {key!r} in el.json"
        assert _has_key(en_data, key), f"Missing i18n key {key!r} in en.json"


