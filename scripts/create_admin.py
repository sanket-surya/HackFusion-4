"""Secure initial administrator provisioning CLI (no hardcoded passwords).

Usage:
    python scripts/create_admin.py --email admin@example.gov --name "District Admin"
    (Prompts securely for password, or reads SUTRA_ADMIN_PASSWORD env var.)
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import get_settings
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.services.auth_service import create_user_account, serialize_user


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision an initial Sutra AI admin account.")
    parser.add_argument("--email", required=True, help="Administrator email address.")
    parser.add_argument("--name", required=True, help="Administrator full name.")
    parser.add_argument(
        "--department-id", default=None, help="Optional department_id from department_directory."
    )
    args = parser.parse_args()

    password = os.getenv("SUTRA_ADMIN_PASSWORD") or getpass.getpass(
        "Admin password (min 8 chars): "
    )
    if len(password) < 8:
        print("Error: Password must be at least 8 characters.", file=sys.stderr)
        return 1

    settings = get_settings()
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session, system_rls_context(session):
        user = create_user_account(
            session,
            email=args.email,
            full_name=args.name,
            password=password,
            role="admin",
            department_id=args.department_id,
        )
        print("Provisioned admin user:", serialize_user(user))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
