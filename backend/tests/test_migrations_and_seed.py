"""Schema and seed: migrates from scratch, matches the models, seeds the demo clinic."""

from __future__ import annotations

import os
import pathlib

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models import (
    Base, Branch, Doctor, Policy, Retention, Shift, Specialty, User, WorkingHours,
)
from app.seed import AlreadySeeded, seed_database

BACKEND = pathlib.Path(__file__).resolve().parent.parent
PG_URL = os.environ.get("CLINIC_TEST_PG_URL")


def _alembic(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(params=["sqlite", "postgres"])
def migrated_url(request, tmp_path):
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'm.db'}"
    elif PG_URL:
        url = PG_URL
    else:
        pytest.skip("set CLINIC_TEST_PG_URL to also test against PostgreSQL")
    cfg = _alembic(url)
    engine = create_engine(url)
    if request.param == "postgres":  # start from an empty schema
        Base.metadata.drop_all(engine)
        with engine.begin() as c:
            c.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    command.upgrade(cfg, "head")
    yield url
    command.downgrade(cfg, "base")
    engine.dispose()


def test_migration_matches_models(migrated_url):
    engine = create_engine(migrated_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_migration_creates_every_table(migrated_url):
    tables = set(inspect(create_engine(migrated_url)).get_table_names())
    assert set(Base.metadata.tables) <= tables


def test_downgrade_removes_tables(tmp_path):
    url = f"sqlite:///{tmp_path / 'd.db'}"
    cfg = _alembic(url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    assert set(inspect(create_engine(url)).get_table_names()) <= {"alembic_version"}


def test_seed_loads_from_scratch_after_migration(migrated_url):
    engine = create_engine(migrated_url)
    with sessionmaker(engine)() as db:
        seed_database(db)
        assert db.scalar(select(func.count()).select_from(Branch)) == 2


def test_seed_counts(db, creds):
    assert db.scalar(select(func.count()).select_from(Branch)) == 2
    assert db.scalar(select(func.count()).select_from(Shift)) == 3
    assert db.scalar(select(func.count()).select_from(Specialty)) == 10
    doctors = db.scalar(select(func.count()).select_from(Doctor))
    assert 20 <= doctors <= 40


def test_every_branch_has_every_specialty_with_one_or_two_doctors(db, creds):
    for branch in db.scalars(select(Branch)):
        counts = dict(
            db.execute(
                select(Doctor.specialty_id, func.count()).where(Doctor.branch_id == branch.id)
                .group_by(Doctor.specialty_id)
            ).all()
        )
        assert len(counts) == 10
        assert all(1 <= c <= 2 for c in counts.values())


def test_two_doctors_in_a_specialty_work_different_shifts(db, creds):
    pairs = db.execute(select(Doctor.branch_id, Doctor.specialty_id, Doctor.shift_id)).all()
    seen: dict[tuple[int, int], list[int]] = {}
    for branch_id, specialty_id, shift_id in pairs:
        seen.setdefault((branch_id, specialty_id), []).append(shift_id)
    for shifts in seen.values():
        assert len(shifts) == len(set(shifts))


def test_all_three_shifts_are_used(db, creds):
    used = set(db.scalars(select(Doctor.shift_id)))
    assert used == set(db.scalars(select(Shift.id)))


def test_weekly_pattern_has_a_day_off_and_night_shift_crosses_midnight(db, creds):
    night = db.scalar(select(Shift).where(Shift.name == "Night"))
    assert night.crosses_midnight and night.end_time < night.start_time
    night_doctor = db.scalar(select(Doctor).where(Doctor.shift_id == night.id))
    hours = list(db.scalars(select(WorkingHours).where(WorkingHours.doctor_id == night_doctor.id)))
    assert len(hours) == 6  # one day off a week
    assert all(h.end_time < h.start_time for h in hours)


def test_policy_and_retention_defaults(db, creds):
    values = {p.key: p.value for p in db.scalars(select(Policy)) if p.value is not None}
    assert values["hold_minutes"] == 5
    assert values["booking_window_days"] == 60
    assert values["max_reschedules"] == 2
    keep = {r.data_class: r.keep_days for r in db.scalars(select(Retention))}
    assert keep["chat_transcripts"] == 90 and keep["appointments"] == 3 * 365
    assert keep["memory_facts"] is None


def test_seeded_users_have_the_right_roles_and_branches(db, creds):
    assert creds["admin"].totp_secret and creds["privacy_officer"].totp_secret
    admin = db.scalar(select(User).where(User.role == "admin"))
    assert admin.branch_id is None
    staff = list(db.scalars(select(User).where(User.role == "staff")))
    assert len(staff) == 2 and len({s.branch_id for s in staff}) == 2


def test_seed_refuses_to_run_twice(db, creds):
    with pytest.raises(AlreadySeeded):
        seed_database(db)


def test_staff_must_have_a_branch(db):
    db.add(User(role="staff", email="x@clinic.local"))
    with pytest.raises(IntegrityError):
        db.commit()
