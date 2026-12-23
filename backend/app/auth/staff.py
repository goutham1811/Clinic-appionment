"""Staff, admin and privacy-officer accounts: password plus TOTP login, lockout, unlock and
break-glass (plan section 12, D21, D39, D47).

Rules kept here, in the backend, and nowhere else:

- A login needs the password and a current TOTP code. Every failure gives the caller the same
  answer, whichever part was wrong, and even when the account is locked or turned off.
- Five consecutive failures lock the account for a fixed 15 minutes. Attempts made while locked
  neither extend the lock nor raise the counter. The counter resets on a successful login and
  when a lock runs out.
- A lock is audited and raises an admin alert (a row, plus an email to the other admins).
- An account an admin turned off cannot sign in. An attempt on it never counts towards a lock, and
  an inactive admin is not one who could unlock another, nor one who is sent the alert.
- An admin can unlock another admin but never their own account. The last admin is unlocked by
  a break-glass step run by the privacy officer or operations, with a logged reason.
- Every login attempt is audited. Audit entries never hold passwords, codes or addresses.
- There is no doctor login: only the roles in ``STAFF_ROLES`` can hold credentials. The
  ``agent_operator`` role runs the agent canary, rollback, disable and enable controls and nothing
  else (issue #113).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, Engine, text

from app.audit import write_audit
from app.auth.crypto import keyed_hash
from app.auth.passwords import SCRYPT_N, hash_password, verify_password
from app.auth.secret_box import SecretBox
from app.auth.sessions import utc_iso
from app.auth.staff_sessions import (
    IDLE_TIMEOUT,
    StaffSession,
    create_staff_session,
    delete_staff_session,
)
from app.auth.totp import new_secret, provisioning_uri, verify_code
from app.config import Settings
from app.metrics import Metrics
from app.notifications.email import EmailProvider

log = logging.getLogger(__name__)

STAFF_ROLES = ("staff", "admin", "privacy_officer", "agent_operator")
MAX_FAILED_LOGINS = 5
LOCK_FOR = timedelta(minutes=15)  # a fixed window, never extended (D47)
MIN_PASSWORD_LENGTH = 12


class RoleNotAllowed(ValueError):
    """Only staff, admin and privacy-officer accounts can hold credentials (no doctor login)."""


class InvalidLogin(Exception):
    """Any failed login. One error for every cause, including a locked account."""


class UserNotFound(Exception):
    pass


class SelfUnlockRefused(Exception):
    """An admin cannot unlock their own account (D47)."""


BREAK_GLASS_REASON_MIN_LENGTH = 20  # a ticket number or a plain sentence, after trimming


class BreakGlassRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code  # reason_required | reason_too_short | not_admin | not_last_admin


@dataclass(frozen=True)
class CreatedStaffUser:
    user_id: int
    totp_secret: str  # shown once, to enrol the authenticator app
    provisioning_uri: str


@dataclass(frozen=True)
class StaffLogin:
    token: str
    session_id: int
    user_id: int
    role: str
    branch_id: int | None
    idle_timeout_seconds: int


def create_staff_user(
    conn: Connection,
    settings: Settings,
    *,
    role: str,
    email: str,
    password: str,
    branch_id: int | None = None,
    name: str | None = None,
    scrypt_n: int = SCRYPT_N,
) -> CreatedStaffUser:
    """Create a login for staff, admin or privacy officer, with a fresh TOTP secret.

    The password is stored as a scrypt hash and the TOTP secret encrypted. The secret is
    returned once so it can be enrolled; nothing returns it again.
    """
    if role not in STAFF_ROLES:
        raise RoleNotAllowed(f"role {role!r} cannot have a login")
    if role == "staff" and branch_id is None:
        raise ValueError("a staff account belongs to one branch")
    if role != "staff" and branch_id is not None:
        raise ValueError("only a staff account belongs to a branch")
    email = email.strip()
    if "@" not in email:
        raise ValueError("enter an email address")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"the password needs at least {MIN_PASSWORD_LENGTH} characters")
    secret = new_secret()
    user_id = conn.execute(
        text(
            "INSERT INTO users (role, branch_id, name, email, password_hash, mfa_secret) "
            "VALUES (:role, :branch, :name, :email, :hash, :mfa) RETURNING id"
        ),
        {
            "role": role,
            "branch": branch_id,
            "name": name,
            "email": email,
            "hash": hash_password(password, n=scrypt_n),
            "mfa": SecretBox(settings.mfa_encryption_key).encrypt(secret),
        },
    ).scalar_one()
    return CreatedStaffUser(user_id, secret, provisioning_uri(secret, email))


def _lock_state(row) -> dict:
    return {
        "failed_logins": row.failed_logins,
        "locked_until": None if row.locked_until is None else utc_iso(row.locked_until),
    }


def _unlock(conn: Connection, user_id: int) -> None:
    conn.execute(
        text("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE id = :id"),
        {"id": user_id},
    )


def break_glass_unlock(
    conn: Connection,
    *,
    actor: str,
    reason: str,
    now: datetime,
    user_id: int | None = None,
    email: str | None = None,
) -> None:
    """Unlock the last usable admin account, with a logged reason (D47).

    Run by the privacy officer through the API or by operations through
    ``python -m app.auth.break_glass``. Refused when the reason is blank, when the account is
    not an admin, or when another admin can sign in (that admin uses the normal unlock).
    """
    reason = reason.strip()
    if not reason:
        raise BreakGlassRefused("reason_required")
    if len(reason) < BREAK_GLASS_REASON_MIN_LENGTH:
        raise BreakGlassRefused("reason_too_short")
    row = conn.execute(
        text(
            "SELECT id, role, failed_logins, locked_until FROM users "
            "WHERE role = ANY(:roles) AND (id = :id OR lower(email) = lower(:email)) FOR UPDATE"
        ),
        {"roles": list(STAFF_ROLES), "id": user_id, "email": email},
    ).one_or_none()
    if row is None:
        raise UserNotFound
    if row.role != "admin":
        raise BreakGlassRefused("not_admin")
    other_usable_admin = conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM users WHERE role = 'admin' AND active AND id <> :id "
            "AND (locked_until IS NULL OR locked_until <= :now))"
        ),
        {"id": row.id, "now": now},
    ).scalar_one()
    if other_usable_admin:
        raise BreakGlassRefused("not_last_admin")
    _unlock(conn, row.id)
    write_audit(
        conn,
        actor=actor,
        action="staff.break_glass_unlock",
        entity="user",
        entity_id=row.id,
        at=now,
        before=_lock_state(row),
        after={"failed_logins": 0, "locked_until": None, "reason": reason},
    )


class StaffAuthService:
    def __init__(self, engine: Engine, settings: Settings, email: EmailProvider, metrics: Metrics):
        self._engine = engine
        self._settings = settings
        self._email = email
        self._metrics = metrics
        self._box = SecretBox(settings.mfa_encryption_key)

    def _hash(self, purpose: str, value: str) -> str:
        return keyed_hash(self._settings.auth_secret, purpose, value)

    def login(
        self, email: str, password: str, totp_code: str, ip: str, now: datetime
    ) -> StaffLogin:
        """Check the password and the code, and open a new session. Raises ``InvalidLogin``.

        A failure is committed (counter, lock, audit) before the error is raised.
        """
        email = email.strip()
        ip_hash = self._hash("ip", ip)
        login: StaffLogin | None = None
        alert_to: list[str] | None = None  # set when this attempt locked the account
        with self._engine.begin() as conn:
            # The row lock makes concurrent attempts on one account take turns, so the counter
            # and the lock cannot be raced.
            user = conn.execute(
                text(
                    "SELECT id, role, branch_id, password_hash, mfa_secret, failed_logins, "
                    "locked_until, last_totp_step, active FROM users "
                    "WHERE lower(email) = lower(:e) AND role = ANY(:roles) FOR UPDATE"
                ),
                {"e": email, "roles": list(STAFF_ROLES)},
            ).one_or_none()

            def audit(actor: str, entity_id: int | None, result: str, reason: str = "") -> None:
                after = {"result": result, "ip_hash": ip_hash}
                if reason:
                    after["reason"] = reason
                write_audit(
                    conn,
                    actor=actor,
                    action="staff.login",
                    entity="user",
                    entity_id=entity_id,
                    at=now,
                    after=after,
                )

            if user is None:
                verify_password(None, password)  # take as long as for a real account
                unknown = self._hash("email", email.lower())[:16]  # never the address itself
                audit(f"unknown:{unknown}", None, "failed", "unknown_account")
            else:
                # Check the password even for a locked or inactive account, so timing does not
                # reveal which it is.
                password_ok = verify_password(user.password_hash, password)
                if not user.active:
                    audit(f"user:{user.id}", user.id, "failed", "inactive")
                elif user.locked_until is not None and user.locked_until > now:
                    # Locked: the counter and the lock stay exactly as they are (D47).
                    audit(f"user:{user.id}", user.id, "failed", "locked")
                else:
                    step = self._check_code(user, totp_code, now)
                    if password_ok and step is not None:
                        login = self._open_session(conn, user, step, now)
                        audit(f"user:{user.id}", user.id, "success")
                    else:
                        if password_ok:
                            reason = "bad_code"
                        elif step is None:
                            reason = "bad_password_and_code"
                        else:
                            reason = "bad_password"
                        audit(f"user:{user.id}", user.id, "failed", reason)
                        alert_to = self._record_failure(conn, user, now)
        if login is None:
            if alert_to is not None:
                self._metrics.inc("staff_lockouts")
                self._metrics.inc(f"staff_lockouts_{user.role}")  # the alert names the role
                self._email_admins(alert_to, user.id, user.role)
            raise InvalidLogin
        return login

    def logout(self, session: StaffSession, now: datetime) -> None:
        """End the caller's own session, audited. Their other sessions stay open."""
        with self._engine.begin() as conn:
            if delete_staff_session(conn, session.session_id):
                write_audit(
                    conn,
                    actor=f"user:{session.user_id}",
                    action="staff.logout",
                    entity="user",
                    entity_id=session.user_id,
                    at=now,
                )

    def _check_code(self, user, totp_code: str, now: datetime) -> int | None:
        if not user.mfa_secret:
            return None
        try:
            secret = self._box.decrypt(user.mfa_secret)
        except Exception:  # damaged value or wrong key: this account cannot sign in
            log.error("a staff TOTP secret could not be decrypted")
            return None
        return verify_code(secret, totp_code, now, user.last_totp_step)

    @staticmethod
    def _open_session(conn: Connection, user, step: int, now: datetime) -> StaffLogin:
        conn.execute(
            text(
                "UPDATE users SET failed_logins = 0, locked_until = NULL, last_login_at = :now, "
                "last_totp_step = :step WHERE id = :id"
            ),
            {"now": now, "step": step, "id": user.id},
        )
        token, session_id = create_staff_session(conn, user.id, now)
        return StaffLogin(
            token,
            session_id,
            user.id,
            user.role,
            user.branch_id,
            int(IDLE_TIMEOUT.total_seconds()),
        )

    def _record_failure(self, conn: Connection, user, now: datetime) -> list[str] | None:
        """Count a failed login. On the fifth in a row, lock for 15 minutes, audit it and raise
        the admin alert; returns the admin emails to notify, or None when nothing was locked."""
        # A lock that has run out starts a fresh run of five.
        previous = 0 if user.locked_until is not None else user.failed_logins
        failed_logins = previous + 1
        locked_until = now + LOCK_FOR if failed_logins >= MAX_FAILED_LOGINS else None
        conn.execute(
            text("UPDATE users SET failed_logins = :n, locked_until = :until WHERE id = :id"),
            {"n": failed_logins, "until": locked_until, "id": user.id},
        )
        if locked_until is None:
            return None
        conn.execute(text("DELETE FROM staff_sessions WHERE user_id = :id"), {"id": user.id})
        write_audit(
            conn,
            actor="system",
            action="staff.account_locked",
            entity="user",
            entity_id=user.id,
            at=now,
            before={"failed_logins": previous, "locked_until": None},
            after={"failed_logins": failed_logins, "locked_until": utc_iso(locked_until)},
        )
        conn.execute(
            text(
                "INSERT INTO admin_alerts (kind, user_id, created_at) "
                "VALUES ('account_locked', :u, :now)"
            ),
            {"u": user.id, "now": now},
        )
        return list(
            conn.execute(
                text(
                    "SELECT email FROM users WHERE role = 'admin' AND active AND email IS NOT NULL "
                    "AND id <> :id ORDER BY id"
                ),
                {"id": user.id},
            )
            .scalars()
            .all()
        )

    def _email_admins(self, recipients: list[str], user_id: int, role: str) -> None:
        """Best effort: the alert row is the record, the email is how admins hear about it. The
        message carries an account number and role, no name, address or credential."""
        for recipient in recipients:
            try:
                self._email.send(
                    recipient,
                    "Clinic account locked",
                    f"The {role.replace('_', ' ')} account with id {user_id} was locked for "
                    f"{int(LOCK_FOR.total_seconds() // 60)} minutes after repeated failed "
                    "sign-ins. Review the audit log. You can unlock it from the admin portal.",
                )
            except Exception:
                log.warning("a lock alert email could not be sent")

    def unlock(self, actor: StaffSession, target_user_id: int, now: datetime) -> None:
        """An admin unlocks another account at once, audited. Never their own (D47)."""
        if actor.user_id == target_user_id:
            raise SelfUnlockRefused
        with self._engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT failed_logins, locked_until FROM users "
                    "WHERE id = :id AND role = ANY(:roles) FOR UPDATE"
                ),
                {"id": target_user_id, "roles": list(STAFF_ROLES)},
            ).one_or_none()
            if row is None:
                raise UserNotFound
            _unlock(conn, target_user_id)
            write_audit(
                conn,
                actor=f"user:{actor.user_id}",
                action="staff.unlock",
                entity="user",
                entity_id=target_user_id,
                at=now,
                before=_lock_state(row),
                after={"failed_logins": 0, "locked_until": None},
            )

    def break_glass_unlock(self, actor: StaffSession, target_user_id: int, reason: str, now):
        with self._engine.begin() as conn:
            break_glass_unlock(
                conn,
                user_id=target_user_id,
                actor=f"user:{actor.user_id}",
                reason=reason,
                now=now,
            )

    def list_alerts(self, limit: int = 100) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, kind, user_id, created_at FROM admin_alerts "
                    "ORDER BY id DESC LIMIT :n"
                ),
                {"n": limit},
            ).all()
        return [
            {"id": r.id, "kind": r.kind, "user_id": r.user_id, "created_at": utc_iso(r.created_at)}
            for r in rows
        ]
