"""Dashboard counts for admins and front-desk staff (issue #224). Counts only: no appointment
row, patient name, phone or profile is read into the result. Definitions, for one branch:

- appointments, completed, cancelled, no_show = appointments that start on the branch's current
  local day, counted by the query the reports use, so the two never disagree. The night shift is
  split at the branch's midnight.
- upcoming = confirmed appointments that start after now, on any day.
- awaiting_patient_confirmation = live holds and change requests that wait for the patient's
  Confirm, at the branch of the doctor they are for. One that has run out is not counted.
- doctors, staff_accounts = the ones turned on. Admins and other roles are not staff accounts.
- patients = patient profiles with an appointment at the branch, of any date and status. Profiles
  of accounts whose deletion was requested are left out.

Overall is the sum of the branches, except patients: every such profile once, with or without an
appointment, so it is not the sum of the branches.
"""

from datetime import datetime, timedelta

from sqlalchemy import Connection, Row, text

from app.reports import appointment_counts
from app.timeutil import to_branch_time

COUNTS = (
    "appointments",
    "upcoming",
    "awaiting_patient_confirmation",
    "completed",
    "cancelled",
    "no_show",
    "doctors",
    "staff_accounts",
    "patients",
)


def _branch(conn: Connection, branch: Row, now: datetime) -> dict:
    today = to_branch_time(now, branch.timezone).date()
    day = appointment_counts(conn, branch.id, branch.timezone, today, today + timedelta(days=1))
    other = conn.execute(
        text(
            "SELECT (SELECT count(*) FROM appointments WHERE branch_id = :b "
            "AND status = 'confirmed' AND start_at > :now) AS upcoming, "
            "(SELECT count(*) FROM pending_actions p JOIN doctors d ON d.id = p.doctor_id "
            "WHERE d.branch_id = :b AND p.status = 'pending' AND p.expires_at > :now) AS awaiting, "
            "(SELECT count(*) FROM doctors WHERE branch_id = :b AND active) AS doctors, "
            "(SELECT count(*) FROM users WHERE branch_id = :b AND role = 'staff' AND active) "
            "AS staff_accounts, "
            "(SELECT count(DISTINCT a.profile_id) FROM appointments a "
            "JOIN patient_accounts pa ON pa.id = a.account_id "
            "WHERE a.branch_id = :b AND pa.deleted_at IS NULL) AS patients"
        ),
        {"b": branch.id, "now": now},
    ).one()
    return {
        "branch_id": branch.id,
        "name": branch.name,
        "date": today.isoformat(),
        "counts": {
            "appointments": day["total"],
            "upcoming": other.upcoming,
            "awaiting_patient_confirmation": other.awaiting,
            "completed": day["completed"],
            "cancelled": day["cancelled"],
            "no_show": day["no_show"],
            "doctors": other.doctors,
            "staff_accounts": other.staff_accounts,
            "patients": other.patients,
        },
    }


def branch_dashboard(conn: Connection, branch_id: int, now: datetime) -> dict:
    branch = conn.execute(
        text("SELECT id, name, timezone FROM branches WHERE id = :b"), {"b": branch_id}
    ).one()
    return _branch(conn, branch, now)


def clinic_dashboard(conn: Connection, now: datetime) -> dict:
    branches = conn.execute(text("SELECT id, name, timezone FROM branches ORDER BY id")).all()
    lines = [_branch(conn, branch, now) for branch in branches]
    overall = {key: sum(line["counts"][key] for line in lines) for key in COUNTS}
    overall["patients"] = conn.execute(
        text(
            "SELECT count(*) FROM patient_profiles p "
            "JOIN patient_accounts a ON a.id = p.account_id WHERE a.deleted_at IS NULL"
        )
    ).scalar_one()
    return {"overall": overall, "branches": lines}
