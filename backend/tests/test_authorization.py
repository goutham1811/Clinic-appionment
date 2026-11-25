"""Who can read what: patients see only their own account, staff only their own branch."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from app.models import Appointment, Branch, Doctor, PatientAccount, PatientProfile, Service
from tests.conftest import auth, login_patient, staff_token

PHONE_A, PHONE_B = "9876543210", "9123456780"


def account_for(db, phone: str) -> PatientAccount:
    return db.scalar(select(PatientAccount).where(PatientAccount.phone == "+91" + phone))


def add_profile(db, account: PatientAccount, name: str) -> PatientProfile:
    p = PatientProfile(account_id=account.id, name=name, relationship="self")
    db.add(p)
    db.commit()
    return p


# ---- patients ------------------------------------------------------------------------------

def test_patient_lists_only_their_own_profiles(client, sms, db):
    ta = login_patient(client, sms, PHONE_A)
    tb = login_patient(client, sms, PHONE_B)
    add_profile(db, account_for(db, PHONE_A), "Alice")
    add_profile(db, account_for(db, PHONE_B), "Bob")
    names_a = [p["name"] for p in client.get("/patient/profiles", headers=auth(ta)).json()]
    names_b = [p["name"] for p in client.get("/patient/profiles", headers=auth(tb)).json()]
    assert names_a == ["Alice"] and names_b == ["Bob"]


def test_patient_cannot_read_another_accounts_profile(client, sms, db):
    ta = login_patient(client, sms, PHONE_A)
    login_patient(client, sms, PHONE_B)
    bobs = add_profile(db, account_for(db, PHONE_B), "Bob")
    assert client.get(f"/patient/profiles/{bobs.id}", headers=auth(ta)).status_code == 404


def test_patient_can_read_their_own_profile(client, sms, db):
    ta = login_patient(client, sms, PHONE_A)
    mine = add_profile(db, account_for(db, PHONE_A), "Alice")
    r = client.get(f"/patient/profiles/{mine.id}", headers=auth(ta))
    assert r.status_code == 200 and r.json()["name"] == "Alice"


def test_missing_profile_looks_the_same_as_someone_elses(client, sms, db):
    ta = login_patient(client, sms, PHONE_A)
    login_patient(client, sms, PHONE_B)
    bobs = add_profile(db, account_for(db, PHONE_B), "Bob")
    other = client.get(f"/patient/profiles/{bobs.id}", headers=auth(ta))
    missing = client.get("/patient/profiles/99999", headers=auth(ta))
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()


def test_patients_cannot_use_staff_or_admin_endpoints(client, sms, creds):
    ta = login_patient(client, sms, PHONE_A)
    assert client.get("/staff/branches/1/doctors", headers=auth(ta)).status_code == 403
    assert client.get("/admin/branches", headers=auth(ta)).status_code == 403


def test_staff_cannot_use_patient_endpoints(client, clock, creds):
    t = staff_token(client, clock, creds["staff_branch_1"])
    assert client.get("/patient/profiles", headers=auth(t)).status_code == 403


# ---- staff and branches --------------------------------------------------------------------

def branch_ids(db) -> tuple[int, int]:
    ids = list(db.scalars(select(Branch.id).order_by(Branch.id)))
    return ids[0], ids[1]


def test_staff_can_read_their_own_branch(client, clock, creds, db):
    b1, _ = branch_ids(db)
    t = staff_token(client, clock, creds[f"staff_branch_{b1}"])
    r = client.get(f"/staff/branches/{b1}/doctors", headers=auth(t))
    assert r.status_code == 200 and len(r.json()) > 0


def test_staff_cannot_read_another_branch(client, clock, creds, db):
    b1, b2 = branch_ids(db)
    t = staff_token(client, clock, creds[f"staff_branch_{b1}"])
    assert client.get(f"/staff/branches/{b2}/doctors", headers=auth(t)).status_code == 403
    assert client.get(f"/staff/branches/{b2}/appointments", headers=auth(t)).status_code == 403


def test_staff_sees_only_their_branchs_appointments(client, clock, creds, sms, db):
    b1, b2 = branch_ids(db)
    login_patient(client, sms, PHONE_A)
    account = account_for(db, PHONE_A)
    profile = add_profile(db, account, "Alice")
    svc = db.scalar(select(Service))
    start = dt.datetime(2026, 4, 1, 4, 0, tzinfo=dt.timezone.utc)
    for n, b in enumerate((b1, b2)):
        doctor = db.scalar(select(Doctor).where(Doctor.branch_id == b))
        db.add(Appointment(account_id=account.id, profile_id=profile.id, branch_id=b,
                           doctor_id=doctor.id, service_id=svc.id,
                           start_at=start + dt.timedelta(hours=n), end_at=start + dt.timedelta(hours=n, minutes=30)))
    db.commit()
    t = staff_token(client, clock, creds[f"staff_branch_{b1}"])
    rows = client.get(f"/staff/branches/{b1}/appointments", headers=auth(t)).json()
    assert len(rows) == 1


def test_appointment_times_come_back_as_utc(client, clock, creds, sms, db):
    b1, _ = branch_ids(db)
    login_patient(client, sms, PHONE_A)
    account = account_for(db, PHONE_A)
    profile = add_profile(db, account, "Alice")
    doctor = db.scalar(select(Doctor).where(Doctor.branch_id == b1))
    svc = db.scalar(select(Service))
    start = dt.datetime(2026, 4, 1, 4, 0, tzinfo=dt.timezone.utc)
    db.add(Appointment(account_id=account.id, profile_id=profile.id, branch_id=b1, doctor_id=doctor.id,
                       service_id=svc.id, start_at=start, end_at=start + dt.timedelta(minutes=30)))
    db.commit()
    t = staff_token(client, clock, creds[f"staff_branch_{b1}"])
    row = client.get(f"/staff/branches/{b1}/appointments", headers=auth(t)).json()[0]
    assert dt.datetime.fromisoformat(row["start_at"]) == start


def test_unauthenticated_requests_are_rejected(client, creds):
    for path in ("/patient/profiles", "/staff/branches/1/doctors", "/admin/branches"):
        assert client.get(path).status_code == 401


# ---- admin and privacy officer -------------------------------------------------------------

def test_admin_sees_all_branches_configuration(client, clock, creds):
    t = staff_token(client, clock, creds["admin"])
    r = client.get("/admin/branches", headers=auth(t))
    assert r.status_code == 200 and len(r.json()) == 2


def test_admin_has_no_patient_level_access(client, clock, creds, db):
    b1, _ = branch_ids(db)
    t = staff_token(client, clock, creds["admin"])
    assert client.get(f"/staff/branches/{b1}/appointments", headers=auth(t)).status_code == 403
    assert client.get("/patient/profiles", headers=auth(t)).status_code == 403


def test_staff_cannot_use_admin_endpoints(client, clock, creds):
    t = staff_token(client, clock, creds["staff_branch_1"])
    assert client.get("/admin/branches", headers=auth(t)).status_code == 403


def test_privacy_officer_has_no_standing_access(client, clock, creds, db):
    b1, _ = branch_ids(db)
    t = staff_token(client, clock, creds["privacy_officer"])
    assert client.get("/admin/branches", headers=auth(t)).status_code == 403
    assert client.get(f"/staff/branches/{b1}/appointments", headers=auth(t)).status_code == 403


def test_health_is_public(client):
    assert client.get("/health").json() == {"status": "ok"}
