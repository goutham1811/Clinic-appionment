"""Load the demo clinic: ``python -m seed.load`` (uses DATABASE_URL)."""

import json

from sqlalchemy import Connection, text

from app.config import Settings
from app.db import make_engine
from seed import data


def load_seed(conn: Connection) -> bool:
    """Insert the demo clinic. Returns False, and changes nothing, if branches already exist."""
    if conn.execute(text("SELECT count(*) FROM branches")).scalar_one() > 0:
        return False

    shift_ids = [
        conn.execute(
            text(
                "INSERT INTO shifts (name, start_time, end_time, crosses_midnight) "
                "VALUES (:n, :s, :e, :c) RETURNING id"
            ),
            {"n": name, "s": start, "e": end, "c": crosses},
        ).scalar_one()
        for name, start, end, crosses in data.SHIFTS
    ]

    branch_ids = [
        conn.execute(
            text(
                "INSERT INTO branches (name, address, phone, emergency_contact, timezone, "
                "staffed_hours) VALUES (:name, :address, :phone, :emergency_contact, "
                "'Asia/Kolkata', CAST(:hours AS jsonb)) RETURNING id"
            ),
            {**branch, "hours": json.dumps(data.STAFFED_HOURS)},
        ).scalar_one()
        for branch in data.BRANCHES
    ]

    specialty_ids = []
    service_ids = []
    for name, price, minutes in data.SPECIALTIES:
        specialty_id = conn.execute(
            text("INSERT INTO specialties (name) VALUES (:n) RETURNING id"), {"n": name}
        ).scalar_one()
        specialty_ids.append(specialty_id)
        service_ids.append(
            conn.execute(
                text(
                    "INSERT INTO services (name, specialty_id, appointment_type, duration_min, "
                    "price) VALUES (:n, :s, 'consultation', :m, :p) RETURNING id"
                ),
                {"n": f"{name} consultation", "s": specialty_id, "m": minutes, "p": price},
            ).scalar_one()
        )

    doctor_number = 0
    for branch_id in branch_ids:
        for index, specialty_id in enumerate(specialty_ids):
            for shift_index in data.DOCTOR_SHIFTS[index]:
                shift_id = shift_ids[shift_index]
                _, start, end, _ = data.SHIFTS[shift_index]
                doctor_id = conn.execute(
                    text(
                        "INSERT INTO doctors (branch_id, specialty_id, shift_id, display_name) "
                        "VALUES (:b, :sp, :sh, :n) RETURNING id"
                    ),
                    {
                        "b": branch_id,
                        "sp": specialty_id,
                        "sh": shift_id,
                        "n": data.DOCTOR_NAMES[doctor_number],
                    },
                ).scalar_one()
                conn.execute(
                    text("INSERT INTO doctor_services (doctor_id, service_id) VALUES (:d, :s)"),
                    {"d": doctor_id, "s": service_ids[index]},
                )
                # Weekly pattern: one day off for everyone, a second for every other doctor.
                days_off = {doctor_number % 7}
                if doctor_number % 2:
                    days_off.add((doctor_number + 3) % 7)
                for weekday in range(7):
                    if weekday not in days_off:
                        conn.execute(
                            text(
                                "INSERT INTO working_hours (doctor_id, weekday, start_time, "
                                "end_time) VALUES (:d, :w, :s, :e)"
                            ),
                            {"d": doctor_id, "w": weekday, "s": start, "e": end},
                        )
                doctor_number += 1

    return True


def main() -> None:
    engine = make_engine(Settings())
    with engine.begin() as conn:
        loaded = load_seed(conn)
    print("Seed data loaded." if loaded else "Seed data already present; nothing changed.")


if __name__ == "__main__":
    main()
