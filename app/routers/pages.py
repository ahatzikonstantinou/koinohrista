"""FastAPI v2 HTML Shells, Portal Registry & PWA Manifest Router.

Serves the Main Workspace Shell (``/``) and declarative Minimal Portal Shells
registered in ``PORTAL_SHELLS`` (currently ``/portal/tenant``, ready for Wave 2
``/portal/field`` and ``/portal/agent``), together with their independent PWA
``manifest.json`` files and strict security headers.
"""

from __future__ import annotations

from dataclasses import dataclass
import html
from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.iam.dependencies import get_iam_repository
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.services.setup_service import FirstRunSetupService

FRONTEND_DIR: Final[Path] = Path(__file__).resolve().parent.parent / "frontend"

_HTML_SECURITY_HEADERS: Final[dict[str, str]] = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
}

_MANIFEST_SECURITY_HEADERS: Final[dict[str, str]] = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


@dataclass(frozen=True, slots=True)
class PortalShellSpec:
    """Declarative specification for a Main Workspace or Minimal Portal shell."""

    slug: str
    route_path: str
    manifest_route_path: str
    html_relative_path: str
    manifest_relative_path: str
    title: str


MAIN_WORKSPACE_SHELL: Final[PortalShellSpec] = PortalShellSpec(
    slug="main",
    route_path="/",
    manifest_route_path="/manifest.json",
    html_relative_path="index.html",
    manifest_relative_path="manifest.json",
    title="Κοινόχρηστα",
)

# Wave 2 portals (`/portal/field`, `/portal/agent`) are added declaratively here.
PORTAL_SHELLS: Final[dict[str, PortalShellSpec]] = {
    "tenant": PortalShellSpec(
        slug="tenant",
        route_path="/portal/tenant",
        manifest_route_path="/portal/tenant/manifest.json",
        html_relative_path="portals/tenant.html",
        manifest_relative_path="portals/tenant.manifest.json",
        title="Κοινόχρηστα — Πύλη Ενοίκου",
    ),
}


def _resolve_frontend_asset(relative_path: str) -> Path:
    """Resolve an asset path safely inside ``FRONTEND_DIR``."""
    base_dir = FRONTEND_DIR.resolve()
    target = (base_dir / relative_path).resolve()
    if not target.is_relative_to(base_dir):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
    return target


def _serve_shell_html(spec: PortalShellSpec) -> Response:
    """Serve the shell HTML file if present, or a minimal HTML5 bootstrap fallback."""
    html_path = _resolve_frontend_asset(spec.html_relative_path)
    if html_path.is_file():
        return FileResponse(
            path=html_path,
            media_type="text/html; charset=utf-8",
            headers=_HTML_SECURITY_HEADERS,
        )

    escaped_title = html.escape(spec.title, quote=True)
    escaped_manifest = html.escape(spec.manifest_route_path, quote=True)
    escaped_slug = html.escape(spec.slug, quote=True)
    fallback_html = (
        "<!doctype html>\n"
        '<html lang="el" dir="ltr" data-theme="light" data-accent="warm" data-font-scale="100">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{escaped_title}</title>\n"
        f'  <link rel="manifest" href="{escaped_manifest}">\n'
        '  <link rel="stylesheet" href="/static/css/tokens.css">\n'
        "</head>\n"
        f'<body data-shell="{escaped_slug}">\n'
        '  <main id="app-root"></main>\n'
        "</body>\n"
        "</html>\n"
    )
    return HTMLResponse(
        content=fallback_html,
        status_code=status.HTTP_200_OK,
        headers=_HTML_SECURITY_HEADERS,
    )


def _serve_shell_manifest(spec: PortalShellSpec) -> Response:
    """Serve the shell's independent PWA manifest JSON."""
    manifest_path = _resolve_frontend_asset(spec.manifest_relative_path)
    if not manifest_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Manifest not found.",
        )
    return FileResponse(
        path=manifest_path,
        media_type="application/manifest+json; charset=utf-8",
        headers=_MANIFEST_SECURITY_HEADERS,
    )


def _register_shell_routes(
    target_router: APIRouter,
    spec: PortalShellSpec,
    *,
    register_html: bool = True,
) -> None:
    """Register HTML (optional) and PWA manifest GET routes for a shell specification."""

    def _html_endpoint() -> Response:
        return _serve_shell_html(spec)

    def _manifest_endpoint() -> Response:
        return _serve_shell_manifest(spec)

    _html_endpoint.__name__ = f"serve_shell_{spec.slug}_html"
    _manifest_endpoint.__name__ = f"serve_shell_{spec.slug}_manifest"

 
    if register_html:
        target_router.add_api_route(
            spec.route_path,
            _html_endpoint,
            methods=["GET"],
            response_class=HTMLResponse,
            include_in_schema=False,
        )
    target_router.add_api_route(
        spec.manifest_route_path,
        _manifest_endpoint,
        methods=["GET"],
        include_in_schema=False,
    )


SETUP_SHELL: Final[PortalShellSpec] = PortalShellSpec(
    slug="setup",
    route_path="/setup",
    manifest_route_path="/manifest.json",
    html_relative_path="setup.html",
    manifest_relative_path="manifest.json",
    title="Κοινόχρηστα — Αρχική Ρύθμιση",
)

CLAIM_SHELL: Final[PortalShellSpec] = PortalShellSpec(
    slug="claim",
    route_path="/claim",
    manifest_route_path="/manifest.json",
    html_relative_path="claim.html",
    manifest_relative_path="manifest.json",
    title="Κοινόχρηστα — Ενεργοποίηση Πρόσκλησης",
)

router = APIRouter(tags=["pages-v2"])
_register_shell_routes(router, MAIN_WORKSPACE_SHELL, register_html=False)


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def serve_main_workspace(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> Response:
    """Serve the main shell, or redirect to ``/setup`` while zero users exist."""
    if FirstRunSetupService(iam_repo).is_setup_required():
        return RedirectResponse(
            url="/setup",
            status_code=status.HTTP_303_SEE_OTHER,
            headers=_HTML_SECURITY_HEADERS,
        )
    return _serve_shell_html(MAIN_WORKSPACE_SHELL)


@router.get("/setup", response_class=HTMLResponse, include_in_schema=False)
def serve_setup(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> Response:
    """Serve First-Run Setup / Self-Registration shell only when either is available."""
    service = FirstRunSetupService(iam_repo)
    if not (service.is_setup_required() or service.is_self_registration_enabled()):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found.",
            headers=_HTML_SECURITY_HEADERS,
        )
    return _serve_shell_html(SETUP_SHELL)


@router.get("/claim", response_class=HTMLResponse, include_in_schema=False)
def serve_claim() -> Response:
    """Serve the Invite-to-Claim shell."""
    return _serve_shell_html(CLAIM_SHELL)


for _portal_spec in PORTAL_SHELLS.values():
    _register_shell_routes(router, _portal_spec)
