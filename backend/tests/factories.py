"""Small SQL helpers for building rows in tests. Phones and names are obvious fakes."""

from datetime import datetime, timedelta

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
) -> int:
    d_id, service_id, branch_id = first_doctor_and_service(conn)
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
            "d": doctor_id or d_id,
            "s": service_id,
            "start": start_at,
            "end": start_at + timedelta(minutes=minutes),
            "status": status,
        },
    ).scalar_one()
