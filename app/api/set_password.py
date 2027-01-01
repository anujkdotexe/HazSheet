"""CLI to set or change the local API user password via getpass (never CLI args)."""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import replace
from pathlib import Path

from sds_core.runtime.store.app_accounts import (
    ACTION_PASSWORD_RESET,
    ACTION_USER_ADDED,
    ROLE_ADMIN,
)

from .settings import load_app_settings
from .store import AppStore

_CLI_ACTOR = "command line"


def main(argv: list[str] | None = None) -> int:
    """Prompt for a new password via getpass, store its scrypt hash, and end existing sessions."""
    settings = load_app_settings()
    parser = argparse.ArgumentParser(description="Set or update the local API password.")
    parser.add_argument("--user-id", default=settings.default_user_id, help="User ID to create or update")
    parser.add_argument("--data-dir", default=None, help="Override data directory")
    parser.add_argument("--admin", action="store_true", help="Also make this user an active Admin")
    args = parser.parse_args(argv)

    if args.data_dir is not None:
        settings = replace(settings, data_dir=Path(args.data_dir))

    user_id = str(args.user_id).strip()
    if not user_id:
        sys.stderr.write("User ID must not be empty.\n")
        return 2

    pw1 = getpass.getpass("New password: ")
    pw2 = getpass.getpass("Confirm password: ")
    if pw1 != pw2:
        sys.stderr.write("Passwords do not match.\n")
        return 1
    if len(pw1) < settings.min_password_length:
        sys.stderr.write(f"Password must be at least {settings.min_password_length} characters.\n")
        return 1

    with AppStore(settings.data_dir / "app.sqlite") as store:
        existed = store.get_account(user_id) is not None
        store.set_password(user_id, pw1)
        if args.admin:
            store.set_active(user_id, True)
            store.set_role(user_id, ROLE_ADMIN)
        else:
            store.promote_owner_if_no_admin(settings.default_user_id)
        store.log_activity(
            _CLI_ACTOR,
            ACTION_PASSWORD_RESET if existed else ACTION_USER_ADDED,
            target_user=user_id,
            detail="made Admin" if args.admin else None,
        )
        role = store.get_account(user_id)["role"]
    sys.stdout.write(f"Password updated for user '{user_id}' (role: {role}). Existing sessions ended.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
