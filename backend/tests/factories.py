"""Small SQL helpers for building rows in tests. Phones and names are obvious fakes."""

from datetime import date, datetime, time, timedelta

from sqlalchemy import text


def make_account(conn, phone: str = "+910000000001", *, verified: bool = True) -> tuple[int, int]:
    """Create a patient account with one 'self' profile. Returns (account_id, profile_id)."""
    user_id = conn.execute(
        text("INSERT INTO users (role, phone) VALUES ('patient', :p) RETURNING id"), {"p": phone}
    ).scalar_one()
    account_id = conn.execute(
        text(
            "INSERT INTO patient_accounts (user_id, phone, verified) "
            "VALUES (:u, :p, :v) RETURNING id"
        ),
        {"u": user_id, "p": phone, "v": verified},
    ).scalar_one()
    profile_id = conn.execute(
        text(
            "INSERT INTO patient_profiles (account_id, name, relationship) "
            "VALUES (:a, 'Test Patient', 'self') RETURNING id"
        ),
        {"a": account_id},
    ).scalar_one()
    return account_id, profile_id


def make_profile(
    conn,
    account_id: int,
    *,
    name: str = "Test Child",
    relationship: str = "child",
    minor: bool = False,
    consent_at: datetime | None = None,
) -> int:
    """Add a profile to an account. A minor needs a consent time, as the schema requires."""
    return conn.execute(
        text(
            "INSERT INTO patient_profiles (account_id, name, relationship, is_minor, "
            "date_of_birth, guardian_consent_at) VALUES (:a, :n, :r, :m, :d, :c) RETURNING id"
        ),
        {
            "a": account_id,
            "n": name,
            "r": relationship,
            "m": minor,
            "d": date(2018, 5, 1) if minor else date(1990, 1, 1),
            "c": consent_at,
        },
    ).scalar_one()


def first_doctor_and_service(conn) -> tuple[int, int, int]:
    """Returns (doctor_id, service_id, branch_id) for the first seeded doctor."""
    row = conn.execute(
        text(
            "SELECT d.id, s.id, d.branch_id FROM doctors d "
            "JOIN services s ON s.specialty_id = d.specialty_id ORDER BY d.id LIMIT 1"
        )
    ).one()
    return row[0], row[1], row[2]


def make_appointment(
    conn,
    *,
    account_id: int,
    profile_id: int,
    start_at: datetime,
    minutes: int = 30,
    status: str = "confirmed",
    doctor_id: int | None = None,
    service_id: int | None = None,
    branch_id: int | None = None,
) -> int:
    if doctor_id is None or service_id is None or branch_id is None:
        d_id, first_service_id, first_branch_id = first_doctor_and_service(conn)
        doctor_id = doctor_id or d_id
        service_id = service_id or first_service_id
        branch_id = branch_id or first_branch_id
    return conn.execute(
        text(
            "INSERT INTO appointments (account_id, profile_id, branch_id, doctor_id, service_id, "
            "start_at, end_at, status, created_via) "
            "VALUES (:a, :p, :b, :d, :s, :start, :end, :status, 'portal') RETURNING id"
        ),
        {
            "a": account_id,
            "p": profile_id,
            "b": branch_id,
            "d": doctor_id,
            "s": service_id,
            "start": start_at,
            "end": start_at + timedelta(minutes=minutes),
            "status": status,
        },
    ).scalar_one()


# ---- A small bespoke clinic for availability tests (does not depend on the demo seed) ----


def make_shift(conn, name: str, start: time, end: time) -> int:
    return conn.execute(
        text(
            "INSERT INTO shifts (name, start_time, end_time, crosses_midnight) "
            "VALUES (:n, :s, :e, :c) RETURNING id"
        ),
        {"n": name, "s": start, "e": end, "c": end <= start},
    ).scalar_one()


def make_branch(conn, name: str = "Test Branch", timezone: str = "Asia/Kolkata") -> int:
    return conn.execute(
        text(
            "INSERT INTO branches (name, address, phone, emergency_contact, timezone) "
            "VALUES (:n, '1 Test Road', '+91 00000 00009', '+91 00000 00109', :tz) RETURNING id"
        ),
        {"n": name, "tz": timezone},
    ).scalar_one()


def make_specialty(conn, name: str = "Test Specialty") -> int:
    return conn.execute(
        text("INSERT INTO specialties (name) VALUES (:n) RETURNING id"), {"n": name}
    ).scalar_one()


def make_service(
    conn,
    specialty_id: int,
    *,
    name: str = "Test consultation",
    duration_min: int = 30,
    buffer_min: int = 0,
    price: str = "500.00",
    prep: str | None = None,
    appointment_type: str = "consultation",
) -> int:
    return conn.execute(
        text(
            "INSERT INTO services (name, specialty_id, appointment_type, duration_min, "
            "buffer_min, price, prep_instructions) "
            "VALUES (:n, :sp, :t, :d, :b, :p, :prep) RETURNING id"
        ),
        {
            "n": name,
            "sp": specialty_id,
            "t": appointment_type,
            "d": duration_min,
            "b": buffer_min,
            "p": price,
            "prep": prep,
        },
    ).scalar_one()


def make_doctor(
    conn,
    *,
    branch_id: int,
    specialty_id: int,
    shift_id: int,
    service_ids: list[int],
    name: str = "Dr. Test",
    weekdays: range | list[int] = range(7),
    price_override: str | None = None,
) -> int:
    """A doctor on one shift, working the given weekdays (0 = Monday); other days are off."""
    shift_start, shift_end = conn.execute(
        text("SELECT start_time, end_time FROM shifts WHERE id = :i"), {"i": shift_id}
    ).one()
    doctor_id = conn.execute(
        text(
            "INSERT INTO doctors (branch_id, specialty_id, shift_id, display_name) "
            "VALUES (:b, :sp, :sh, :n) RETURNING id"
        ),
        {"b": branch_id, "sp": specialty_id, "sh": shift_id, "n": name},
    ).scalar_one()
    for service_id in service_ids:
        conn.execute(
            text(
                "INSERT INTO doctor_services (doctor_id, service_id, price_override) "
                "VALUES (:d, :s, :p)"
            ),
            {"d": doctor_id, "s": service_id, "p": price_override},
        )
    for weekday in weekdays:
        conn.execute(
            text(
                "INSERT INTO working_hours (doctor_id, weekday, start_time, end_time) "
                "VALUES (:d, :w, :s, :e)"
            ),
            {"d": doctor_id, "w": weekday, "s": shift_start, "e": shift_end},
        )
    return doctor_id


def make_time_off(conn, doctor_id: int, start_at: datetime, end_at: datetime) -> None:
    conn.execute(
        text("INSERT INTO time_off (doctor_id, start_at, end_at) VALUES (:d, :s, :e)"),
        {"d": doctor_id, "s": start_at, "e": end_at},
    )


def make_pending_booking(
    conn,
    *,
    account_id: int,
    profile_id: int,
    doctor_id: int,
    service_id: int,
    start_at: datetime,
    end_at: datetime,
    expires_at: datetime,
) -> None:
    conn.execute(
        text(
            "INSERT INTO pending_actions (account_id, profile_id, type, doctor_id, service_id, "
            "start_at, end_at, expires_at) "
            "VALUES (:a, :p, 'booking', :d, :s, :st, :en, :ex)"
        ),
        {
            "a": account_id,
            "p": profile_id,
            "d": doctor_id,
            "s": service_id,
            "st": start_at,
            "en": end_at,
            "ex": expires_at,
        },
    )
