"""Phone OTP: request with rate limits, verify, find or create the account (plan section 12).

Limits (D13, D40, D48) count OTPs actually sent in the last hour, read from ``otp_requests`` in
PostgreSQL with the injected clock. Per-phone and per-IP checks run under advisory locks so two
simultaneous requests cannot both slip under a cap; the locks are never held while the SMS
provider is called. Phones, IPs and codes are stored as keyed
hashes. Nothing here logs a phone, a code or an IP.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import ip_address, ip_network

from sqlalchemy import Connection, Engine, text

from app.audit import write_audit
from app.auth.crypto import codes_match, keyed_hash, new_otp_code
from app.auth.sessions import create_session
from app.config import Settings
from app.metrics import Metrics
from app.notifications.email import EmailProvider
from app.notifications.sms import SmsProvider

log = logging.getLogger(__name__)

WINDOW = timedelta(hours=1)
DORMANT_AFTER = timedelta(days=365)  # D23: a number not seen for 12 months


class OtpRateLimited(Exception):
    def __init__(self, scope: str, retry_after: timedelta):
        self.scope = scope  # "ip" or "phone"
        self.retry_after = retry_after


class InvalidCode(Exception):
    """Wrong, expired, used or unknown code. One error for all of them."""


class SmsFailed(Exception):
    pass


@dataclass(frozen=True)
class LoginResult:
    token: str
    session_id: int
    expires_at: datetime


class OtpService:
    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        sms: SmsProvider,
        email: EmailProvider,
        metrics: Metrics,
    ):
        self._engine = engine
        self._settings = settings
        self._sms = sms
        self._email = email
        self._metrics = metrics
        self._allowlist = [ip_network(e, strict=False) for e in settings.otp_branch_ip_allowlist]

    def _hash(self, purpose: str, value: str) -> str:
        return keyed_hash(self._settings.auth_secret, purpose, value)

    def ip_ceiling(self, ip: str) -> int:
        try:
            address = ip_address(ip)
        except ValueError:
            return self._settings.otp_per_ip_per_hour
        if any(address in network for network in self._allowlist):
            return self._settings.otp_per_allowlisted_ip_per_hour
        return self._settings.otp_per_ip_per_hour

    @staticmethod
    def _lock(conn: Connection, key: str) -> None:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})

    @staticmethod
    def _retry_after(conn: Connection, column: str, value: str, cap: int, now: datetime):
        """How long until enough old requests age out of the window to free one slot."""
        counted = conn.execute(
            text(f"SELECT count(*) FROM otp_requests WHERE {column} = :v AND requested_at > :ws"),
            {"v": value, "ws": now - WINDOW},
        ).scalar_one()
        if counted < cap:
            return None
        frees_at = conn.execute(
            text(
                f"SELECT requested_at FROM otp_requests WHERE {column} = :v AND requested_at > :ws "
                "ORDER BY requested_at OFFSET :n LIMIT 1"
            ),
            {"v": value, "ws": now - WINDOW, "n": counted - cap},
        ).scalar_one()
        return max(frees_at + WINDOW - now, timedelta(seconds=1))

    def request(self, phone: str, ip: str, now: datetime) -> int:
        """Send a code. Returns its lifetime in seconds. Raises ``OtpRateLimited``.

        The limit check and the log row go in one short transaction under the advisory locks.
        The row is written already consumed, so it counts against the limits at once but cannot
        be guessed before the SMS is sent. The locks and the connection are released before the
        provider is called, so a slow provider blocks nobody. A second short transaction then
        activates the code (and retires the earlier ones) unless a newer request for the phone
        exists, or deletes the row if the send failed.
        """
        s = self._settings
        phone_hash, ip_hash = self._hash("phone", phone), self._hash("ip", ip)
        limited: OtpRateLimited | None = None
        request_id: int | None = None
        code = ""
        with self._engine.begin() as conn:
            self._lock(conn, f"otp-ip:{ip_hash}")  # always ip first, then phone
            self._lock(conn, f"otp-phone:{phone_hash}")
            wait = self._retry_after(conn, "ip_hash", ip_hash, self.ip_ceiling(ip), now)
            if wait is not None:
                limited = OtpRateLimited("ip", wait)
            else:
                wait = self._retry_after(
                    conn, "phone_hash", phone_hash, s.otp_per_phone_per_hour, now
                )
                if wait is not None:
                    limited = OtpRateLimited("phone", wait)
            if limited is None:
                code, nonce = new_otp_code(), new_otp_code() + new_otp_code()
                request_id = conn.execute(
                    text(
                        "INSERT INTO otp_requests (phone_hash, ip_hash, nonce, code_hash, "
                        "requested_at, consumed_at, expires_at) "
                        "VALUES (:p, :i, :n, :c, :now, :now, :exp) RETURNING id"
                    ),
                    {
                        "p": phone_hash,
                        "i": ip_hash,
                        "n": nonce,
                        "c": self._hash("otp", f"{nonce}:{code}"),
                        "now": now,
                        "exp": now + timedelta(minutes=s.otp_ttl_minutes),
                    },
                ).scalar_one()
        if limited is not None:
            self._metrics.inc(f"otp_rate_limited_{limited.scope}")
            raise limited
        try:
            self._sms.send(
                phone,
                f"Your clinic verification code is {code}. "
                f"It expires in {s.otp_ttl_minutes} minutes.",
            )
        except Exception as exc:  # a code nobody received must not count
            with self._engine.begin() as conn:
                conn.execute(text("DELETE FROM otp_requests WHERE id = :id"), {"id": request_id})
            raise SmsFailed from exc
        with self._engine.begin() as conn:
            self._lock(conn, f"otp-phone:{phone_hash}")
            # A new code replaces any earlier one, and only the newest request may be active. If a
            # newer request for this phone exists (it finished sending first, or was already
            # verified and used), this older code stays retired: bringing it back would let a
            # superseded code log in again. The newer request activates itself.
            conn.execute(
                text(
                    "UPDATE otp_requests SET consumed_at = :now "
                    "WHERE phone_hash = :p AND consumed_at IS NULL AND id < :id"
                ),
                {"now": now, "p": phone_hash, "id": request_id},
            )
            conn.execute(
                text(
                    "UPDATE otp_requests SET consumed_at = NULL WHERE id = :id AND NOT EXISTS "
                    "(SELECT 1 FROM otp_requests WHERE phone_hash = :p AND id > :id)"
                ),
                {"p": phone_hash, "id": request_id},
            )
        self._metrics.inc("otp_requests")
        return s.otp_ttl_minutes * 60

    def verify(self, phone: str, code: str, now: datetime) -> LoginResult:
        """Check a code and open a new session. Raises ``InvalidCode``."""
        phone_hash = self._hash("phone", phone)
        notice_to: str | None = None
        with self._engine.begin() as conn:
            self._lock(conn, f"otp-phone:{phone_hash}")
            row = conn.execute(
                text(
                    "SELECT id, nonce, code_hash, attempts FROM otp_requests "
                    "WHERE phone_hash = :p AND consumed_at IS NULL AND expires_at > :now "
                    "ORDER BY id DESC LIMIT 1 FOR UPDATE"
                ),
                {"p": phone_hash, "now": now},
            ).one_or_none()
            if row is None or row.attempts >= self._settings.otp_max_attempts:
                valid = False
            else:
                candidate = self._hash("otp", f"{row.nonce}:{code}")
                valid = codes_match(row.code_hash, candidate)
                if not valid:
                    conn.execute(
                        text("UPDATE otp_requests SET attempts = attempts + 1 WHERE id = :id"),
                        {"id": row.id},
                    )
            if valid:
                conn.execute(
                    text("UPDATE otp_requests SET consumed_at = :now WHERE id = :id"),
                    {"now": now, "id": row.id},
                )
                account_id, notice_to = self._login_account(conn, phone, now)
                token, session_id, expires_at = create_session(conn, account_id, now)
        if not valid:
            raise InvalidCode
        if notice_to:
            self._send_dormant_notice(notice_to)
        return LoginResult(token, session_id, expires_at)

    @staticmethod
    def _login_account(conn: Connection, phone: str, now: datetime) -> tuple[int, str | None]:
        """Bind the phone to an account (creating or verifying it). Returns the account id and
        the email to notify when the number was dormant for 12 months (D23)."""
        account = conn.execute(
            text(
                "SELECT id, user_id, verified, last_seen_at, notice_email FROM patient_accounts "
                "WHERE phone = :p FOR UPDATE"
            ),
            {"p": phone},
        ).one_or_none()
        if account is None:
            user_id = conn.execute(
                text(
                    "INSERT INTO users (role, phone, last_login_at) "
                    "VALUES ('patient', :p, :now) RETURNING id"
                ),
                {"p": phone, "now": now},
            ).scalar_one()
            account_id = conn.execute(
                text(
                    "INSERT INTO patient_accounts (user_id, phone, verified, last_seen_at) "
                    "VALUES (:u, :p, true, :now) RETURNING id"
                ),
                {"u": user_id, "p": phone, "now": now},
            ).scalar_one()
            return account_id, None
        if not account.verified:
            # A staff-created walk-in account (D10): the person is now verified, and the
            # profiles and appointments staff recorded for them are theirs.
            write_audit(
                conn,
                actor="system",
                action="account.walk_in_claimed",
                entity="patient_account",
                entity_id=account.id,
                at=now,
            )
        dormant = account.last_seen_at is not None and now - account.last_seen_at >= DORMANT_AFTER
        conn.execute(
            text("UPDATE patient_accounts SET verified = true, last_seen_at = :now WHERE id = :id"),
            {"now": now, "id": account.id},
        )
        conn.execute(
            text("UPDATE users SET last_login_at = :now WHERE id = :id"),
            {"now": now, "id": account.user_id},
        )
        return account.id, (account.notice_email if dormant else None)

    def _send_dormant_notice(self, email: str) -> None:
        """Tell the registered email that the number was used again. A mail failure never blocks
        the login. The notice holds no phone number, name or health detail."""
        try:
            self._email.send(
                email,
                "Sign-in to your clinic account",
                "Your clinic account was just signed in to using a verification code sent by SMS, "
                "after a long time without use. If this was not you, please contact your branch.",
            )
        except Exception:
            log.warning("dormant-number notice could not be sent")
