"""Patient profiles (plan sections 6 and 12; D3, D15).

One phone account owns several profiles. A minor exists only as a dependent profile under a
verified account, with a recorded guardian consent (D15). Whether a profile is a minor is
decided here from the date of birth, never taken from the client. Names stay in the database:
what is returned, and what the model may see, is a label such as "Profile 1 (child)".
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

ADULT_AGE = 18
CLINIC_TIMEZONE = ZoneInfo("Asia/Kolkata")  # the launch branches' timezone; used for ages only


class AccountNotVerified(Exception):
    """Only a verified phone account may add profiles."""


class GuardianConsentRequired(Exception):
    """A minor needs the guardian consent tick."""


class MinorMustBeDependent(Exception):
    """A minor can never be the account holder's own profile."""


class SelfProfileExists(Exception):
    pass


class ProfileNotFound(Exception):
    """No such profile in this account. The same answer for a missing one and someone else's."""


@dataclass(frozen=True)
class Profile:
    id: int
    label: str
    relationship: str
    is_minor: bool
    guardian_consent_at: datetime | None
    preferred_branch_id: int | None


def is_minor(date_of_birth: date, now: datetime) -> bool:
    today = now.astimezone(CLINIC_TIMEZONE).date()
    try:
        birthday = date_of_birth.replace(year=date_of_birth.year + ADULT_AGE)
    except ValueError:  # born on 29 February: the birthday falls on 1 March in other years
        birthday = date(date_of_birth.year + ADULT_AGE, 3, 1)
    return today < birthday


def _label(position: int, relationship: str) -> str:
    return f"Profile {position} ({relationship})"


def _profiles(conn: Connection, account_id: int, now: datetime) -> list[Profile]:
    rows = conn.execute(
        text(
            "SELECT id, relationship, is_minor, date_of_birth, guardian_consent_at, "
            "preferred_branch_id "
            "FROM patient_profiles WHERE account_id = :a ORDER BY id"
        ),
        {"a": account_id},
    ).all()
    return [
        Profile(
            r.id,
            _label(position, r.relationship),
            r.relationship,
            # Minor status follows the date of birth at read time; the stored column is only
            # a fallback when no date of birth is on file.
            is_minor(r.date_of_birth, now) if r.date_of_birth else r.is_minor,
            r.guardian_consent_at,
            r.preferred_branch_id,
        )
        for position, r in enumerate(rows, start=1)
    ]


def list_profiles(conn: Connection, account_id: int, now: datetime) -> list[Profile]:
    return _profiles(conn, account_id, now)


def get_profile(conn: Connection, account_id: int, profile_id: int, now: datetime) -> Profile:
    for profile in _profiles(conn, account_id, now):
        if profile.id == profile_id:
            return profile
    raise ProfileNotFound


def create_profile(
    engine: Engine,
    account_id: int,
    *,
    name: str,
    relationship: str,
    date_of_birth: date,
    guardian_consent: bool,
    now: datetime,
) -> Profile:
    """Add a profile to a verified account. Raises one of the errors above."""
    minor = is_minor(date_of_birth, now)
    if minor and relationship == "self":
        raise MinorMustBeDependent
    if minor and not guardian_consent:
        raise GuardianConsentRequired
    try:
        with engine.begin() as conn:
            verified = conn.execute(
                text("SELECT verified FROM patient_accounts WHERE id = :a FOR UPDATE"),
                {"a": account_id},
            ).scalar_one_or_none()
            if not verified:
                raise AccountNotVerified
            profile_id = conn.execute(
                text(
                    "INSERT INTO patient_profiles (account_id, name, relationship, "
                    "date_of_birth, is_minor, guardian_consent_at) "
                    "VALUES (:a, :n, :r, :dob, :m, :c) RETURNING id"
                ),
                {
                    "a": account_id,
                    "n": name,
                    "r": relationship,
                    "dob": date_of_birth,
                    "m": minor,
                    "c": now.astimezone(UTC) if minor else None,
                },
            ).scalar_one()
            return get_profile(conn, account_id, profile_id, now)
    except IntegrityError:
        if relationship == "self":
            raise SelfProfileExists from None
        raise
