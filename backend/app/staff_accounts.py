"""Front-desk account actions: walk-in profiles and phone changes (plan sections 6, 9.7, 12).

Walk-ins (D10, D30): staff create an unverified patient account keyed on the person's phone.
The phone is attached only after a read-back code: a code is texted to the number, the person
reads it out and staff type it in. Without a verified phone the profile is staff-only and has
no phone. When the person first logs in by OTP with that number, the login finds this account
(``OtpService``), marks it verified and everything on it, appointments included, is theirs.

Phone changes (D23): only front desk, after an in-person check, never by chat or by the
patient. Every change is audited, without either full number. The previous holder of the
number is signed out.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from app.audit import write_audit
from app.auth.crypto import codes_match, keyed_hash, new_otp_code
from app.auth.otp import SmsFailed
from app.auth.staff_sessions import StaffSession
from app.config import Settings
from app.notifications.sms import SmsProvider
from app.profiles import MinorMustBeDependent, is_minor

WINDOW = timedelta(hours=1)


class PhoneHasAccount(Exception):
    """The number already belongs to a patient account (a phone is unique per account)."""


class ReadBackRateLimited(Exception):
    def __init__(self, retry_after: timedelta):
        self.retry_after = retry_after


class ReadBackInvalid(Exception):
    """Wrong, expired, used or unknown code, or one asked for by someone else."""


class AccountNotFound(Exception):
    pass


@dataclass(frozen=True)
class WalkIn:
    account_id: int
    profile_id: int
    phone_verified: bool

    @property
    def staff_only(self) -> bool:
        return not self.phone_verified


def mask_phone(phone: str | None) -> str | None:
    """Only the last four digits, for audit entries."""
    return None if phone is None else f"...{phone[-4:]}"


class StaffAccountService:
    def __init__(self, engine: Engine, settings: Settings, sms: SmsProvider):
        self._engine = engine
        self._settings = settings
        self._sms = sms

    def _hash(self, purpose: str, value: str) -> str:
        return keyed_hash(self._settings.auth_secret, purpose, value)

    @staticmethod
    def _lock(conn: Connection, key: str) -> None:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})

    @staticmethod
    def _phone_taken(conn: Connection, phone: str) -> bool:
        return (
            conn.execute(
                text("SELECT 1 FROM patient_accounts WHERE phone = :p"), {"p": phone}
            ).first()
            is not None
        )

    def request_read_back(self, staff: StaffSession, phone: str, now: datetime) -> int:
        """Text a code to the walk-in's phone. Returns its lifetime in seconds."""
        s = self._settings
        phone_hash = self._hash("phone", phone)
        retry_after: timedelta | None = None
        with self._engine.begin() as conn:
            self._lock(conn, f"read-back:{phone_hash}")
            if self._phone_taken(conn, phone):
                raise PhoneHasAccount
            sent = (
                conn.execute(
                    text(
                        "SELECT requested_at FROM phone_read_backs "
                        "WHERE phone_hash = :p AND requested_at > :ws ORDER BY requested_at"
                    ),
                    {"p": phone_hash, "ws": now - WINDOW},
                )
                .scalars()
                .all()
            )
            if len(sent) >= s.otp_per_phone_per_hour:
                oldest_that_counts = sent[len(sent) - s.otp_per_phone_per_hour]
                retry_after = max(oldest_that_counts + WINDOW - now, timedelta(seconds=1))
            else:
                code, nonce = new_otp_code(), new_otp_code() + new_otp_code()
                conn.execute(  # a new code replaces any earlier one for this number
                    text(
                        "UPDATE phone_read_backs SET consumed_at = :now "
                        "WHERE phone_hash = :p AND consumed_at IS NULL"
                    ),
                    {"now": now, "p": phone_hash},
                )
                conn.execute(
                    text(
                        "INSERT INTO phone_read_backs (staff_user_id, phone_hash, nonce, "
                        "code_hash, requested_at, expires_at) "
                        "VALUES (:u, :p, :n, :c, :now, :exp)"
                    ),
                    {
                        "u": staff.user_id,
                        "p": phone_hash,
                        "n": nonce,
                        "c": self._hash("read-back", f"{nonce}:{code}"),
                        "now": now,
                        "exp": now + timedelta(minutes=s.otp_ttl_minutes),
                    },
                )
                try:
                    self._sms.send(
                        phone,
                        f"Your clinic verification code is {code}. Read it to the front desk. "
                        f"It expires in {s.otp_ttl_minutes} minutes.",
                    )
                except Exception as exc:  # a code nobody received must not count
                    raise SmsFailed from exc
        if retry_after is not None:
            raise ReadBackRateLimited(retry_after)
        return s.otp_ttl_minutes * 60

    def create_walk_in(
        self,
        staff: StaffSession,
        *,
        name: str,
        date_of_birth: date,
        phone: str | None,
        code: str | None,
        now: datetime,
    ) -> WalkIn:
        """Create an unverified account with one profile. With a phone, the read-back code must
        be right or nothing is created."""
        if is_minor(date_of_birth, now):
            raise MinorMustBeDependent
        if phone is not None and code is None:
            raise ReadBackInvalid
        valid = True
        walk_in: WalkIn | None = None
        try:
            with self._engine.begin() as conn:
                if phone is not None:
                    valid = self._check_read_back(conn, staff, phone, code or "", now)
                if valid:
                    walk_in = self._insert(conn, staff, name, date_of_birth, phone, now)
        except IntegrityError:  # the unique phone index lost a race with another account
            raise PhoneHasAccount from None
        if not valid:
            raise ReadBackInvalid
        assert walk_in is not None
        return walk_in

    def _check_read_back(
        self, conn: Connection, staff: StaffSession, phone: str, code: str, now: datetime
    ) -> bool:
        phone_hash = self._hash("phone", phone)
        self._lock(conn, f"read-back:{phone_hash}")
        row = conn.execute(
            text(
                "SELECT id, nonce, code_hash, attempts FROM phone_read_backs "
                "WHERE phone_hash = :p AND staff_user_id = :u AND consumed_at IS NULL "
                "AND expires_at > :now ORDER BY id DESC LIMIT 1 FOR UPDATE"
            ),
            {"p": phone_hash, "u": staff.user_id, "now": now},
        ).one_or_none()
        if row is None or row.attempts >= self._settings.otp_max_attempts:
            return False
        if not codes_match(row.code_hash, self._hash("read-back", f"{row.nonce}:{code}")):
            conn.execute(
                text("UPDATE phone_read_backs SET attempts = attempts + 1 WHERE id = :id"),
                {"id": row.id},
            )
            return False
        if self._phone_taken(conn, phone):
            raise PhoneHasAccount
        conn.execute(
            text("UPDATE phone_read_backs SET consumed_at = :now WHERE id = :id"),
            {"now": now, "id": row.id},
        )
        return True

    @staticmethod
    def _insert(
        conn: Connection,
        staff: StaffSession,
        name: str,
        date_of_birth: date,
        phone: str | None,
        now: datetime,
    ) -> WalkIn:
        user_id = conn.execute(
            text("INSERT INTO users (role, phone) VALUES ('patient', :p) RETURNING id"),
            {"p": phone},
        ).scalar_one()
        account_id = conn.execute(
            text(
                "INSERT INTO patient_accounts (user_id, phone, verified) "
                "VALUES (:u, :p, false) RETURNING id"
            ),
            {"u": user_id, "p": phone},
        ).scalar_one()
        profile_id = conn.execute(
            text(
                "INSERT INTO patient_profiles (account_id, name, relationship, date_of_birth, "
                "preferred_branch_id) VALUES (:a, :n, 'self', :dob, :b) RETURNING id"
            ),
            {"a": account_id, "n": name, "dob": date_of_birth, "b": staff.branch_id},
        ).scalar_one()
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="walk_in.created",
            entity="patient_account",
            entity_id=account_id,
            at=now,
            after={"branch_id": staff.branch_id, "phone_verified": phone is not None},
        )
        return WalkIn(account_id, profile_id, phone is not None)

    def change_phone(
        self, staff: StaffSession, account_id: int, new_phone: str, now: datetime
    ) -> None:
        """Move an account to a new number after the in-person check the caller confirmed."""
        try:
            with self._engine.begin() as conn:
                account = conn.execute(
                    text("SELECT user_id, phone FROM patient_accounts WHERE id = :a FOR UPDATE"),
                    {"a": account_id},
                ).one_or_none()
                if account is None:
                    raise AccountNotFound
                conn.execute(
                    text("UPDATE patient_accounts SET phone = :p WHERE id = :a"),
                    {"p": new_phone, "a": account_id},
                )
                conn.execute(
                    text("UPDATE users SET phone = :p WHERE id = :u"),
                    {"p": new_phone, "u": account.user_id},
                )
                conn.execute(  # whoever held the old number is signed out
                    text("DELETE FROM patient_sessions WHERE account_id = :a"), {"a": account_id}
                )
                write_audit(
                    conn,
                    actor=f"user:{staff.user_id}",
                    action="account.phone_changed",
                    entity="patient_account",
                    entity_id=account_id,
                    at=now,
                    before={"phone": mask_phone(account.phone)},
                    after={
                        "phone": mask_phone(new_phone),
                        "branch_id": staff.branch_id,
                        "in_person_check": True,
                    },
                )
        except IntegrityError:
            raise PhoneHasAccount from None
