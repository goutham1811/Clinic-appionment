"""Operations break-glass: unlock the last admin account when nobody else can.

    python -m app.auth.break_glass --email ADMIN_EMAIL --operator YOUR_NAME \\
        --reason "Ticket 123, locked out"

Runs against the database in ``DATABASE_URL``. The unlock is audited with the operator's name and
the reason. It is refused when the account is not an admin or another admin can sign in; that
admin uses the normal unlock in the portal. See ``docs/staff-auth.md``.
"""

import argparse
import sys

from app.auth.staff import (
    BREAK_GLASS_REASON_MIN_LENGTH,
    BreakGlassRefused,
    UserNotFound,
    break_glass_unlock,
)
from app.clock import SystemClock
from app.config import Settings
from app.db import make_engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--email", required=True, help="email of the locked admin account")
    parser.add_argument("--operator", required=True, help="who is running this, for the audit log")
    parser.add_argument(
        "--reason", required=True, help="why, at least 20 characters, no personal data"
    )
    args = parser.parse_args(argv)
    operator = args.operator.strip()
    if not operator:
        print("An operator name is required.", file=sys.stderr)
        return 1
    engine = make_engine(Settings())
    try:
        with engine.begin() as conn:
            break_glass_unlock(
                conn,
                email=args.email,
                actor=f"operations:{operator}",
                reason=args.reason,
                now=SystemClock().now(),
            )
    except UserNotFound:
        print("No staff account has that email.", file=sys.stderr)
        return 1
    except BreakGlassRefused as refused:
        messages = {
            "reason_required": "A reason is required.",
            "reason_too_short": f"The reason must be at least {BREAK_GLASS_REASON_MIN_LENGTH} "
            "characters. Do not put personal data in it.",
            "not_admin": "That account is not an admin account.",
            "not_last_admin": "Another admin can sign in; ask them to unlock this account.",
        }
        print(messages.get(refused.code, refused.code), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print("Unlocked. The account can sign in now. The unlock was written to the audit log.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
