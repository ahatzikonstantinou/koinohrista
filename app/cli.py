"""Headless stdlib CLI for Koinohrista administration (RPi4 & SaaS operations).

Usage:
    python -m app.cli create-admin --org-name "My Building" --email admin@example.com
    python -m app.cli create-admin --org-name "My Building" --email admin@example.com --password-stdin
    python -m app.cli grant-grace --org <org_uuid> --days 14 --reason "Bank transfer pending"
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from sqlalchemy.orm import Session

from app.database import SessionLocal, init_database
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.services.setup_service import FirstRunSetupService, SetupError


def build_parser() -> argparse.ArgumentParser:
    """Build the stdlib argparse CLI parser."""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Koinohrista headless administrative CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_admin = subparsers.add_parser(
        "create-admin",
        help="Bootstrap the initial organization and platform-admin user (only when iam_users == 0).",
    )
    create_admin.add_argument("--org-name", required=True, help="Initial organization display name.")
    create_admin.add_argument("--email", required=True, help="Platform-admin login email address.")
    create_admin.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the admin password from stdin instead of interactive getpass prompt.",
    )
    create_admin.add_argument(
        "--no-dual-role",
        action="store_true",
        help="Assign only org_admin without building_admin + unit_owner dual-role.",
    )
    create_admin.add_argument(
        "--lang",
        default="el",
        choices=("el", "en"),
        help="Preferred UI language (default: el).",
    )
    create_admin.add_argument(
        "--property-country",
        help="Installed country pack for the properties. Required when multiple packs are installed.",
    )
    create_admin.add_argument(
        "--property-subdivision",
        help="Property subdivision code from the country pack. Required when ambiguous.",
    )
    create_admin.add_argument(
        "--property-time-zone",
        help="IANA time zone from the country pack. Required when ambiguous.",
    )
    create_admin.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output to stdout.",
    )
    create_admin.add_argument(
        "--skip-init-db",
        action="store_true",
        help="Skip running Alembic migrations before executing.",
    )

    grant_grace = subparsers.add_parser(
        "grant-grace",
        help="Grant a temporary SaaS grace period to an organization.",
    )
    grant_grace.add_argument("--org", required=True, help="Target organization public_uuid.")
    grant_grace.add_argument("--days", required=True, type=int, help="Grace period duration in days (1-365).")
    grant_grace.add_argument("--reason", required=True, help="Audit reason for granting the grace period.")
    grant_grace.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output to stdout.",
    )
    grant_grace.add_argument(
        "--skip-init-db",
        action="store_true",
        help="Skip running Alembic migrations before executing.",
    )

    return parser


def _read_password_interactive(*, err: TextIO) -> str | None:
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Error: Passwords do not match.", file=err)
        return None
    return password


def _read_password_stdin(*, stdin: TextIO) -> str:
    return stdin.read().rstrip("\r\n")


def _run_create_admin(
    args: argparse.Namespace,
    service: FirstRunSetupService,
    *,
    stdin: TextIO,
    out: TextIO,
    err: TextIO,
) -> int:
    if args.password_stdin:
        password = _read_password_stdin(stdin=stdin)
    else:
        password = _read_password_interactive(err=err)
        if password is None:
            return 1

    result = service.complete_first_run_setup(
        org_name=args.org_name,
        email=args.email,
        password=password,
        enable_dual_role=not args.no_dual_role,
        ui_language=args.lang,
        property_country_code=args.property_country,
        property_subdivision=args.property_subdivision,
        property_time_zone=args.property_time_zone,
    )
    payload = {
        "status": "ok",
        "organization_uuid": result.organization.public_uuid,
        "organization_name": result.organization.name,
        "property_country_code": result.organization.property_country_code,
        "property_subdivision": result.organization.property_subdivision,
        "property_time_zone": result.organization.property_time_zone,
        "user_uuid": result.user.public_uuid,
        "email": result.user.email,
        "is_platform_admin": result.user.is_platform_admin,
        "roles": [role.role for role in result.roles],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False), file=out)
    else:
        print(
            f"Admin account created: email={payload['email']} "
            f"org_uuid={payload['organization_uuid']} "
            f"user_uuid={payload['user_uuid']} "
            f"roles={','.join(payload['roles'])}",
            file=out,
        )
    return 0


def _run_grant_grace(
    args: argparse.Namespace,
    service: FirstRunSetupService,
    *,
    out: TextIO,
) -> int:
    result = service.grant_grace_period(
        organization_uuid=args.org,
        days=args.days,
        reason=args.reason,
        via_cli=True,
    )
    payload = {
        "status": "ok",
        "organization_uuid": result.organization.public_uuid,
        "previous_status": result.previous_status,
        "subscription_status": result.organization.subscription_status,
        "grace_ends_at": result.grace_ends_at.isoformat(),
        "days": result.days,
        "reason": result.reason,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False), file=out)
    else:
        print(
            f"Grace period granted: org_uuid={payload['organization_uuid']} "
            f"status={payload['subscription_status']} "
            f"grace_ends_at={payload['grace_ends_at']} "
            f"days={payload['days']}",
            file=out,
        )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: Callable[[], Session] | None = None,
    init_db: bool = True,
    service_factory: Callable[[SQLAlchemyIAMRepository], FirstRunSetupService] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the Koinohrista CLI and return an integer process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    if init_db and not getattr(args, "skip_init_db", False):
        init_database()

    owns_session = session_factory is None
    factory = SessionLocal if session_factory is None else session_factory
    session = factory()
    try:
        iam_repo = SQLAlchemyIAMRepository(session)
        service = (
            service_factory(iam_repo)
            if service_factory is not None
            else FirstRunSetupService(iam_repo)
        )
        if args.command == "create-admin":
            code = _run_create_admin(args, service, stdin=in_stream, out=out_stream, err=err_stream)
        elif args.command == "grant-grace":
            code = _run_grant_grace(args, service, out=out_stream)
        else:
            print(f"Error: Unknown command {args.command!r}", file=err_stream)
            code = 2

        if code == 0:
            session.commit()
        else:
            session.rollback()
        return code
    except (SetupError, ValueError) as exc:
        session.rollback()
        print(f"Error: {exc}", file=err_stream)
        return 1
    finally:
        if owns_session:
            session.close()


if __name__ == "__main__":
    raise SystemExit(main())
